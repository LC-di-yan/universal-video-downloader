"""Bounded job pools and bounded, resumable event histories."""

import hashlib
import json
import logging
import secrets
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

from api_common import ApiError

logger = logging.getLogger(__name__)
TERMINAL = {"succeeded", "failed", "cancelled"}
MAX_HISTORY = 768
MAX_JOBS = 256


@dataclass
class Job:
    id: str
    owner: str
    kind: str
    fingerprint: str
    deadline: float
    status: str = "queued"
    stage: str = "queued"
    result: object = None
    error: ApiError | None = None
    finished: float | None = None
    seq: int = 0
    events: deque = field(default_factory=lambda: deque(maxlen=MAX_HISTORY))
    changed: threading.Condition = field(default_factory=threading.Condition)
    cancel: threading.Event = field(default_factory=threading.Event)
    committed: bool = False
    session_id: str | None = None
    started: float | None = None
    first_output: float | None = None

    def snapshot(self):
        with self.changed:
            return {"job_id": self.id, "kind": self.kind, "status": self.status, "stage": self.stage,
                    "last_event_id": self.seq, "result": self.result if self.status == "succeeded" else None,
                    "error": self.error.data() if self.error else None}

    def emit(self, kind, data):
        with self.changed:
            if kind in {"summary", "answer"} and self.first_output is None:
                self.first_output = time.monotonic()
            self.seq += 1
            self.events.append((self.seq, kind, data))
            self.changed.notify_all()


class JobContext:
    def __init__(self, job):
        self.job = job

    def check(self):
        if self.job.cancel.is_set():
            raise ApiError(409, "JOB_CANCELLED", "任务已取消")
        if time.monotonic() >= self.job.deadline:
            raise ApiError(504, "JOB_TIMEOUT", "任务超时，请稍后重试")

    def remaining(self):
        self.check()
        return max(0.1, self.job.deadline - time.monotonic())

    def sleep(self, seconds):
        self.job.cancel.wait(min(seconds, self.remaining()))
        self.check()

    def emit(self, kind, data):
        self.check()
        self.job.emit(kind, data)

    def progress(self, stage, **details):
        self.check()
        with self.job.changed:
            self.job.stage = stage
            self.job.emit("progress", {"stage": stage, **details})

    def commit_billable(self, callback):
        # Serialize an actual result/charge with a concurrent DELETE.
        with self.job.changed:
            self.check()
            callback()
            self.job.committed = True


class Jobs:
    def __init__(self, settings):
        self.settings = settings
        self.lock = threading.RLock()
        self.jobs = {}
        self.capacity = {"media": threading.BoundedSemaphore(settings.media_workers + settings.queue_size),
                         "ai": threading.BoundedSemaphore(settings.ai_workers + settings.queue_size)}
        self.pools = {
            "media": ThreadPoolExecutor(max_workers=settings.media_workers, thread_name_prefix="media"),
            "ai": ThreadPoolExecutor(max_workers=settings.ai_workers, thread_name_prefix="ai"),
        }
        self.stream_slots = threading.BoundedSemaphore(settings.streams)
        self.closed = False

    def submit(self, owner, kind, data, fn, *, pool="media", key=None, reserve=None, release=None, session_id=None):
        result_id = (
            hashlib.sha256(f"{owner}\0{kind}\0{key}".encode()).hexdigest()[:40]
            if key else secrets.token_hex(20)
        )
        fingerprint = hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=True).encode()).hexdigest()
        with self.lock:
            if self.closed:
                raise ApiError(503, "JOBS_UNAVAILABLE", "任务服务正在关闭")
            self.sweep()
            existing = self.jobs.get(result_id)
            if existing:
                if existing.fingerprint != fingerprint:
                    raise ApiError(409, "JOB_CONFLICT", "相同请求标识不能用于不同参数")
                return existing
            if sum(j.owner == owner and j.kind == kind and j.status not in TERMINAL for j in self.jobs.values()) >= 1:
                raise ApiError(429, "OWNER_JOB_LIMIT", "同类任务仍在进行，请稍后重试", retry_after=3)
            if len(self.jobs) >= MAX_JOBS or not self.capacity[pool].acquire(blocking=False):
                raise ApiError(503, "QUEUE_FULL", "任务队列已满，请稍后重试", retry_after=5)
            job = Job(
                result_id, owner, kind, fingerprint, time.monotonic() + self.settings.job_seconds,
                session_id=session_id,
            )
            reserved = False
            try:
                if reserve:
                    reserve(job.id)
                    reserved = True
                self.jobs[job.id] = job
                job.emit("progress", {"stage": "queued"})
                self.pools[pool].submit(self._run, job, fn, pool, release)
            except BaseException:
                self.jobs.pop(job.id, None)
                self.capacity[pool].release()
                if reserved and release:
                    release(job.id)
                raise
            return job

    def _run(self, job, fn, pool, release):
        ctx = JobContext(job)
        error, result = None, None
        try:
            ctx.check()
            with job.changed:
                job.status = "running"
                job.started = time.monotonic()
            result = fn(ctx)
            if not job.committed:
                ctx.check()
        except ApiError as exc:
            error = exc
        except Exception as exc:
            # Raw provider/IO exceptions can contain signed URLs or local paths.
            logger.error("任务内部失败 id=%s kind=%s exception=%s", job.id, job.kind, type(exc).__name__)
            error = ApiError(500, "JOB_FAILED", "任务失败，请稍后再试")
        finally:
            try:
                if release and not job.committed:
                    release(job.id)
            except Exception as exc:
                logger.error("配额释放失败 id=%s exception=%s", job.id, type(exc).__name__)
                error = error or ApiError(503, "QUOTA_SYNC", "配额尚未同步，请稍后再试")
            with job.changed:
                job.error, job.result = error, result
                job.finished = time.monotonic()
                job.status = "cancelled" if error and error.code == "JOB_CANCELLED" else ("failed" if error else "succeeded")
                if error:
                    job.emit("error", error.data())
                else:
                    job.emit("done", "[DONE]")
            queued_at = job.deadline - self.settings.job_seconds
            logger.info(
                "job_id=%s kind=%s status=%s error_code=%s total_ms=%d queue_ms=%s first_output_ms=%s",
                job.id, job.kind, job.status, error.code if error else None, round((job.finished - queued_at) * 1000),
                round((job.started - queued_at) * 1000) if job.started is not None else None,
                round((job.first_output - queued_at) * 1000) if job.first_output is not None else None,
            )
            self.capacity[pool].release()

    def get(self, owner, job_id):
        with self.lock:
            self.sweep()
            job = self.jobs.get(job_id)
            if not job or job.owner != owner:
                raise ApiError(404, "JOB_NOT_FOUND", "任务不存在或已过期")
            return job

    def cancel_job(self, job):
        with job.changed:
            if job.status not in TERMINAL:
                job.cancel.set()
                job.changed.notify_all()

    def cancel_session(self, jti):
        with self.lock:
            for job in self.jobs.values():
                if job.session_id == jti:
                    self.cancel_job(job)

    @staticmethod
    def wait(job):
        with job.changed:
            job.changed.wait_for(lambda: job.status in TERMINAL, timeout=max(0.1, job.deadline - time.monotonic() + 0.5))
            if job.error:
                raise job.error
            if job.status != "succeeded":
                raise ApiError(504, "JOB_TIMEOUT", "任务超时，请稍后重试")
            return job.result

    @staticmethod
    def events(job, after=0, heartbeat=8):
        while True:
            with job.changed:
                job.changed.wait_for(lambda: job.seq > after or job.status in TERMINAL, timeout=heartbeat)
                if job.events and after < job.events[0][0] - 1:
                    batch = [(job.seq, "error", {"code": "EVENTS_EXPIRED", "message": "历史事件已过期，请重新开始"})]
                    terminal = True
                else:
                    batch = [e for e in job.events if e[0] > after]
                    terminal = job.status in TERMINAL
            if not batch and not terminal:
                yield None
            for event in batch:
                after = event[0]
                yield event
            if terminal:
                return

    def sweep(self):
        now = time.monotonic()
        with self.lock:
            expired = [j.id for j in self.jobs.values() if j.finished is not None and now - j.finished >= self.settings.artifact_seconds]
            # Keep transcript/file handles for their configured TTL.
            for job_id in expired:
                self.jobs.pop(job_id, None)

    def close(self):
        with self.lock:
            self.closed = True
            for job in self.jobs.values():
                self.cancel_job(job)
        for pool in self.pools.values():
            pool.shutdown(wait=True)
