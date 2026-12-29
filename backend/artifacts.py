"""Per-task workspaces and file response leases."""

import logging
import re
import secrets
import shutil
import tempfile
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from api_common import ApiError

logger = logging.getLogger(__name__)


@dataclass
class Artifact:
    file: Path
    filename: str
    owner: str
    expires: float
    size: int
    readers: int = 0


def display_filename(title, suffix):
    cleaned = re.sub(r'[\\/:*?"<>|\x00-\x1f\x7f]', "_", str(title)).strip(". ")[:110] or "video"
    stem = cleaned[:-len(suffix)] if suffix and cleaned.lower().endswith(suffix.lower()) else cleaned
    if re.fullmatch(r"(?i)CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9]", stem.split(".")[0]):
        stem = "_" + stem
    return stem + suffix


class Artifacts:
    def __init__(self, settings):
        self.root = settings.media_dir.resolve()
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.settings = settings
        self.lock = threading.RLock()
        self.active = set()
        self.items = {}

    def check_disk(self, directory):
        if shutil.disk_usage(directory).free < self.settings.media_disk_reserve:
            raise ApiError(507, "TEMP_DISK_FULL", "临时存储空间不足")
        size = 0
        for f in directory.rglob("*"):
            try:
                if not f.is_symlink() and f.is_file():
                    size += f.stat().st_size
            except FileNotFoundError:
                # yt-dlp moves/deletes intermediate media during postprocessing.
                continue
        if size > self.settings.max_download_bytes:
            raise ApiError(413, "MEDIA_TOO_LARGE", "媒体超过文件大小上限")

    @contextmanager
    def workspace(self):
        with self.lock:
            self.check_free()
            path = Path(tempfile.mkdtemp(prefix="task-", dir=self.root))
            self.active.add(path)
        try:
            yield path
        finally:
            with self.lock:
                self.active.discard(path)
                retained = any(x.file.parent == path for x in self.items.values())
            if not retained:
                shutil.rmtree(path, ignore_errors=True)

    def check_free(self):
        if shutil.disk_usage(self.root).free < self.settings.media_disk_reserve:
            raise ApiError(507, "TEMP_DISK_FULL", "临时存储空间不足")

    def publish(self, workspace, file, title, owner):
        raw = Path(file)
        file = raw.resolve()
        if workspace not in self.active or raw.is_symlink() or not file.is_file() or file.parent != workspace:
            raise ApiError(502, "MEDIA_MISSING", "没有可用的媒体文件")
        self.check_disk(workspace)
        result = Artifact(
            file, display_filename(title, file.suffix), owner,
            time.monotonic() + self.settings.artifact_seconds, file.stat().st_size,
        )
        artifact_id = secrets.token_hex(24)
        with self.lock:
            stored = sum(o.size for o in self.items.values()) + result.size
            if stored > self.settings.max_media_cache_bytes:
                raise ApiError(507, "TEMP_CACHE_FULL", "待下载文件已达到缓存上限，请稍后重试")
            self.items[artifact_id] = result
        logger.info("artifact_bytes=%s artifact_cache_bytes=%s media_free_bytes=%s",
                    result.size, stored, shutil.disk_usage(self.root).free)
        return artifact_id, result

    def lease(self, key, owner):
        with self.lock:
            obj = self.items.get(key)
            if not obj or owner != obj.owner or obj.expires <= time.monotonic() or not obj.file.is_file():
                raise ApiError(404, "FILE_NOT_FOUND", "下载文件不存在或已过期")
            obj.readers += 1

        def release():
            with self.lock:
                obj.readers = max(0, obj.readers - 1)
        return obj, release

    def sweep(self):
        cutoff = time.time() - (self.settings.job_seconds + self.settings.artifact_seconds + 15)
        with self.lock:
            now = time.monotonic()
            expired = [k for k, o in self.items.items() if o.readers == 0 and o.expires <= now]
            for key in expired:
                obj = self.items.pop(key)
                if obj.file.parent not in self.active:
                    shutil.rmtree(obj.file.parent, ignore_errors=True)
            retained = {o.file.parent for o in self.items.values()} | self.active
            for path in self.root.iterdir():
                if (path in retained or not re.fullmatch(r"task-[a-z0-9_]{8}", path.name)
                        or path.is_symlink() or not path.is_dir()):
                    continue
                try:
                    if path.stat().st_mtime < cutoff:
                        shutil.rmtree(path, ignore_errors=True)
                except FileNotFoundError:
                    continue
