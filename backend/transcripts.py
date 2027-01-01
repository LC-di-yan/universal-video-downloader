"""Track normalization and format-specific, bounded subtitle parsing."""

import json
import math
import re
from dataclasses import asdict, dataclass
from html import unescape
from urllib.parse import parse_qs, urlencode, urlsplit

from api_common import ApiError
from egress import safe_https

MAX_TRACK = 2 * 1024 * 1024
MAX_TEXT_BYTES = 400_000
MAX_SEGMENTS = 12000
MAX_SEGMENT_CHARS = 1600
LANGS = ("zh-Hans", "zh", "zh-CN", "en", "ja", "ko")
BILI = ("bilibili.com", "b23.tv")


@dataclass(frozen=True)
class Segment:
    start: float
    end: float
    text: str


@dataclass(frozen=True)
class Transcript:
    language: str
    origin: str
    segments: tuple[Segment, ...]

    def payload(self, *, preview=120):
        items = [asdict(x) for x in self.segments[:preview]]
        return {
            "has_subtitle": bool(self.segments), "language": self.language,
            "subtitle_type": self.origin, "segments": items, "segment_count": len(self.segments),
            "full_text": " ".join(x["text"] for x in items), "has_more": len(self.segments) > len(items),
        }


def _number(x, default=0.0):
    try:
        f = float(x)
        return f if math.isfinite(f) else default
    except (TypeError, ValueError, OverflowError):
        return default


def segment(text, start, end):
    if not isinstance(text, str):
        return None
    text = " ".join(unescape(re.sub(r"<[^>\n]*>", "", text)).split())
    start = min(86400.0, max(0.0, _number(start)))
    end = min(86401.0, max(start, _number(end, start)))
    if text:
        return Segment(round(start, 3), round(end, 3), text[:MAX_SEGMENT_CHARS])
    return None


def _parse_json(data, typ):
    raw = json.loads(data)
    key = "events" if typ == "json3" else "body"
    body = raw.get(key, []) if isinstance(raw, dict) else raw
    if not isinstance(body, list):
        return
    for item in body:
        if not isinstance(item, dict):
            continue
        if typ == "json3":
            start = _number(item.get("tStartMs")) / 1000
            duration = _number(item.get("dDurationMs")) / 1000
            parts = item.get("segs")
            text = "".join(
                x["utf8"] for x in parts if isinstance(x, dict) and isinstance(x.get("utf8"), str)
            ) if isinstance(parts, list) else ""
            yield segment(text, start, start + duration)
        else:
            yield segment(item.get("content", item.get("text")), item.get("from", item.get("start")),
                          item.get("to", item.get("end")))


def _seconds(value):
    parts = value.replace(",", ".").split(":")
    secs = 0.0
    for part in parts:
        secs = 60 * secs + float(part)
    return secs


def _parse_vtt(data):
    text = data.decode("utf-8-sig", errors="replace")
    cue = re.compile(r"^((?:\d{2,3}:)?\d{2}:\d{2}[.,]\d{3})\s+-->\s+((?:\d{2,3}:)?\d{2}:\d{2}[.,]\d{3})(?:\s.*)?$")
    for block in re.split(r"\n[ \t]*\n", text.replace("\r\n", "\n").replace("\r", "\n")):
        lines = block.strip().splitlines()
        if not lines or lines[0].startswith(("NOTE", "STYLE", "REGION", "WEBVTT")):
            continue
        for i, line in enumerate(lines[:2]):
            timestamp = cue.fullmatch(line.strip())
            if timestamp:
                yield segment("\n".join(lines[i + 1:]), *map(_seconds, timestamp.groups()))
                break


def normalize(items):
    result = []
    size = 0
    for item in items:
        if not item:
            continue
        size += len(item.text.encode("utf-8"))
        if size > MAX_TEXT_BYTES:
            raise ApiError(413, "TRANSCRIPT_TOO_LARGE", "字幕超过分析上限，请分析较短的视频")
        if result and result[-1].text == item.text and abs(item.start - result[-1].start) < 0.35:
            continue
        result.append(item)
        if len(result) > MAX_SEGMENTS:
            raise ApiError(413, "TRANSCRIPT_TOO_LARGE", "字幕超过分析上限，请分析较短的视频")
    return tuple(sorted(result, key=lambda x: (x.start, x.end)))


def parse_track(data, format):
    if format in {"json", "json3"}:
        return normalize(_parse_json(data, format))
    if format in {"vtt", "srt"}:
        return normalize(_parse_vtt(data))
    return ()


def _bili_tracks(fetch, url, ctx):
    host = urlsplit(url).hostname or ""
    if not any(host == h or host.endswith("." + h) for h in BILI):
        return []
    headers = {"Referer": "https://www.bilibili.com/"}
    try:
        if host == "b23.tv" or host.endswith(".b23.tv"):
            with fetch.stream(url, ctx, hosts=BILI, headers=headers) as response:
                url = str(response.url)
        parsed = urlsplit(url)
        matched = re.match(r"/video/(BV[0-9A-Za-z]{10,12})(?:/|$)", parsed.path)
        if not matched:
            return []
        bvid = matched[1]
        page_no = int((parse_qs(parsed.query).get("p") or ["1"])[0])
        if not 1 <= page_no <= 1000:
            return []
        root = "https://api.bilibili.com/"
        view = json.loads(fetch.read(root + "x/web-interface/view?" + urlencode({"bvid": bvid}),
                                     ctx, 500000, hosts=BILI, headers=headers))["data"]
        pages = view.get("pages") or []
        if page_no > 1 and page_no > len(pages):
            return []
        cid = pages[page_no - 1]["cid"] if pages else view["cid"]
        listing = json.loads(fetch.read(root + "x/player/v2?" + urlencode({"bvid": bvid, "cid": cid}),
                                        ctx, 300000, hosts=BILI, headers=headers))["data"]
        result = []
        for track in (listing.get("subtitle") or {}).get("subtitles", [])[:48]:
            lan = str(track.get("lan") or "")[:40]
            addr = track["subtitle_url"]
            result.append({"url": "https:" + addr if addr.startswith("//") else addr,
                           "language": lan, "origin": "auto" if lan.startswith("ai-") else "manual",
                           "format": "json", "headers": headers})
        return result
    except ApiError as exc:
        if exc.code in {"JOB_CANCELLED", "JOB_TIMEOUT", "UNSAFE_MEDIA_URL", "EGRESS_DENIED"}:
            raise
        return []
    except (ValueError, TypeError, KeyError, IndexError, AttributeError):
        return []


class SubtitleExtractor:
    def __init__(self, media, fetch, artifacts):
        self.media, self.fetch, self.artifacts = media, fetch, artifacts

    def _try(self, tracks, ctx):
        rank = {lang: idx for idx, lang in enumerate(LANGS)}
        ordered = sorted(tracks, key=lambda t: (t["origin"] != "manual",
                         rank.get(t["language"].removeprefix("ai-"), 99),
                         {"json3": 0, "json": 1, "vtt": 2, "srt": 3}.get(t["format"], 9)))
        for track in ordered[:12]:
            try:
                addr = safe_https(track["url"], limit=8192)
                raw = self.fetch.read(addr, ctx, MAX_TRACK, headers=track.get("headers"), attempts=1)
                segments = parse_track(raw, track["format"])
                if segments:
                    return Transcript(track["language"], track["origin"], segments)
            except ApiError as exc:
                if exc.code in {"JOB_CANCELLED", "JOB_TIMEOUT", "EGRESS_DENIED", "TRANSCRIPT_TOO_LARGE"}:
                    raise
            except (ValueError, TypeError, UnicodeError):
                continue
        return None

    def extract(self, url, ctx):
        tracks = _bili_tracks(self.fetch, url, ctx)
        if found := self._try(tracks, ctx):
            return found
        with self.artifacts.workspace() as workspace:
            info = self.media.provider(url).probe(url, ctx, workspace)
        return self._try(info.get("tracks", []), ctx)
