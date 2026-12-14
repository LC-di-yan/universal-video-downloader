import secrets
from dataclasses import replace

import pytest

from config import Settings
from main import create_app


@pytest.fixture
def settings(tmp_path):
    return Settings(
        secrets.token_urlsafe(48), db_path=tmp_path / "db" / "app.db", media_dir=tmp_path / "media",
        egress_proxy="http://127.0.0.1:1", deepseek_key="test-only-not-sent",
        media_disk_reserve=0, artifact_seconds=120, job_seconds=10,
    )


@pytest.fixture
def app(settings):
    app = create_app(settings)
    app.config["TESTING"] = True
    yield app
    app.extensions["services"].close()


@pytest.fixture
def client(app):
    return app.test_client()


@pytest.fixture
def svc(app):
    return app.extensions["services"]


@pytest.fixture
def account(client):
    res = client.post("/api/auth/register", json={"email": "alice@example.test", "password": "Unique test password"})
    assert res.status_code == 200
    data = res.json["data"]
    return data["user"], {"Authorization": "Bearer " + data["token"]}


@pytest.fixture
def payment_settings(settings):
    return replace(settings, stripe_key="sk_test_fixture", stripe_webhook_secret="whsec_fixture", stripe_price="price_fixture")
