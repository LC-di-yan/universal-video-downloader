import json
import re
import secrets

from flask import Blueprint, Response, g, jsonify, request, send_file

from api_common import ApiError, services
from auth import current_user
from jobs import Jobs

bp = Blueprint("jobs", __name__, url_prefix="/api")
SSE_HEADERS = {"Cache-Control": "no-store", "X-Accel-Buffering": "no"}
GUEST = "vid_guest"
FILE_ID = re.compile(r"[0-9a-f]{48}")


def _guest_owner():
    guest = request.cookies.get(GUEST, "")
    return "guest:" + guest if re.fullmatch(r"[a-zA-Z0-9_-]{32}", guest) else None


def actor(*, create=False):
    user = current_user(required=False)
    if user is not None:
        return f"user:{user['id']}", None
    guest = _guest_owner()
    if guest:
        return guest, None
    if create:
        new = secrets.token_urlsafe(24)
        return "guest:" + new, new
    raise ApiError(404, "JOB_NOT_FOUND", "任务或文件不存在")


def _existing(lookup):
    owner, _ = actor()
    try:
        return lookup(owner)
    except ApiError as err:
        # Logging in does not revoke the same browser's guest media capability.
        # Never use this fallback for a different account or for a Bearer session.
        guest = _guest_owner() if g.get("session_claims", {}).get("session") == "cookie" else None
        if err.status != 404 or not guest or guest == owner:
            raise
        return lookup(guest)


def _cookie(res, token):
    if token:
        res.set_cookie(GUEST, token, httponly=True, secure=services().settings.secure_cookie,
                       samesite="Lax", path="/api", max_age=86400)
    return res


def queued(job, guest=None):
    resp = jsonify(success=True, data=job.snapshot())
    resp.status_code = 202
    resp.headers["Cache-Control"] = "no-store"
    return _cookie(resp, guest)


def begin_stream():
    manager = services().jobs
    if not manager.stream_slots.acquire(blocking=False):
        raise ApiError(503, "STREAMS_BUSY", "等待队列繁忙，请稍后重试", retry_after=3)
    return manager


def stream_response(job, manager, *, after=0, cancel_on_close=False):
    def events():
        for event in Jobs.events(job, after):
            if event is None:
                yield b": heartbeat\n\n"
                continue
            seq, kind, data = event
            payload = "[DONE]" if kind == "done" else json.dumps(data, ensure_ascii=False)
            yield f"id: {seq}\nevent: {kind}\ndata: {payload}\n\n".encode()
    res = Response(events(), mimetype="text/event-stream", headers=SSE_HEADERS)

    @res.call_on_close
    def on_close():
        if cancel_on_close:
            manager.cancel_job(job)
        manager.stream_slots.release()
    return res


@bp.get("/jobs/<job_id>")
def job_status(job_id):
    job = _existing(lambda owner: services().jobs.get(owner, job_id))
    res = jsonify(success=True, data=job.snapshot())
    res.headers["Cache-Control"] = "no-store"
    return res


@bp.get("/jobs/<job_id>/events")
def job_events(job_id):
    job = _existing(lambda owner: services().jobs.get(owner, job_id))
    after = request.args.get("after") or request.headers.get("Last-Event-ID") or "0"
    if not re.fullmatch(r"\d{1,9}", after, re.ASCII) or int(after) > job.seq:
        raise ApiError(400, "INVALID_EVENT_CURSOR", "事件续传标识无效")
    return stream_response(job, begin_stream(), after=int(after))


@bp.delete("/jobs/<job_id>")
def cancel(job_id):
    manager = services().jobs
    job = _existing(lambda owner: manager.get(owner, job_id))
    manager.cancel_job(job)
    return jsonify(success=True, data=job.snapshot()), 202


def artifact_response(owner, artifact_id):
    if not FILE_ID.fullmatch(artifact_id):
        raise ApiError(404, "FILE_NOT_FOUND", "下载文件不存在或已过期")
    obj, released = services().artifacts.lease(artifact_id, owner)
    try:
        res = send_file(obj.file, as_attachment=True, download_name=obj.filename,
                        mimetype="application/octet-stream", conditional=True, max_age=0)
        # Ensure Response.close runs after Werkzeug closes the file wrapper.
        res.direct_passthrough = False
        res.headers["Cache-Control"] = "private, no-store"
        res.call_on_close(released)
        return res
    except BaseException:
        released()
        raise


@bp.get("/files/<artifact_id>")
def file_download(artifact_id):
    return _existing(lambda owner: artifact_response(owner, artifact_id))
