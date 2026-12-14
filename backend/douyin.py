"""Public Douyin metadata adapter. Access challenges are not solved by the service."""

import json
import re
from urllib.parse import parse_qs, urlencode, urlsplit

from api_common import ApiError
from egress import safe_https

DOUYIN_HOSTS = ("douyin.com", "iesdouyin.com")
PUBLIC_API = "https://www.iesdouyin.com/web/api/v2/aweme/iteminfo/"
VIDEO_ID = re.compile(r"[0-9]{8,24}")
FORMAT_ID = "douyin_mp4"


def is_douyin_url(url):
    host = urlsplit(url).hostname or ""
    return any(host == value or host.endswith("." + value) for value in DOUYIN_HOSTS)


def _parse_video_id(url):
    parsed = urlsplit(url)
    match = re.fullmatch(r"/(?:video|share/video)/([0-9]{8,24})/?", parsed.path)
    if match:
        return match.group(1)
    query = parse_qs(parsed.query)
    for field in ("modal_id", "aweme_id", "item_ids", "group_id"):
        value = (query.get(field) or [""])[0]
        if VIDEO_ID.fullmatch(value):
            return value
    return None


def _first_https(values):
    for entry in (values or [])[:8]:
        try:
            return safe_https(entry, limit=8192)
        except ApiError:
            continue
    return None


class DouyinParser:
    def __init__(self, settings, fetch, artifacts):
        self.settings = settings
        self.fetch = fetch
        self.artifacts = artifacts

    def _descriptor(self, url, ctx):
        video_id = _parse_video_id(url)
        headers = {"Referer": "https://www.douyin.com/"}
        if not video_id:
            with self.fetch.stream(url, ctx, hosts=DOUYIN_HOSTS, headers=headers) as response:
                video_id = _parse_video_id(str(response.url))
        if not video_id:
            raise ApiError(422, "MEDIA_UNSUPPORTED", "找不到公开的抖音视频编号")
        raw = self.fetch.read(
            PUBLIC_API + "?" + urlencode({"item_ids": video_id}), ctx, 1_000_000,
            hosts=DOUYIN_HOSTS, headers=headers,
        )
        try:
            item = json.loads(raw)["item_list"][0]
            info = item["video"]
            addr = _first_https(info.get("play_addr", {}).get("url_list"))
            cover = _first_https(info.get("cover", {}).get("url_list"))
            if str(item.get("aweme_id") or video_id) != video_id or not addr:
                raise ValueError("invalid descriptor")
            time_ms = info.get("duration") or item.get("duration")
            duration = int(time_ms) / 1000 if time_ms else None
            title = str(item.get("desc") or "抖音视频")[:240]
            author = str((item.get("author") or {}).get("nickname") or "抖音用户")[:120]
            height, width = int(info.get("height") or 0), int(info.get("width") or 0)
        except (KeyError, ValueError, TypeError, IndexError, AttributeError):
            raise ApiError(502, "PLATFORM_RESTRICTED", "未取得抖音公开媒体；服务不会绕过平台访问限制") from None
        result = {
            "id": video_id, "title": title, "thumbnail": cover, "duration": duration, "uploader": author,
            "platform": "抖音", "description": title[:200], "formats": [{
                "format_id": FORMAT_ID, "ext": "mp4", "label": "公开 MP4",
                "resolution": f"{width}x{height}" if width and height else "原始",
                "height": height, "filesize": None, "filesize_approx": None, "has_audio": None,
            }],
            "subtitles": [], "automatic_captions": [], "tracks": [],
        }
        return result, addr

    def probe(self, url, ctx, workspace):
        return self._descriptor(url, ctx)[0]

    def _check_format(self, format_id):
        if format_id not in {FORMAT_ID, "bestvideo+bestaudio/best"}:
            raise ApiError(400, "INVALID_FORMAT", "抖音不支持该格式")

    def direct(self, url, ctx, workspace, format_id="bestvideo+bestaudio/best"):
        self._check_format(format_id)
        info, media = self._descriptor(url, ctx)
        return {"direct_url": media, "ext": "mp4", "filesize": None, "title": info["title"]}

    def download(self, url, ctx, workspace, format_id="bestvideo+bestaudio/best"):
        self._check_format(format_id)
        info, media = self._descriptor(url, ctx)
        if not info["duration"] or not 0 < info["duration"] <= self.settings.max_video_seconds:
            raise ApiError(413, "MEDIA_DURATION", "视频时长未知或超过上限")
        tmp = workspace / "asset.part"
        dest = workspace / "asset.mp4"
        with self.fetch.stream(media, ctx) as resp, tmp.open("xb") as out:
            content_type = resp.headers.get("content-type", "").split(";")[0]
            if content_type not in {"video/mp4", "application/octet-stream"}:
                raise ApiError(502, "INVALID_MEDIA", "平台没有返回 MP4 媒体")
            for chunk in self.fetch.chunks(resp, ctx, self.settings.max_download_bytes):
                out.write(chunk)
                self.artifacts.check_free()
        with tmp.open("rb") as f:
            if f.read(12)[4:8] != b"ftyp":
                raise ApiError(502, "INVALID_MEDIA", "平台没有返回有效的 MP4 媒体")
        tmp.replace(dest)
        return dest, info["title"]

    def audio(self, url, ctx, workspace):
        return self.download(url, ctx, workspace)[0]
