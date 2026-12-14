"""Loopback-only browser fixture, using application routes and a real SQLite database."""

import hashlib
import secrets
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

from flask import jsonify
from waitress import serve

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from config import Settings  # noqa: E402
from main import create_app  # noqa: E402
from transcripts import Segment, Transcript  # noqa: E402


class MediaFixture:
    def probe(self, url, ctx, workspace):
        return {
            "id": "fixture", "title": "浏览器验收视频", "duration": 20, "platform": "模拟平台", "uploader": "本地夹具",
            "thumbnail": None, "formats": [{
                "format_id": "fixture720", "label": "720p MP4", "resolution": "1280x720",
                "ext": "mp4", "has_audio": True,
            }],
        }

    def download(self, url, ctx, workspace, requested):
        path = workspace / "asset.mp4"
        path.write_bytes(b"browser fixture media")
        return path, "浏览器验收视频"


class ModelFixture:
    def chunks(self, ctx, budget, kind, source, language, **kwargs):
        if kind == "chat":
            yield "回答："
            yield "视频提到了示例字幕。"
        else:
            yield "## 摘要\n"
            yield "这是本地模拟摘要。\n\n"
            yield "<img alt='无关图片' src='/missing-image'>"

    def complete(self, ctx, budget, kind, source, language, **kwargs):
        return "# 示例视频\n## 核心内容\n### 示例字幕"


def run(root):
    settings = Settings(secrets.token_urlsafe(48), db_path=root / "db.sqlite", media_dir=root / "tmp",
                        egress_proxy="http://127.0.0.1:1", deepseek_key="fixture", media_disk_reserve=0)
    app = create_app(settings)
    svc = app.extensions["services"]
    svc.media.fallback = MediaFixture()
    svc.summary.llm = ModelFixture()
    svc.summary.extractor.extract = lambda *_: Transcript("zh", "manual", (Segment(1.25, 2.0, "示例字幕"),))
    svc.stripe = SimpleNamespace(checkout=lambda order, email: SimpleNamespace(
        id="cs_test_" + order["order_no"], url="https://checkout.stripe.com/c/pay/cs_test_" + order["order_no"],
        payment_status="unpaid", status="open",
    ))

    @app.post("/fixture/paid/<order_no>")
    def simulate_confirmed_order(order_no):
        with svc.db.connection() as conn:
            order = conn.execute("SELECT * FROM orders WHERE order_no=?", (order_no,)).fetchone()
        if not order:
            return jsonify(error="missing"), 404
        ident = hashlib.sha256(order_no.encode()).hexdigest()[:10]
        svc.orders.handle("evt_" + ident, "checkout.session.completed", {
            "object": "checkout.session", "id": order["stripe_session_id"], "mode": "payment", "livemode": False,
            "payment_intent": "pi_" + ident, "payment_status": "paid", "amount_total": order["amount"],
            "currency": order["currency"], "client_reference_id": str(order["user_id"]),
            "metadata": {"order_no": order_no, "user_id": str(order["user_id"]), "plan_type": order["plan_type"]},
        }, False)
        return jsonify(ok=True)

    try:
        serve(app, host="127.0.0.1", port=8190, threads=12)
    finally:
        svc.close()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="viddown-browser-") as directory:
        run(Path(directory))
