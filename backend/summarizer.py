"""Video analysis orchestration; providers, parsers, prompts and transport are separate."""

import hashlib
import re
import threading
import time
from collections import OrderedDict
from contextlib import closing

from api_common import ApiError
from llm import Budget
from prompts import VERSION, pack, record, retrieve, transcript_windows, units


class ExpiringCache:
    def __init__(self, ttl, count):
        self.ttl, self.count = ttl, count
        self.items = OrderedDict()
        self.lock = threading.Lock()

    def get(self, key):
        with self.lock:
            pair = self.items.get(key)
            if pair and pair[0] > time.monotonic():
                self.items.move_to_end(key)
                return pair[1]
            self.items.pop(key, None)
            return None

    def put(self, key, value):
        with self.lock:
            self.items[key] = (time.monotonic() + self.ttl, value)
            self.items.move_to_end(key)
            while len(self.items) > self.count:
                self.items.popitem(last=False)

    def sweep(self):
        now = time.monotonic()
        with self.lock:
            for key in [key for key, item in self.items.items() if item[0] <= now]:
                self.items.pop(key, None)


class VideoSummarizer:
    def __init__(self, settings, extractor, asr, llm, quota):
        self.settings, self.extractor, self.asr, self.llm, self.quota = settings, extractor, asr, llm, quota
        self.transcripts = ExpiringCache(settings.artifact_seconds, 48)
        self.results = ExpiringCache(settings.artifact_seconds, 48)

    def sweep(self):
        self.transcripts.sweep()
        self.results.sweep()

    def get_transcript(self, user_id, ref):
        entry = self.transcripts.get(("id", user_id, ref))
        if entry is None:
            raise ApiError(404, "TRANSCRIPT_NOT_FOUND", "字幕资料不存在或已过期，请重新分析")
        return entry

    def _transcript(self, url, ctx, user_id, consent):
        cache_key = ("url", user_id, url, consent)
        if found := self.transcripts.get(cache_key):
            return found
        ctx.progress("captions")
        text = self.extractor.extract(url, ctx)
        if not text or not text.segments:
            if not consent or not self.asr.available:
                raise ApiError(422, "NO_SUBTITLES", "没有可用字幕，请确认是否允许语音转写")
            text = self.asr.transcribe(url, ctx)
        if not text.segments:
            raise ApiError(422, "NO_SUBTITLES", "没有可用于分析的字幕或语音")
        self.transcripts.put(cache_key, text)
        return text

    def _outline(self, ctx, budget, transcript, language):
        groups = transcript_windows(transcript.segments)
        if len(groups) == 1:
            return groups[0]
        done, notes = 0, []
        for group in groups:
            ctx.progress("chunking", part=done + 1, total=len(groups))
            notes.append(self.llm.complete(ctx, budget, "notes", group, language, max_tokens=500))
            done += 1
        for _ in range(5):
            groups = pack(notes)
            if len(groups) == 1:
                return groups[0]
            ctx.progress("merging", total=len(groups))
            reduced = [self.llm.complete(ctx, budget, "merge", x, language, max_tokens=500) for x in groups]
            if sum(map(units, reduced)) >= sum(map(units, notes)):
                break
            notes = reduced
        raise ApiError(413, "OUTLINE_TOO_LARGE", "资料太长，无法在当前分析预算内完整合并")

    @staticmethod
    def _collect(ctx, event, iterable):
        pending, result, size, last = [], [], 0, time.monotonic()
        with closing(iterable) as chunks:
            for text in chunks:
                ctx.check()
                size += units(text)
                if size > 55000:
                    raise ApiError(502, "MODEL_OUTPUT_LIMIT", "AI 输出超出限制")
                pending.append(text)
                result.append(text)
                if sum(map(len, pending)) >= 96 or time.monotonic() - last > 0.07:
                    ctx.emit(event, "".join(pending))
                    pending.clear()
                    last = time.monotonic()
        if pending:
            ctx.emit(event, "".join(pending))
        return "".join(result)

    def summarize(self, url, user_id, language, consent, ctx):
        transcript = self._transcript(url, ctx, user_id, consent)
        ref = ctx.job.id
        self.transcripts.put(("id", user_id, ref), (url, transcript))
        payload = transcript.payload() | {"transcript_id": ref}
        ctx.emit("subtitle", payload)
        signature = hashlib.sha256("\n".join(record(s) for s in transcript.segments).encode()).hexdigest()
        key = (user_id, signature, language, VERSION, self.settings.deepseek_model)
        cached = self.results.get(key)
        budget = Budget(self.quota)
        if cached:
            summary, markdown = cached
            ctx.commit_billable(lambda: self.quota.finish(ref, True))
            ctx.emit("summary", summary)
            if markdown:
                ctx.emit("mindmap", {"markdown": markdown})
        else:
            outline = self._outline(ctx, budget, transcript, language)
            ctx.progress("summarizing")
            summary = self._collect(ctx, "summary", self.llm.chunks(
                ctx, budget, "summary", outline, language, max_tokens=2200, streaming=True,
            ))
            if not summary.strip():
                raise ApiError(502, "MODEL_EMPTY", "AI 未返回有效内容")
            ctx.commit_billable(lambda: self.quota.finish(ref, True))
            markdown = None
            try:
                ctx.progress("diagram")
                # Use the summary to avoid paying for the full transcript a second time.
                condensed = pack(summary.splitlines(), 9600)
                source = condensed[0] if len(condensed) == 1 else outline
                raw = self.llm.complete(ctx, budget, "map", source, language, max_tokens=850)
                lines = [line.strip()[:240] for line in raw.splitlines() if re.match(r"^#{1,4} \S", line.strip())]
                if not lines:
                    raise ApiError(502, "MODEL_EMPTY", "未返回可用的导图")
                markdown = "\n".join(lines[:36])
                ctx.emit("mindmap", {"markdown": markdown})
                self.results.put(key, (summary, markdown))
            except ApiError as exc:
                if exc.code not in {"JOB_CANCELLED", "JOB_TIMEOUT"}:
                    ctx.emit("notice", {"code": "DIAGRAM_UNAVAILABLE", "message": "摘要已完成，思维导图暂不可用"})
        quota = self.quota.remaining(user_id)
        self.transcripts.put(("id", user_id, ref), (url, transcript))
        # After committing the summary, an optional diagram error does not fail the summary.
        ctx.job.emit("quota", quota)
        return {"transcript_id": ref, "summary": summary, "mindmap": markdown, "subtitle": payload, "quota": quota}

    def chat(self, user_id, url, ref, question, language, consent, ctx):
        if ref:
            _, transcript = self.get_transcript(user_id, ref)
        else:
            transcript = self._transcript(url, ctx, user_id, consent)
        ctx.progress("answering")
        source = retrieve(transcript.segments, question)
        answer = self._collect(ctx, "answer", self.llm.chunks(
            ctx, Budget(self.quota), "chat", source, language, question=question, max_tokens=1200, streaming=True,
        ))
        if not answer.strip():
            raise ApiError(502, "MODEL_EMPTY", "AI 未返回有效内容")
        ctx.commit_billable(lambda: self.quota.finish(ctx.job.id, True))
        quota = self.quota.remaining(user_id)
        ctx.job.emit("quota", quota)
        return {"answer": answer, "quota": quota}
