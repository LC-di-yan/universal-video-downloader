from dataclasses import replace

import pytest

from api_common import ApiError
from auth import normalize_email
from config import Settings, _internal_proxy, _origin
from main import create_app


def test_rejects_missing_or_placeholder_secret():
    with pytest.raises(ValueError, match="JWT_SECRET"):
        Settings("")
    with pytest.raises(ValueError, match="JWT_SECRET"):
        Settings("a-random-placeholder-used-only-in-testing")


def test_origin_validates_local_and_public_sources():
    assert _origin("https://app.example.com") == "https://app.example.com"
    assert _origin("http://localhost:5173", local_http=True) == "http://localhost:5173"
    assert _origin("http://127.0.0.1:5173", local_http=True) == "http://127.0.0.1:5173"
    for value, local in (
        ("http://app.example.com", False),
        ("https://app.example.com/path", False),
        ("https://user@app.example.com", False),
        ("https://app.example.com?q=1", False),
    ):
        with pytest.raises(ValueError):
            _origin(value, local_http=local)


def test_invalid_signup_returns_json_before_work(client):
    res = client.post("/api/auth/register", json={"email": [], "password": "Valid test password"})
    assert res.status_code == 400
    assert res.json["code"] == "INVALID_FIELD"
    assert res.json["request_id"] == res.headers["X-Request-ID"]
    assert client.post("/api/auth/register", json={"email": "alice@example.test", "password": "密" * 26}).status_code == 400


def test_cookie_session_requires_csrf_and_logout_revokes(client):
    created = client.post("/api/auth/register", json={
        "email": "Alice@Example.test", "password": "Unique test password", "session_mode": "cookie",
    })
    data = created.json["data"]
    assert "token" not in data
    assert data["user"]["email"] == "alice@example.test"
    assert any("vid_session=" in c and "HttpOnly" in c for c in created.headers.getlist("Set-Cookie"))
    assert client.get("/api/auth/me").json["data"]["id"] == data["user"]["id"]
    assert client.post("/api/auth/logout", json={}).status_code == 403
    cookie = client.get_cookie("vid_session", path="/api")
    csrf = client.get_cookie("vid_csrf").value
    assert client.post("/api/auth/logout", json={}, headers={"X-CSRF-Token": csrf}).status_code == 200
    client.set_cookie("vid_session", cookie.value, path="/api")
    assert client.get("/api/auth/me").status_code == 401


def test_anonymous_ai_is_denied_without_job_or_quota(client, svc):
    for path in ("/api/summarize", "/api/chat"):
        response = client.post(path, json={"url": "https://www.youtube.com/watch?v=fixture"})
        assert response.status_code == 401
        assert response.json["code"] == "LOGIN_REQUIRED"
    assert not svc.jobs.jobs
    with svc.db.connection() as conn:
        assert not conn.execute("SELECT 1 FROM ai_reservations").fetchone()


def test_bearer_logout_revokes_previous_token(client, account):
    _, auth = account
    assert client.get("/api/auth/me", headers=auth).status_code == 200
    assert client.post("/api/auth/logout", headers=auth).status_code == 200
    assert client.get("/api/auth/me", headers=auth).status_code == 401


def test_account_limit_applies_before_repeated_bcrypt(client):
    request = {"email": "not-registered@test.example", "password": "Valid test password"}
    assert all(client.post("/api/auth/login", json=request).status_code == 401 for _ in range(5))
    res = client.post("/api/auth/login", json=request)
    assert res.status_code == 429
    assert res.headers["Retry-After"] == "300"


def test_normalize_email_lowercases_and_rejects_malformed():
    assert normalize_email("Alice@Example.COM") == "alice@example.com"
    for bad in ("not-an-email", "a@b", "", "a@b.ca" * 60):
        with pytest.raises(ApiError):
            normalize_email(bad)


def test_internal_proxy_requires_http_host_and_port():
    assert _internal_proxy("http://127.0.0.1:8888") == "http://127.0.0.1:8888"
    for bad in ("https://host:8080", "http://host", "http://user:pass@host:8080", "ftp://host:80"):
        with pytest.raises(ValueError):
            _internal_proxy(bad)


def test_cors_allowlist_does_not_reflect_other_origins(settings):
    app = create_app(replace(settings, cors_origins=("https://app.example.com",)))
    try:
        client = app.test_client()
        assert client.get("/api/health", headers={"Origin": "https://app.example.com"}).headers[
            "Access-Control-Allow-Origin"
        ] == "https://app.example.com"
        assert "Access-Control-Allow-Origin" not in client.get(
            "/api/health", headers={"Origin": "https://other.example.org"}
        ).headers
    finally:
        app.extensions["services"].close()
