"""Opaque thumbnail handles and bounded bitmap re-encoding."""

import secrets
import threading
import time
import warnings
from collections import OrderedDict
from io import BytesIO

from PIL import Image, UnidentifiedImageError

from api_common import ApiError
from egress import safe_https

MAX_SOURCE = 3 * 1024 * 1024
MAX_PIXELS = 8_000_000


def jpeg(data):
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(BytesIO(data), formats=["JPEG", "PNG", "WEBP", "GIF"]) as image:
                if image.width * image.height > MAX_PIXELS:
                    raise ValueError("image too large")
                image.thumbnail((800, 480))
                canvas = image.convert("RGB")
                out = BytesIO()
                canvas.save(out, "JPEG", quality=83)
                return out.getvalue()
    except (UnidentifiedImageError, Image.DecompressionBombError, Image.DecompressionBombWarning, OSError, ValueError):
        raise ApiError(502, "THUMBNAIL_INVALID", "平台未返回有效的受支持位图") from None


class Thumbnails:
    def __init__(self, fetch, ttl):
        self.fetch, self.ttl = fetch, ttl
        self.lock = threading.Lock()
        self.slots = threading.BoundedSemaphore(3)
        self.items = OrderedDict()

    def issue(self, url):
        if not url:
            return None
        try:
            url = safe_https(url, limit=8192)
        except ApiError:
            return None
        key = secrets.token_hex(22)
        with self.lock:
            self.items[key] = (time.monotonic() + self.ttl, url, None)
            while len(self.items) > 160:
                self.items.popitem(last=False)
        return "/api/proxy/thumbnail?id=" + key

    def get(self, key, ctx):
        with self.lock:
            item = self.items.get(key)
            if item and item[0] < time.monotonic():
                self.items.pop(key, None)
                item = None
        if not item:
            raise ApiError(404, "THUMBNAIL_NOT_FOUND", "缩略图已过期")
        if item[2]:
            return item[2]
        if not self.slots.acquire(blocking=False):
            raise ApiError(503, "THUMBNAIL_BUSY", "缩略图服务繁忙，请稍后再试")
        try:
            data = jpeg(self.fetch.read(item[1], ctx, MAX_SOURCE))
            with self.lock:
                if key in self.items:
                    self.items[key] = (*item[:2], data)
            return data
        finally:
            self.slots.release()

    def sweep(self):
        now = time.monotonic()
        with self.lock:
            for key in [key for key, item in self.items.items() if item[0] <= now]:
                self.items.pop(key, None)
