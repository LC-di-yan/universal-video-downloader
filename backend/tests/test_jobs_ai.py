import threading
from dataclasses import replace

import pytest

from api_common import ApiError
from jobs import Jobs
from prompts import make, pack, retrieve
from transcripts import Segment, Transcript

URL = "https://www.youtube.com/watch?v=fixture"


def test_jobs_have_progress_heartbeat_idempotence_admission_and_cancellation(settings):
    settings = replace(settings, media_workers=1, queue_size=1)
    jobs = Jobs(settings)
    entered = threading.Event()

    def slow(ctx):
        ctx.progress("extracting")
        entered.set()
        ctx.sleep(5)
        return {}

    try:
        live = jobs.submit("alpha", "parse", {}, slow, key="fixture_request_key")
        assert entered.wait(3)
        retry = jobs.submit("alpha", "parse", {}, slow, key="fixture_request_key")
        assert live is retry
        with pytest.raises(ApiError) as err:
            jobs.submit("alpha", "parse", {"changed": True}, slow, key="fixture_request_key")
        assert err.value.code == "JOB_CONFLICT"
        waiting = jobs.submit("beta", "parse", {}, slow)
        with pytest.raises(ApiError) as err:
            jobs.submit("zeta", "parse", {}, slow)
        assert err.value.code == "QUEUE_FULL"
        with pytest.raises(ApiError) as err:
            jobs.get("beta", live.id)
        assert err.value.code == "JOB_NOT_FOUND"
        stream = jobs.events(live, heartbeat=0.01)
        assert next(stream)[1] == "progress"
        assert next(stream)[2]["stage"] == "extracting"
        assert next(stream) is None
        jobs.cancel_job(waiting)
        jobs.cancel_job(live)
        for job in (live, waiting):
            with pytest.raises(ApiError) as err:
                jobs.wait(job)
            assert err.value.code == "JOB_CANCELLED"
        assert next(stream)[1] == "error"
        assert list(stream) == []
    finally:
        jobs.close()


class FakeModel:
    def __init__(self):
        self.inputs = []

    def complete(self, ctx, budget, kind, data, language, **extra):
        self.inputs.append((kind, data))
        if kind == "map":
            return "# 根节点\n## 视频要点"
        return "笔记：" + ("记录了结尾" if "PRESERVE_END" in data else "中间要点")

    def chunks(self, ctx, budget, kind, data, language, **extra):
        self.inputs.append((kind, data))
        yield "第一段，"
        yield "第二段。"


def test_summary_chat_sse_and_transcript_ownership(app, client, svc, account, monkeypatch):
    user, auth = account
    long = tuple(Segment(i * 15.0, i * 15.0 + 2, "中英文A" * 70) for i in range(63)) + (
        Segment(1010.0, 1013.0, "PRESERVE_END 无遗漏的结尾"),
    )
    full = Transcript("zh", "manual", long)
    model = FakeModel()
    monkeypatch.setattr(svc.summary.extractor, "extract", lambda url, ctx: full)
    monkeypatch.setattr(svc.summary, "llm", model)
    response = client.post("/api/summarize", headers=auth, json={"url": URL, "background": True})
    assert response.status_code == 202
    job_id = response.json["data"]["job_id"]
    events = client.get(f"/api/jobs/{job_id}/events", headers=auth)
    try:
        body = events.data.decode("utf-8")
    finally:
        events.close()
    assert "event: summary" in body and "event: mindmap" in body
    assert "event: quota" in body and "event: done" in body
    assert sum(kind == "notes" for kind, _ in model.inputs) > 1
    assert any("记录了结尾" in data for kind, data in model.inputs if kind == "summary")
    assert client.get(f"/api/transcripts/{job_id}?offset=63", headers=auth).json["data"]["segments"][0]["start"] == 1010.0
    other = app.test_client().post("/api/auth/register", json={
        "email": "other@example.test", "password": "Different password here",
    }).json["data"]["token"]
    assert client.get(f"/api/transcripts/{job_id}", headers={"Authorization": "Bearer " + other}).status_code == 404
    with client.post("/api/chat", headers=auth, json={"transcript_id": job_id, "question": "解释 PRESERVE_END"}) as res:
        assert "event: answer" in res.data.decode("utf-8")
    assert svc.quota.remaining(user["id"])["remaining"] == 1
    assert any("PRESERVE_END" in data and "00:16:50" in data for kind, data in model.inputs if kind == "chat")


def test_prevalidation_and_no_subtitles_do_not_consume_quota(client, svc, account, monkeypatch):
    user, auth = account
    assert client.post("/api/summarize", headers=auth, json={"url": None}).status_code == 400
    monkeypatch.setattr(svc.summary.extractor, "extract", lambda *args: None)
    with client.post("/api/summarize", headers=auth, json={"url": URL}) as res:
        assert "NO_SUBTITLES" in res.data.decode("utf-8")
    assert svc.quota.remaining(user["id"])["remaining"] == 3


def test_diagram_failure_preserves_summary_and_commits_once(client, svc, account, monkeypatch):
    user, auth = account
    def fail(*a, **kw):
        raise ApiError(502, "MAP_DOWN", "导图暂不可用")
    model = FakeModel()
    monkeypatch.setattr(model, "complete", fail)
    monkeypatch.setattr(svc.summary, "llm", model)
    monkeypatch.setattr(svc.summary.extractor, "extract", lambda *args: Transcript("zh", "auto", (Segment(1, 2, "字幕"),)))
    with client.post("/api/summarize", headers=auth, json={"url": URL}) as res:
        data = res.data.decode("utf-8")
    assert "第一段" in data and "DIAGRAM_UNAVAILABLE" in data and "event: done" in data
    assert svc.quota.remaining(user["id"])["remaining"] == 2


def test_prompt_budgets_escape_input_and_retrieval_includes_ending():
    pieces = pack(['"\\' * 10000, "末尾样本"])
    assert len(pieces) > 1 and pieces[-1].endswith("末尾样本")
    assert all(estimate < 15500 for _, estimate in [make("notes", part, "zh") for part in pieces])
    cues = tuple(Segment(x, x + 1, "通用") for x in range(1020)) + (Segment(1050, 1051, "出现了阀门传感器"),)
    assert "[00:17:30" in retrieve(cues, "什么是阀门传感器")
