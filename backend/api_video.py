import re
import time

from flask import Blueprint, Response, g, jsonify, request

from api_common import ApiError, idempotency_key, json_body, rate_limit, services, text_field
from api_jobs import _cookie, actor, artifact_response, begin_stream, queued
from downloader import DEFAULT_FORMAT
from jobs import Job, JobContext
from media.platforms import choose_format

bp = Blueprint("video", __name__, url_prefix="/api")


@bp.get("/capabilities")
def capabilities():
    svc = services()
    return jsonify(success=True, data={
        "ai": bool(svc.settings.deepseek_key), "asr": svc.asr.available,
        "payment": svc.stripe is not None, "free_daily_limit": svc.settings.free_daily_limit,
    })


def _submit(kind):
    svc = services()
    owner, guest = actor(create=True)
    rate_limit("media-" + kind, 20, owner)
    body = json_body()
    url = svc.media.canonical(text_field(body, "url", limit=4096))
    fmt = choose_format(text_field(body, "format_id", limit=100, required=False, default=DEFAULT_FORMAT))
    background = body.get("background", False)
    if type(background) is not bool:
        raise ApiError(400, "INVALID_FIELD", "background 必须是布尔值")
    key = idempotency_key()

    def run(ctx):
        ctx.progress(kind)
        if kind == "parse":
            return svc.media.parse(url, ctx)
        if kind == "download":
            return svc.media.download(url, fmt, ctx, owner)
        return svc.media.direct(url, fmt, ctx)

    slots = begin_stream() if not background else None
    try:
        job = svc.jobs.submit(owner, kind, (url, fmt), run, key=key, session_id=g.get("session_claims", {}).get("jti"))
        if background:
            return queued(job, guest)
        result = svc.jobs.wait(job)
        if kind == "download":
            resp = artifact_response(owner, result["download_url"].rsplit("/", 1)[-1])
        else:
            resp = jsonify(success=True, data=result)
            resp.headers["Cache-Control"] = "no-store"
        return _cookie(resp, guest)
    finally:
        if slots:
            slots.stream_slots.release()


@bp.post("/parse")
def parse_video():
    return _submit("parse")


@bp.post("/download")
def download_video():
    return _submit("download")


@bp.post("/direct-url")
def get_direct_url():
    return _submit("direct")


@bp.get("/proxy/thumbnail")
def proxy_thumbnail():
    rate_limit("thumbnail", 60)
    key = request.args.get("id", "")
    if not re.fullmatch(r"[0-9a-f]{44}", key):
        raise ApiError(404, "THUMBNAIL_NOT_FOUND", "缩略图标识无效或已过期")
    ctx = JobContext(Job("thumbnail", "", "thumbnail", "", time.monotonic() + 7))
    data = services().thumbnails.get(key, ctx)
    return Response(data, mimetype="image/jpeg", headers={
        "Cache-Control": "private, max-age=120", "Content-Security-Policy": "default-src 'none'; sandbox",
    })
