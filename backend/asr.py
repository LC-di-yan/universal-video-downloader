"""Optional Whisper provider and FFmpeg audio segmentation."""

import json
import logging
import math

import httpx
from openai import APIConnectionError, APIStatusError, OpenAI

from api_common import ApiError
from media.process import run
from transcripts import Transcript, normalize, segment

logger = logging.getLogger(__name__)
CHUNK_SECONDS = 600
MAX_ASR_FILE = 24 * 1024 * 1024


class ASR:
    def __init__(self, settings, media, artifacts, quota, proxy):
        self.settings, self.media, self.artifacts, self.quota = settings, media, artifacts, quota
        self.proxy = proxy

    @property
    def available(self):
        return bool(self.settings.openai_key and self.settings.ffmpeg and self.settings.ffprobe)

    def transcribe(self, url, ctx):
        if not self.available:
            raise ApiError(503, "ASR_UNAVAILABLE", "当前未启用语音转写或缺少媒体工具")
        settings = self.settings
        with self.artifacts.workspace() as workspace:
            ctx.progress("audio")
            audio = self.media.provider(url).audio(url, ctx, workspace).resolve()
            if audio.parent != workspace or not audio.is_file():
                raise ApiError(502, "MEDIA_MISSING", "没有可转写的音频")
            raw = run([settings.ffprobe, "-v", "error", "-protocol_whitelist", "file,pipe",
                       "-show_entries", "format=duration", "-of", "json", audio],
                      ctx, workspace, self.artifacts, stdout_limit=20000)
            try:
                duration = float(json.loads(raw)["format"]["duration"])
                if not math.isfinite(duration) or not 0 < duration <= settings.max_video_seconds:
                    raise ValueError("duration out of bounds")
            except (ValueError, KeyError, TypeError):
                raise ApiError(413, "MEDIA_DURATION", "无法确认音频时长或音频超过时长上限") from None
            parts = math.ceil(duration / CHUNK_SECONDS)
            segments, language = [], None
            for i in range(parts):
                ctx.progress("transcription", part=i + 1, total=parts)
                offset = i * CHUNK_SECONDS
                chunk = workspace / "asr-chunk.mp3"
                try:
                    run([settings.ffmpeg, "-nostdin", "-loglevel", "error", "-y", "-protocol_whitelist", "file,pipe",
                         "-ss", str(offset), "-i", audio, "-t", str(CHUNK_SECONDS), "-map", "0:a:0",
                         "-vn", "-sn", "-dn", "-ac", "1", "-ar", "16000", "-b:a", "64k", chunk],
                        ctx, workspace, self.artifacts)
                    if not chunk.is_file() or not 0 < chunk.stat().st_size <= MAX_ASR_FILE:
                        raise ApiError(422, "ASR_INPUT_SIZE", "音频分片不符合转写要求")
                    result = self._upload(chunk, ctx, math.ceil(min(CHUNK_SECONDS, duration - offset)))
                    language = language or (getattr(result, "language", "") or "")[:40]
                    entries = getattr(result, "segments", None) or []
                    if entries:
                        for row in entries:
                            start = min(CHUNK_SECONDS, max(0, row.start))
                            end = min(CHUNK_SECONDS, max(start, row.end))
                            segments.append(segment(row.text, offset + start, min(duration, offset + end)))
                    else:
                        segments.append(segment(getattr(result, "text", ""), offset, min(duration, offset + CHUNK_SECONDS)))
                finally:
                    chunk.unlink(missing_ok=True)
        return Transcript(language or "und", "asr", normalize(segments))

    def _upload(self, chunk, ctx, seconds):
        # Do not retry an ambiguous timeout after a potentially billable upload.
        for attempt in range(2):
            ctx.check()
            self.quota.charge("asr_seconds", seconds)
            timeout = min(60, ctx.remaining())
            transport = httpx.Client(proxy=self.proxy, trust_env=False, timeout=httpx.Timeout(timeout, connect=5))
            try:
                with OpenAI(api_key=self.settings.openai_key, base_url="https://api.openai.com/v1",
                            http_client=transport, timeout=timeout, max_retries=0) as client, chunk.open("rb") as audio:
                    result = client.audio.transcriptions.create(model="whisper-1", file=audio,
                                                                 response_format="verbose_json",
                                                                 timestamp_granularities=["segment"])
                    ctx.check()
                    logger.info("ASR 已完成 audio_seconds=%s", seconds)
                    return result
            except APIStatusError as exc:
                if exc.status_code == 429 and attempt == 0:
                    ctx.sleep(1)
                    continue
                raise ApiError(502, "ASR_FAILED", "语音转写服务暂不可用") from None
            except APIConnectionError:
                raise ApiError(502, "ASR_FAILED", "语音转写连接超时或已中断") from None
            finally:
                transport.close()
        raise ApiError(502, "ASR_FAILED", "语音转写服务暂不可用")
