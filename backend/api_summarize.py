"""Authenticated background AI jobs and compatibility SSE endpoints."""

import re
from dataclasses import asdict

from flask import Blueprint, g, jsonify, request

from api_common import ApiError, idempotency_key, json_body, rate_limit, services, text_field
from api_jobs import begin_stream, queued, stream_response
from auth import require_auth
from prompts import LANGUAGE

bp = Blueprint("summarize", __name__, url_prefix="/api")


def _submit(user, kind):
    svc = services()
    if not svc.settings.deepseek_key:
        raise ApiError(503, "AI_DISABLED", "AI 服务尚未启用")
    user_id = user["id"]
    rate_limit("ai-" + kind, 20, str(user_id), seconds=120)
    body = json_body()
    language = text_field(body, "language", limit=10, default="zh")
    if language not in LANGUAGE:
        raise ApiError(400, "INVALID_LANGUAGE", "不支持的分析语言")
    consent, background = body.get("allow_asr", False), body.get("background", False)
    if type(consent) is not bool or type(background) is not bool:
        raise ApiError(400, "INVALID_FIELD", "allow_asr 和 background 必须是布尔值")
    ref, question = "", ""
    if kind == "chat":
        question = text_field(body, "question", limit=1800)
        ref = text_field(body, "transcript_id", limit=40, required=False)
        if ref:
            if not re.fullmatch(r"[0-9a-f]{40}", ref):
                raise ApiError(404, "TRANSCRIPT_NOT_FOUND", "字幕资料不存在或已过期")
            svc.summary.get_transcript(user_id, ref)
    url = svc.media.canonical(text_field(body, "url", limit=4096)) if not ref else None

    def run(ctx):
        if kind == "summary":
            return svc.summary.summarize(url, user_id, language, consent, ctx)
        return svc.summary.chat(user_id, url, ref, question, language, consent, ctx)

    manager = begin_stream() if not background else None
    try:
        job = svc.jobs.submit(
            f"user:{user_id}", kind, (url, language, consent, question, ref), run, pool="ai",
            key=idempotency_key(), reserve=lambda jid: svc.quota.reserve(user_id, jid),
            release=lambda jid: svc.quota.finish(jid, False),
            session_id=g.session_claims["jti"],
        )
    except BaseException:
        if manager:
            manager.stream_slots.release()
        raise
    if background:
        return queued(job)
    return stream_response(job, manager, cancel_on_close=True)


@bp.post("/summarize")
@require_auth
def summarize_video(user):
    return _submit(user, "summary")


@bp.post("/chat")
@require_auth
def chat_with_video(user):
    return _submit(user, "chat")


@bp.get("/transcripts/<ref>")
@require_auth
def transcript(ref, user):
    _, data = services().summary.get_transcript(user["id"], ref)
    offset = request.args.get("offset", "0")
    if not re.fullmatch(r"\d{1,5}", offset, re.ASCII):
        raise ApiError(400, "INVALID_PAGINATION", "字幕分页标识无效")
    offset = int(offset)
    if offset > len(data.segments):
        raise ApiError(400, "INVALID_PAGINATION", "字幕分页标识超出范围")
    end = offset + 120
    resp = jsonify(success=True, data={
        "segments": [asdict(row) for row in data.segments[offset:end]],
        "next_offset": end if end < len(data.segments) else None,
        "segment_count": len(data.segments), "language": data.language,
    })
    resp.headers["Cache-Control"] = "no-store"
    return resp


@bp.get("/quota")
@require_auth
def quota(user):
    resp = jsonify(success=True, data=services().quota.remaining(user["id"]))
    resp.headers["Cache-Control"] = "no-store"
    return resp
