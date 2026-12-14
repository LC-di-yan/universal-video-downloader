"""Isolated yt-dlp adapter; all download paths belong to their current job."""

import json
import sys
from pathlib import Path

from api_common import ApiError
from media.process import run

DEFAULT_FORMAT = "bestvideo+bestaudio/best"
ERRORS = {
    "INVALID_FORMAT": (400, "未知下载格式"),
    "DIRECT_UNAVAILABLE": (422, "此格式没有可用的单一媒体直链"),
    "MEDIA_DURATION": (413, "不支持直播或无法确认时长，或媒体超过时长限制"),
    "MEDIA_MISSING": (502, "没有可下载的媒体文件"),
    "MEDIA_UNSUPPORTED": (422, "只支持单个视频，不支持播放列表"),
    "MEDIA_TOOL_FAILED": (502, "平台解析失败，可能是不支持的媒体或平台访问受限"),
}


class VideoDownloader:
    def __init__(self, settings, artifacts, proxy):
        self.settings, self.artifacts, self.proxy = settings, artifacts, proxy
        self.runner = Path(__file__).resolve().parent / "media" / "yt_runner.py"

    def _call(self, mode, url, ctx, workspace, format_id=None):
        data = {
            "mode": mode, "url": url, "format": format_id, "ffmpeg": self.settings.ffmpeg,
            "proxy": self.proxy, "hosts": self.settings.media_hosts,
            "seconds": self.settings.max_video_seconds, "bytes": self.settings.max_download_bytes,
        }
        raw = run([sys.executable, "-B", self.runner], ctx, workspace, self.artifacts,
                  data=json.dumps(data, ensure_ascii=True).encode(), proxy=self.proxy)
        try:
            result = json.loads(raw)
        except ValueError:
            raise ApiError(502, "MEDIA_TOOL_FAILED", "媒体工具返回的数据无效") from None
        code = result.get("error")
        if code:
            status, msg = ERRORS.get(code, ERRORS["MEDIA_TOOL_FAILED"])
            raise ApiError(status, code, msg)
        return result["data"]

    def probe(self, url, ctx, workspace):
        return self._call("probe", url, ctx, workspace)

    def download(self, url, ctx, workspace, format_id=DEFAULT_FORMAT):
        result = self._call("video", url, ctx, workspace, format_id)
        return workspace / result["file"], result["title"]

    def audio(self, url, ctx, workspace):
        result = self._call("audio", url, ctx, workspace)
        return workspace / result["file"]

    def direct(self, url, ctx, workspace, format_id=DEFAULT_FORMAT):
        return self._call("direct", url, ctx, workspace, format_id)
