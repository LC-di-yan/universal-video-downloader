"""Flask application factory; importing this module does not open sockets or databases."""

import atexit
import logging
import os
import secrets
import sqlite3
import threading
from pathlib import Path
from types import SimpleNamespace

import click
from flask import Flask, g, jsonify, request
from flask_cors import CORS
from werkzeug.exceptions import HTTPException
from werkzeug.middleware.proxy_fix import ProxyFix

from api_auth import bp as auth_bp
from api_common import ApiError
from api_jobs import bp as jobs_bp
from api_payment import WEBHOOK_LIMIT
from api_payment import bp as payment_bp
from api_summarize import bp as summarize_bp
from api_video import bp as video_bp
from artifacts import Artifacts
from asr import ASR
from config import Settings
from database import Database
from douyin import DouyinParser
from downloader import VideoDownloader
from egress import EgressProxy, Fetch
from jobs import Jobs
from llm import LLM
from media.platforms import Media
from media.thumbnail import Thumbnails
from payments import Orders, _string_id
from quota import Quota
from stripe_gateway import StripeGateway
from summarizer import VideoSummarizer

logger = logging.getLogger(__name__)


def _services(settings):
    db = Database(settings.db_path)
    db.migrate()
    artifacts = Artifacts(settings)
    artifacts.sweep()
    guard = None
    proxy = settings.egress_proxy
    if proxy is None:
        guard = EgressProxy(("127.0.0.1", 0), max_seconds=settings.job_seconds + 30)
        threading.Thread(target=guard.serve_forever, name="egress-guard", daemon=True).start()
        proxy = f"http://127.0.0.1:{guard.server_address[1]}"
    fetch = Fetch(proxy)
    jobs = Jobs(settings)
    quota = Quota(db, settings)
    thumbs = Thumbnails(fetch, settings.artifact_seconds)
    media = Media(settings, artifacts, VideoDownloader(settings, artifacts, proxy),
                  DouyinParser(settings, fetch, artifacts), thumbs)
    from transcripts import SubtitleExtractor
    asr = ASR(settings, media, artifacts, quota, proxy)
    summary = VideoSummarizer(settings, SubtitleExtractor(media, fetch, artifacts), asr, LLM(settings, proxy), quota)
    stop = threading.Event()

    def maintenance():
        while not stop.wait(30):
            for resource in (jobs, artifacts, thumbs, summary, quota):
                try:
                    resource.sweep()
                except Exception as exc:
                    logger.warning("资源回收暂未完成 type=%s", type(exc).__name__)
    worker = threading.Thread(target=maintenance, name="maintenance", daemon=True)
    worker.start()

    def close():
        if stop.is_set():
            return
        stop.set()
        worker.join(timeout=6)
        jobs.close()
        if guard:
            guard.shutdown()
            guard.server_close()
    atexit.register(close)

    return SimpleNamespace(settings=settings, db=db, jobs=jobs, artifacts=artifacts, thumbnails=thumbs, quota=quota,
                           media=media, asr=asr, summary=summary, orders=Orders(db, settings.stripe_live),
                           stripe=StripeGateway(settings) if settings.stripe_key else None, close=close)


def create_app(settings=None):
    settings = settings or Settings.from_env()
    svc = _services(settings)
    app = Flask(__name__, static_folder=None)
    app.config.update(MAX_CONTENT_LENGTH=WEBHOOK_LIMIT, USE_X_SENDFILE=False)
    app.extensions["services"] = svc
    if settings.proxy_hops:
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=settings.proxy_hops)
    if settings.cors_origins:
        CORS(app, resources={r"/api/.*": {"origins": list(settings.cors_origins)}}, supports_credentials=False,
             allow_headers=["Content-Type", "Authorization", "Idempotency-Key", "X-CSRF-Token", "Last-Event-ID"],
             expose_headers=["Content-Disposition", "X-Request-ID", "Retry-After"], max_age=300)
    for blueprint in (auth_bp, payment_bp, summarize_bp, video_bp, jobs_bp):
        app.register_blueprint(blueprint)

    @app.before_request
    def request_context():
        g.request_id = secrets.token_hex(12)
        if request.endpoint != "payment.stripe_webhook":
            request.max_content_length = settings.max_upload_bytes

    @app.after_request
    def security_headers(res):
        res.headers["X-Request-ID"] = g.get("request_id", "")
        res.headers["X-Content-Type-Options"] = "nosniff"
        res.headers["Referrer-Policy"] = "no-referrer"
        res.headers.setdefault("Cache-Control", "no-store")
        # The SPA is hosted separately; responses from the API are not documents.
        res.headers.setdefault("Content-Security-Policy", "default-src 'none'; frame-ancestors 'none'; sandbox")
        return res

    @app.errorhandler(ApiError)
    def api_error(err):
        res = jsonify(err.data() | {"request_id": g.get("request_id", "")})
        res.status_code = err.status
        if err.retry_after:
            res.headers["Retry-After"] = str(err.retry_after)
        return res

    @app.errorhandler(HTTPException)
    def http_error(err):
        messages = {404: "接口不存在", 405: "请求方法不受支持", 413: "请求体超过大小限制",
                    416: "文件读取范围无效", 415: "请求格式不受支持"}
        code = int(err.code or 500)
        res = api_error(ApiError(code, f"HTTP_{code}", messages.get(code, "请求未能完成")))
        for name, value in err.get_headers():
            if name.lower() in {"allow", "content-range"}:
                res.headers[name] = value
        return res

    @app.errorhandler(Exception)
    def unexpected(err):
        logger.error("API 异常 request_id=%s endpoint=%s exception=%s",
                     g.get("request_id"), request.endpoint, type(err).__name__)
        if isinstance(err, sqlite3.OperationalError):
            if "locked" in str(err).lower() or "busy" in str(err).lower():
                return api_error(ApiError(503, "DB_BUSY", "服务繁忙，请稍后重试", retry_after=2))
            if "full" in str(err).lower():
                return api_error(ApiError(507, "STORAGE_FULL", "持久存储空间不足"))
        return api_error(ApiError(500, "INTERNAL", "服务内部错误，请稍后再试"))

    @app.get("/api/health")
    def health():
        return jsonify(status="ok")

    @app.get("/api/ready")
    def ready():
        svc.artifacts.check_free()
        if not svc.db.ready():
            raise ApiError(503, "SCHEMA_NOT_READY", "数据库未就绪")
        return jsonify(status="ready", ffmpeg=bool(settings.ffmpeg), asr=svc.asr.available)

    @app.cli.command("db-backup")
    @click.argument("destination", type=click.Path(path_type=Path))
    def backup(destination):
        svc.db.backup(destination)
        click.echo("备份已生成并通过 SQLite 快速完整性校验。")

    @app.cli.command("payments-reconcile")
    @click.option("--apply", is_flag=True, help="处理已绑定 Session；不加选项时只列出待核对数量。")
    @click.option("--allow-live", is_flag=True, help="确认允许访问 Stripe 生产环境。")
    @click.option("--after", type=click.IntRange(min=0), default=0, show_default=True)
    @click.option("--limit", type=click.IntRange(1, 100), default=30, show_default=True)
    @click.option("--session", "session_id", help="用从 Stripe 后台核实的会话标识补绑订单。")
    def reconcile(apply, allow_live, after, limit, session_id):
        rows = svc.orders.pending(after=after, limit=limit)
        with svc.db.connection() as conn:
            review = conn.execute("SELECT count(*) FROM stripe_events WHERE verdict IN ('review','retry')").fetchone()[0]
            unbound = conn.execute("SELECT count(*) FROM orders WHERE stripe_session_id IS NULL AND status IN ('creating','pending')").fetchone()[0]
        click.echo(f"本批已绑定待核对：{len(rows)}；未绑定：{unbound}；需人工核对的事件：{review}")
        if not apply:
            return
        if not svc.stripe or (svc.settings.stripe_live and not allow_live):
            raise click.ClickException("支付未启用，或未确认允许核对生产账单")
        if session_id is not None:
            if not _string_id(session_id, "cs_"):
                raise click.ClickException("支付会话标识无效")
            try:
                session = svc.stripe.retrieve(session_id)
                event_type = "checkout.session.expired" if session.status == "expired" else "checkout.session.completed"
                verdict = svc.orders.handle(
                    svc.stripe.reconciliation_id(session), event_type, session.to_dict(), session.livemode
                )
            except Exception as exc:
                raise click.ClickException(f"核对失败 ({type(exc).__name__})") from None
            click.echo(f"核对结果：{verdict}")
            return
        failed = 0
        for row in rows:
            try:
                session = svc.stripe.retrieve(row["stripe_session_id"])
                event_type = "checkout.session.expired" if session.status == "expired" else "checkout.session.completed"
                verdict = svc.orders.handle(
                    svc.stripe.reconciliation_id(session), event_type, session.to_dict(), session.livemode
                )
                click.echo(f"{row['order_no']}: {verdict}")
            except Exception as exc:
                failed += 1
                click.echo(f"{row['order_no']}: 核对失败 ({type(exc).__name__})", err=True)
        if rows:
            click.echo(f"下一批使用 --after {rows[-1]['id']}")
        if failed:
            raise click.ClickException("部分订单无法核对，请调查并重试")
    return app


def serve():
    from waitress import serve as serve_wsgi

    settings = Settings.from_env()
    threads = int(os.getenv("APP_THREADS", "20"))
    if not settings.streams + 4 <= threads <= 128:
        raise ValueError("APP_THREADS 必须比 SSE_CONNECTIONS 至少多 4，且不得超过 128")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    app = create_app(settings)
    try:
        serve_wsgi(app, host=os.getenv("APP_HOST", "127.0.0.1"), port=int(os.getenv("APP_PORT", "8000")),
                   threads=threads, channel_timeout=60, max_request_body_size=WEBHOOK_LIMIT,
                   max_request_header_size=16384,
                   clear_untrusted_proxy_headers=not settings.proxy_hops)
    finally:
        app.extensions["services"].close()


if __name__ == "__main__":
    serve()
