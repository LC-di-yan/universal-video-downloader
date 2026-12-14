"""Password hashing and authenticated API sessions."""

import hmac
import re
import secrets
from datetime import timedelta
from functools import wraps

import bcrypt
import jwt
from flask import g, request

from api_common import ApiError, services
from database import utcnow, vip_active

AUTH_COOKIE = "vid_session"
CSRF_COOKIE = "vid_csrf"
JWT_ALGORITHM = "HS256"
ISSUER = "viddownai"
AUDIENCE = "viddownai-api"
# Public timing-only bcrypt verifier; never a user's password hash.
DUMMY_HASH = bcrypt.hashpw(b"dummy login timing value", bcrypt.gensalt(rounds=12)).decode()
EMAIL = re.compile(r"[a-zA-Z0-9.!#$%&'*+/=?^_{|}~-]+@[a-zA-Z0-9-]+(?:\.[a-zA-Z0-9-]+)+", re.ASCII)


def normalize_email(value: str):
    if len(value) > 254 or not EMAIL.fullmatch(value) or len(value.split("@", 1)[0]) > 64:
        raise ApiError(400, "INVALID_EMAIL", "邮箱格式不正确")
    return value.lower()


def hash_password(password: str):
    return bcrypt.hashpw(password.encode(), bcrypt.gensalt(rounds=12)).decode()


def verify_password(password: str, hashed: str):
    try:
        return bcrypt.checkpw(password.encode(), hashed.encode())
    except (ValueError, TypeError, UnicodeError):
        return False


def create_token(user_id, settings, cookie_session=False):
    now = utcnow()
    payload = {
        "sub": str(user_id), "iss": ISSUER, "aud": AUDIENCE,
        "iat": now, "exp": now + timedelta(minutes=settings.jwt_minutes),
        "jti": secrets.token_urlsafe(24), "session": "cookie" if cookie_session else "bearer",
    }
    if cookie_session:
        payload["csrf"] = secrets.token_urlsafe(24)
    return jwt.encode(payload, settings.jwt_secret, algorithm=JWT_ALGORITHM), payload.get("csrf")


def decode_token(token, settings):
    try:
        claims = jwt.decode(
            token, settings.jwt_secret, algorithms=[JWT_ALGORITHM],
            issuer=ISSUER, audience=AUDIENCE,
            options={"require": ["sub", "iss", "aud", "iat", "exp", "jti", "session"]},
        )
        if not isinstance(claims["sub"], str) or not re.fullmatch(r"[1-9][0-9]{0,17}", claims["sub"]):
            raise ValueError("invalid subject")
        if claims["session"] not in {"cookie", "bearer"} or not re.fullmatch(r"[\w-]{32}", claims["jti"], re.ASCII):
            raise ValueError("invalid session")
        return claims
    except jwt.ExpiredSignatureError:
        raise ApiError(401, "SESSION_EXPIRED", "会话已过期，请重新登录") from None
    except (jwt.InvalidTokenError, ValueError, TypeError):
        raise ApiError(401, "INVALID_SESSION", "无效会话，请重新登录") from None


def current_user(*, required=True):
    if hasattr(g, "identity"):
        if g.identity is None and required:
            raise ApiError(401, "LOGIN_REQUIRED", "请先登录")
        return g.identity
    svc = services()
    header = request.headers.get("Authorization", "")
    cookie = request.cookies.get(AUTH_COOKIE)
    mode = "bearer" if header else "cookie"
    token = header[7:].strip() if header.lower().startswith("bearer ") else (cookie if not header else "")
    if not token:
        if required or header:
            raise ApiError(401, "LOGIN_REQUIRED", "请先登录")
        g.identity = None
        return None
    try:
        claims = decode_token(token, svc.settings)
        if claims["session"] != mode or svc.db.session_revoked(claims["jti"]):
            raise ApiError(401, "INVALID_SESSION", "无效会话，请重新登录")
        user = svc.db.get_user(int(claims["sub"]))
        if user is None:
            raise ApiError(401, "INVALID_SESSION", "无效会话，请重新登录")
    except ApiError:
        if required or header:
            raise
        g.identity = None
        return None
    if mode == "cookie" and request.method not in {"GET", "HEAD", "OPTIONS"}:
        expected = claims.get("csrf") or ""
        got = request.headers.get("X-CSRF-Token", "")
        if not expected or not got or not hmac.compare_digest(expected.encode(), got.encode()):
            raise ApiError(403, "CSRF_REQUIRED", "会话校验失败，请刷新后重试")
    g.identity = user
    g.session_claims = claims
    return user


def require_auth(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        return fn(*args, **kwargs, user=current_user())
    return wrapper


def public_user(user):
    return {
        "id": user["id"], "email": user["email"], "is_vip": vip_active(user, utcnow()),
        "vip_expire_at": user["vip_expire_at"],
    }
