"""Provider dispatch and common descriptors."""

import re

from api_common import ApiError
from douyin import is_douyin_url
from downloader import DEFAULT_FORMAT
from egress import safe_https

SHARE_URL = re.compile(r'https://[^\s）\)"\'＞，。、；：！？》>\]]+', re.I)
FORMAT = re.compile(r"[a-zA-Z0-9_.-]{1,80}")


def choose_format(format_id):
    if not format_id or format_id == DEFAULT_FORMAT:
        return DEFAULT_FORMAT
    if not FORMAT.fullmatch(format_id) or format_id.lower() in {"best", "worst", "bestaudio", "bestvideo", "all", "audio", "video"}:
        raise ApiError(400, "INVALID_FORMAT", "请使用解析接口提供的格式")
    return format_id


def duration_string(duration):
    try:
        secs = int(duration or 0)
    except (TypeError, ValueError, OverflowError):
        return "未知"
    hours, mod = divmod(max(secs, 0), 3600)
    mins, secs = divmod(mod, 60)
    return f"{hours}:{mins:02}:{secs:02}" if hours else f"{mins}:{secs:02}"


class Media:
    def __init__(self, settings, artifacts, youtube_dl, douyin, thumbnails):
        self.settings, self.artifacts, self.thumbnails = settings, artifacts, thumbnails
        self.providers = [(is_douyin_url, douyin)]
        self.fallback = youtube_dl

    def canonical(self, value):
        match = SHARE_URL.search(value)
        candidate = (match[0] if match else value).rstrip(").,;!")
        return safe_https(candidate, self.settings.media_hosts)

    def provider(self, url):
        return next((service for match, service in self.providers if match(url)), self.fallback)

    def parse(self, url, ctx):
        with self.artifacts.workspace() as workspace:
            info = self.provider(url).probe(url, ctx, workspace)
        thumb = self.thumbnails.issue(info.pop("thumbnail", None))
        provider = self.provider(url)
        can_direct = provider is not self.fallback or any(f.get("has_audio") for f in info.get("formats", []))
        info.pop("tracks", None)
        return {**info, "thumbnail": thumb, "duration_string": duration_string(info.get("duration")),
                "capabilities": {"download": bool(info.get("formats")), "direct": bool(can_direct)}}

    def download(self, url, fmt, ctx, owner):
        with self.artifacts.workspace() as workspace:
            adapter = self.provider(url)
            if fmt != DEFAULT_FORMAT:
                offered = adapter.probe(url, ctx, workspace).get("formats", [])
                if not any(f["format_id"] == fmt for f in offered):
                    raise ApiError(400, "INVALID_FORMAT", "该视频没有这个下载格式")
            file, title = adapter.download(url, ctx, workspace, fmt)
            key, artifact = self.artifacts.publish(workspace, file, title, owner)
            return {"download_url": f"/api/files/{key}", "filename": artifact.filename, "size": artifact.size}

    def direct(self, url, fmt, ctx):
        with self.artifacts.workspace() as workspace:
            adapter = self.provider(url)
            if fmt != DEFAULT_FORMAT:
                offered = adapter.probe(url, ctx, workspace).get("formats", [])
                if not any(f["format_id"] == fmt for f in offered):
                    raise ApiError(400, "INVALID_FORMAT", "该视频没有这个下载格式")
                if any(f["format_id"] == fmt and f["has_audio"] is False for f in offered):
                    raise ApiError(422, "DIRECT_UNAVAILABLE", "此格式需要单独的音频轨，请使用服务端下载")
            return adapter.direct(url, ctx, workspace, fmt)
