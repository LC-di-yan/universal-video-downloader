from flask import Blueprint, g, jsonify

from api_common import ApiError, json_body, rate_limit, services, text_field
from auth import (
    AUTH_COOKIE,
    CSRF_COOKIE,
    DUMMY_HASH,
    create_token,
    hash_password,
    normalize_email,
    public_user,
    require_auth,
    verify_password,
)

bp = Blueprint("auth", __name__, url_prefix="/api/auth")


def _credentials(registering=False):
    # Apply a source limit even to invalid bodies and account names.
    rate_limit("auth-register-source" if registering else "auth-login-source", 12 if registering else 30)
    body = json_body()
    email = text_field(body, "email", limit=254)
    normalized = normalize_email(email)
    password = text_field(body, "password", limit=72, strip=False)
    cookie_session = body.get("session_mode", "bearer")
    if cookie_session not in ("bearer", "cookie"):
        raise ApiError(400, "INVALID_SESSION_MODE", "不支持的会话类型")
    if registering and len(password) < 12:
        raise ApiError(400, "WEAK_PASSWORD", "新密码至少需要 12 个字符")
    # Persist counters across restarts; don't store email addresses in rate buckets.
    import hashlib
    rate_limit("auth-register" if registering else "auth-login", 10,
               hashlib.sha256(normalized.encode()).hexdigest(), seconds=300)
    return email, normalized, password, cookie_session == "cookie"


def _start_session(user, cookie_session):
    settings = services().settings
    token, csrf = create_token(user["id"], settings, cookie_session)
    data = {"user": public_user(user)}
    if not cookie_session:
        data["token"] = token
    res = jsonify(success=True, data=data)
    res.headers["Cache-Control"] = "no-store"
    if cookie_session:
        cookie = {"max_age": settings.jwt_minutes * 60, "secure": settings.secure_cookie, "samesite": "Lax"}
        res.set_cookie(AUTH_COOKIE, token, httponly=True, path="/api", **cookie)
        res.set_cookie(CSRF_COOKIE, csrf, path="/", **cookie)
    return res


@bp.post("/register")
def register():
    _, email, password, cookie = _credentials(registering=True)
    user = services().db.register_user(email, hash_password(password))
    if user is None:
        raise ApiError(409, "REGISTRATION_FAILED", "无法注册此邮箱，请尝试登录或使用其他邮箱")
    return _start_session(user, cookie)


@bp.post("/login")
def login():
    email, _, password, cookie = _credentials()
    user = services().db.find_user(email)
    verified = verify_password(password, user["password_hash"] if user else DUMMY_HASH)
    if not user or not verified:
        raise ApiError(401, "INVALID_CREDENTIALS", "邮箱或密码错误")
    return _start_session(user, cookie)


@bp.get("/me")
@require_auth
def get_me(user):
    res = jsonify(success=True, data=public_user(user))
    res.headers["Cache-Control"] = "no-store"
    return res


@bp.post("/logout")
@require_auth
def logout(user):
    svc = services()
    claims = g.session_claims
    svc.db.revoke_session(claims["jti"], claims["exp"])
    svc.jobs.cancel_session(claims["jti"])
    res = jsonify(success=True)
    res.delete_cookie(AUTH_COOKIE, path="/api", httponly=True, secure=svc.settings.secure_cookie, samesite="Lax")
    res.delete_cookie(CSRF_COOKIE, path="/", secure=svc.settings.secure_cookie, samesite="Lax")
    return res
