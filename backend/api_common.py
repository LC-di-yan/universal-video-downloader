import hashlib
import ipaddress
import re

from flask import current_app, request


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str, *, retry_after: int | None = None):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.retry_after = retry_after

    def data(self):
        return {"code": self.code, "message": self.message, "detail": self.message}


def services():
    return current_app.extensions["services"]


def json_body() -> dict:
    if not request.is_json:
        raise ApiError(415, "JSON_REQUIRED", "请求必须使用 JSON")
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        raise ApiError(400, "INVALID_JSON", "请求应为 JSON 对象")
    return data


def text_field(data, name: str, *, limit: int, required: bool = True, default="", strip=True) -> str:
    value = data.get(name, default)
    if not isinstance(value, str):
        raise ApiError(400, "INVALID_FIELD", f"{name} 必须是文本")
    value = value.strip() if strip else value
    try:
        safe = len(value.encode("utf-8")) <= limit
    except UnicodeError:
        safe = False
    if not safe or (required and not value):
        raise ApiError(400, "INVALID_FIELD", f"{name} 为空、无效或超出长度限制")
    return value


def idempotency_key() -> str | None:
    key = request.headers.get("Idempotency-Key")
    if key is not None and not re.fullmatch(r"[a-zA-Z0-9_-]{16,80}", key):
        raise ApiError(400, "INVALID_REQUEST_ID", "请求幂等标识无效")
    return key


def source_key() -> str:
    source = request.remote_addr or "unknown"
    try:
        addr = ipaddress.ip_address(source)
        if addr.version == 6:
            source = str(addr.ipv4_mapped or ipaddress.ip_network((addr, 64), strict=False).network_address)
    except ValueError:
        source = "unknown"
    return hashlib.sha256(source.encode()).hexdigest()


def rate_limit(action: str, limit: int, user_key: str | None = None, *, seconds=60):
    storage = services().db
    keys = [(f"{action}:ip:{source_key()}", limit)]
    if user_key is not None:
        keys.append((f"{action}:subject:{user_key}", max(3, limit // 2)))
    if not storage.allow_rate(keys, seconds):
        raise ApiError(429, "RATE_LIMIT", "请求过多，请稍后再试", retry_after=seconds)
