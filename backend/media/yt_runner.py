"""Restricted yt-dlp child entrypoint. Input only on stdin; JSON result only on stdout."""

import json
import re
import shutil
import sys
from pathlib import Path
from urllib.parse import urlsplit

from yt_dlp import YoutubeDL
from yt_dlp.globals import plugin_dirs

# A child launched by an absolute script path gets this directory on sys.path.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from api_common import ApiError  # noqa: E402
from egress import safe_https  # noqa: E402

DEFAULT_FORMAT = "bestvideo+bestaudio/best"
FORMATS = re.compile(r"[a-zA-Z0-9_.-]{1,80}")
PROTOCOLS = {"https", "m3u8_native", "http_dash_segments"}
MEDIA_EXTS = {".mp4", ".webm", ".mkv", ".mov", ".m4a", ".aac", ".wav", ".opus", ".ogg", ".mp3", ".flac", ".mka", ".ts"}


def _url(value):
    try:
        return safe_https(value, limit=8192)
    except ApiError:
        return None


def _usable(fmt):
    return (FORMATS.fullmatch(str(fmt.get("format_id", ""))) and fmt.get("protocol") in PROTOCOLS
            and fmt.get("ext") and f".{fmt['ext']}" in MEDIA_EXTS and _url(fmt.get("url")))


class Quiet:
    def debug(self, message):
        pass

    warning = debug
    error = debug


class GuardedYDL(YoutubeDL):
    def urlopen(self, req):
        # Built-in HTTP proxy remains a second boundary for redirects and CDN requests.
        safe_https(req if isinstance(req, str) else req.url, limit=8192)
        return super().urlopen(req)


def _tracks(info):
    result = []
    for source, label in (("subtitles", "manual"), ("automatic_captions", "auto")):
        tracks = info.get(source) or {}
        ordered = ["zh-Hans", "zh", "zh-CN", "en", "ja", "ko", *tracks]
        for lang in dict.fromkeys(ordered):
            if lang == "danmaku":
                continue
            for entry in tracks.get(lang, ()):
                addr, ext = _url(entry.get("url")), entry.get("ext")
                if addr and ext in {"json3", "json", "vtt", "srt"}:
                    result.append({"language": lang[:40], "origin": label, "format": ext, "url": addr})
                    if len(result) >= (36 if label == "manual" else 64):
                        break
            if len(result) >= (36 if label == "manual" else 64):
                break
    return result


def _metadata(info, formats, ffmpeg):
    title = (info.get("title") or "未知标题")[:240]
    data = []
    for f in reversed(formats):
        if f.get("vcodec") in (None, "none"):
            continue
        height = f.get("height") or 0
        audible = f.get("acodec") not in (None, "none")
        data.append({
            "format_id": str(f["format_id"]), "ext": f["ext"],
            "resolution": f"{f.get('width') or '?'}x{height}" if height else "原始",
            "height": height, "filesize": f.get("filesize"),
            "filesize_approx": f.get("filesize_approx"), "has_audio": audible,
            "label": f"{height or '?'}p {f['ext'].upper()}" + ("" if audible else "（仅视频）"),
        })
    if ffmpeg and data and any(f.get("acodec") not in (None, "none") for f in formats):
        best = data[0]
        data.insert(0, {**best, "format_id": DEFAULT_FORMAT, "filesize": None, "filesize_approx": None,
                        "has_audio": True, "label": f"{best['height'] or '?'}p 最佳（含音频）"})
    tracks = _tracks(info)
    return {
        "id": str(info.get("id") or "")[:160], "title": title,
        "thumbnail": _url(info.get("thumbnail")), "duration": info.get("duration"),
        "uploader": (info.get("uploader") or info.get("channel") or "未知")[:120],
        "platform": str(info.get("extractor") or "yt-dlp")[:60],
        "view_count": info.get("view_count"), "upload_date": str(info.get("upload_date") or "")[:32],
        "description": (info.get("description") or "")[:200], "formats": data[:15],
        "subtitles": list(dict.fromkeys(t["language"] for t in tracks if t["origin"] == "manual")),
        "automatic_captions": list(dict.fromkeys(t["language"] for t in tracks if t["origin"] == "auto"))[:5],
        "tracks": tracks,
    }


def execute(cfg):
    plugin_dirs.value = []
    mode = cfg["mode"]
    if mode not in {"probe", "direct", "video", "audio"}:
        return {"error": "MEDIA_TOOL_FAILED"}
    requested = cfg.get("format") or DEFAULT_FORMAT
    if requested != DEFAULT_FORMAT and not FORMATS.fullmatch(requested):
        return {"error": "INVALID_FORMAT"}
    title_info = {}

    def select_formats(context):
        formats = [f for f in context.get("formats", ()) if _usable(f)]
        title_info["formats"] = formats
        forced = ("bestaudio/best" if mode == "audio" else
                  requested if requested != DEFAULT_FORMAT or (mode == "video" and cfg.get("ffmpeg")) else "best")
        if mode == "direct" and requested == DEFAULT_FORMAT:
            forced = "best"
        try:
            yield from ydl.build_format_selector(forced)({**context, "formats": formats})
        except (ValueError, KeyError):
            return

    results = []
    def check_duration(info, *, incomplete=False):
        if incomplete:
            return None
        duration = info.get("duration")
        if info.get("is_live") or not isinstance(duration, (float, int)) or not 0 < duration <= cfg["seconds"]:
            title_info["error"] = "MEDIA_DURATION"
            return "media duration outside policy"
        return None

    opts = {
        "quiet": True, "logger": Quiet(), "no_warnings": True, "cachedir": False,
        "allowed_extractors": [r"(?i)(?!generic$).+"], "enable_file_urls": False,
        "noplaylist": True, "playlist_items": "1", "playlistend": 1, "skip_playlist_after_errors": 1,
        "outtmpl": str(Path.cwd() / "asset.%(ext)s"),
        "proxy": cfg["proxy"], "geo_verification_proxy": cfg["proxy"],
        "socket_timeout": 7, "retries": 1, "fragment_retries": 1, "extractor_retries": 1,
        "max_filesize": cfg["bytes"], "concurrent_fragment_downloads": 1,
        "external_downloader": {"m3u8": "native"}, "format": select_formats,
        "ignore_no_formats_error": mode == "probe", "post_hooks": [results.append],
        "js_runtimes": {"node": {"path": shutil.which("node")}} if shutil.which("node") else {},
        "remote_components": set(),
    }
    if mode in {"video", "audio"}:
        opts["match_filter"] = check_duration
    if cfg.get("ffmpeg"):
        opts["ffmpeg_location"] = cfg["ffmpeg"]
        opts["merge_output_format"] = "mp4/mkv"
    try:
        with GuardedYDL(opts) as ydl:
            info = ydl.extract_info(cfg["url"], download=mode in {"video", "audio"})
            if title_info.get("error"):
                return {"error": title_info["error"]}
            if not info or info.get("_type") in {"playlist", "multi_video"}:
                return {"error": "MEDIA_UNSUPPORTED"}
            formats = title_info.get("formats", [])
            if mode == "probe":
                return {"data": _metadata(info, formats, cfg.get("ffmpeg"))}
            if mode == "direct":
                addr = _url(info.get("url"))
                if not addr or info.get("requested_formats") or info.get("protocol") != "https":
                    return {"error": "DIRECT_UNAVAILABLE"}
                return {"data": {"direct_url": addr, "ext": info.get("ext"), "filesize": info.get("filesize"),
                                 "title": (info.get("title") or "video")[:240]}}
            for name in reversed(results or [ydl.prepare_filename(info)]):
                file = Path(name)
                if file.is_file() and file.name == "asset" + file.suffix and file.suffix.lower() in MEDIA_EXTS:
                    return {"data": {"file": file.name, "title": (info.get("title") or "video")[:240]}}
            return {"error": "MEDIA_MISSING"}
    except Exception:
        if title_info.get("error"):
            return {"error": title_info["error"]}
        return {"error": "DIRECT_UNAVAILABLE" if mode == "direct" else "MEDIA_TOOL_FAILED"}


def main():
    data = json.loads(sys.stdin.buffer.read(16384))
    data["url"] = safe_https(data["url"], data["hosts"])
    # These settings come only from the trusted parent process.
    if urlsplit(data["proxy"]).scheme != "http":
        raise ValueError("guarded proxy required")
    result = execute(data)
    sys.stdout.write(json.dumps(result, ensure_ascii=True, allow_nan=False))


if __name__ == "__main__":
    main()
