"""Settings loaded once by the application factory."""

import os
import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent
DEFAULT_PLATFORMS = (
    "youtube.com", "youtu.be", "bilibili.com", "b23.tv",
    "douyin.com", "iesdouyin.com", "vimeo.com",
)


def _number(name: str, default: int, lower: int, upper: int) -> int:
    value = int(os.getenv(name, str(default)))
    if not lower <= value <= upper:
        raise ValueError(f"{name} 必须在 {lower} 到 {upper} 之间")
    return value


def _flag(name: str, default: bool = False) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    if value.lower() not in {"true", "false", "1", "0"}:
        raise ValueError(f"{name} 必须为 true 或 false")
    return value.lower() in {"true", "1"}


def _origin(value: str, *, local_http: bool = False) -> str:
    parts = urlsplit(value)
    allowed = parts.scheme == "https" or (
        local_http and parts.scheme == "http" and parts.hostname in {"localhost", "127.0.0.1", "::1"}
    )
    if (not allowed or not parts.hostname or parts.username is not None or parts.password is not None
            or parts.path not in {"", "/"} or parts.query or parts.fragment
            or parts.netloc.endswith(":") or not re.fullmatch(r"[a-zA-Z0-9.\[\]:-]+", parts.netloc)):
        raise ValueError("站点地址必须是无路径的 HTTPS 来源（本地开发可用 HTTP）")
    _ = parts.port
    return value.rstrip("/")


def _internal_proxy(value: str | None) -> str | None:
    if not value:
        return None
    parts = urlsplit(value)
    if parts.scheme != "http" or not parts.hostname or not parts.port or parts.username is not None or (
        parts.password is not None or parts.path not in {"", "/"} or parts.query or parts.fragment
    ):
        raise ValueError("EGRESS_PROXY 必须是可信出口的 HTTP 地址（含端口）")
    return value.rstrip("/")


def _binary(env_key, name):
    configured = os.getenv(env_key)
    binary = shutil.which(configured or name)
    if configured and not binary:
        raise ValueError(f"{env_key} 指定的程序不可执行")
    return str(Path(binary).resolve()) if binary else None


@dataclass(frozen=True)
class Settings:
    jwt_secret: str = field(repr=False)
    db_path: Path = ROOT / "data" / "app.db"
    media_dir: Path = ROOT / "downloads"
    frontend_url: str = "http://localhost:5173"
    cors_origins: tuple[str, ...] = ()
    secure_cookie: bool = False
    proxy_hops: int = 0
    media_hosts: tuple[str, ...] = DEFAULT_PLATFORMS
    egress_proxy: str | None = field(default=None, repr=False)
    ffmpeg: str | None = None
    ffprobe: str | None = None
    media_workers: int = 2
    ai_workers: int = 2
    queue_size: int = 8
    streams: int = 8
    max_upload_bytes: int = 64 * 1024
    max_download_bytes: int = 300 * 1024 * 1024
    max_media_cache_bytes: int = 900 * 1024 * 1024
    media_disk_reserve: int = 256 * 1024 * 1024
    max_video_seconds: int = 7200
    job_seconds: int = 600
    artifact_seconds: int = 900
    deepseek_key: str = field(default="", repr=False)
    deepseek_model: str = "deepseek-chat"
    openai_key: str = field(default="", repr=False)
    ai_daily_token_budget: int = 1_000_000
    asr_daily_seconds: int = 7200
    free_daily_limit: int = 3
    business_tz: ZoneInfo = field(default_factory=lambda: ZoneInfo("UTC"))
    jwt_minutes: int = 60
    stripe_key: str = field(default="", repr=False)
    stripe_webhook_secret: str = field(default="", repr=False)
    stripe_price: str = ""

    def __post_init__(self):
        secret = self.jwt_secret
        if (len(secret.encode()) < 32 or len(set(secret)) < 12
                or re.search(r"(?i)dev.secret|your.random|change|replace|placeholder|example", secret)):
            raise ValueError("JWT_SECRET 必须是独立生成的强随机密钥，禁止使用默认或示例值")
        if any((self.stripe_key, self.stripe_webhook_secret, self.stripe_price)):
            if (not re.fullmatch(r"(?:sk|rk)_(?:test|live)_[a-zA-Z0-9_]+", self.stripe_key)
                    or not re.fullmatch(r"whsec_[a-zA-Z0-9_]+", self.stripe_webhook_secret)
                    or not re.fullmatch(r"price_[a-zA-Z0-9_]+", self.stripe_price)):
                raise ValueError("开启 Stripe 时需要同时配置密钥、Webhook 密钥与 Price ID")
        if self.openai_key and not self.deepseek_key:
            raise ValueError("开启 ASR 时需同时配置 DeepSeek")
        if not self.media_hosts or any(not re.fullmatch(r"[a-z0-9-]+(?:\.[a-z0-9-]+)+", h) for h in self.media_hosts):
            raise ValueError("MEDIA_HOSTS 必须是明确的平台域名列表")
        if self.stripe_live and not self.secure_cookie:
            raise ValueError("Stripe 生产模式必须使用 HTTPS 前端")

    @property
    def stripe_live(self) -> bool:
        return self.stripe_key.startswith(("sk_live_", "rk_live_"))

    @classmethod
    def from_env(cls):
        load_dotenv(ROOT / ".env")
        env = os.getenv("APP_ENV", "development")
        if env not in {"development", "production"}:
            raise ValueError("APP_ENV 必须是 development 或 production")
        dev = env == "development"
        frontend_url = _origin(os.getenv("FRONTEND_URL", "http://localhost:5173"), local_http=dev)
        cors_origins = tuple(
            _origin(x.strip(), local_http=dev) for x in os.getenv("CORS_ORIGINS", "").split(",") if x.strip()
        )
        stripe = tuple(os.getenv(k, "") for k in ("STRIPE_SECRET_KEY", "STRIPE_WEBHOOK_SECRET", "STRIPE_PRICE_ID_MONTHLY"))
        payment_enabled = _flag("PAYMENT_ENABLED", default=any(stripe))
        if payment_enabled and not all(stripe):
            raise ValueError("PAYMENT_ENABLED 已启用，但 Stripe 配置不完整")
        asr = _flag("ASR_ENABLED")
        if asr and not os.getenv("OPENAI_API_KEY"):
            raise ValueError("ASR_ENABLED 已启用，但未配置 OPENAI_API_KEY")
        return cls(
            jwt_secret=os.getenv("JWT_SECRET", ""),
            db_path=Path(os.getenv("DB_PATH", ROOT / "data" / "app.db")).resolve(),
            media_dir=Path(os.getenv("MEDIA_DIR", ROOT / "downloads")).resolve(),
            frontend_url=frontend_url,
            cors_origins=cors_origins,
            secure_cookie=frontend_url.startswith("https://"),
            proxy_hops=_number("TRUSTED_PROXY_HOPS", 0, 0, 3),
            media_hosts=tuple(x.strip().lower() for x in os.getenv(
                "MEDIA_HOSTS", ",".join(DEFAULT_PLATFORMS)).split(",") if x.strip()),
            egress_proxy=_internal_proxy(os.getenv("EGRESS_PROXY")),
            ffmpeg=_binary("FFMPEG_PATH", "ffmpeg"),
            ffprobe=_binary("FFPROBE_PATH", "ffprobe"),
            media_workers=_number("MEDIA_WORKERS", 2, 1, 8),
            ai_workers=_number("AI_WORKERS", 2, 1, 8),
            queue_size=_number("JOB_QUEUE_SIZE", 8, 1, 64),
            streams=_number("SSE_CONNECTIONS", 8, 1, 64),
            max_download_bytes=_number("MAX_DOWNLOAD_MB", 300, 8, 2048) * 1024 * 1024,
            max_media_cache_bytes=_number("MAX_MEDIA_CACHE_MB", 900, 8, 16384) * 1024 * 1024,
            media_disk_reserve=_number("MEDIA_DISK_RESERVE_MB", 256, 16, 16384) * 1024 * 1024,
            max_video_seconds=_number("MAX_VIDEO_SECONDS", 7200, 60, 21600),
            job_seconds=_number("JOB_DEADLINE_SECONDS", 600, 30, 1800),
            artifact_seconds=_number("ARTIFACT_TTL_SECONDS", 900, 60, 3600),
            deepseek_key=os.getenv("DEEPSEEK_API_KEY", ""),
            deepseek_model=os.getenv("DEEPSEEK_MODEL", "deepseek-chat"),
            openai_key=os.getenv("OPENAI_API_KEY", "") if asr else "",
            ai_daily_token_budget=_number("AI_DAILY_TOKEN_BUDGET", 1_000_000, 1000, 100_000_000),
            asr_daily_seconds=_number("ASR_DAILY_SECONDS", 7200, 60, 86400),
            free_daily_limit=_number("FREE_DAILY_LIMIT", 3, 1, 100),
            business_tz=ZoneInfo(os.getenv("BUSINESS_TZ", "UTC")),
            jwt_minutes=_number("JWT_MINUTES", 60, 5, 1440),
            stripe_key=stripe[0] if payment_enabled else "",
            stripe_webhook_secret=stripe[1] if payment_enabled else "",
            stripe_price=stripe[2] if payment_enabled else "",
        )
