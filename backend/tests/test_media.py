import re
import socket
import sys
import time
from dataclasses import replace
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

import psutil
import pytest
from PIL import Image

from api_common import ApiError
from artifacts import Artifacts, display_filename
from asr import ASR
from douyin import _parse_video_id, is_douyin_url
from downloader import DEFAULT_FORMAT
from egress import open_pinned, public_addr, resolve_public, safe_https
from media.platforms import choose_format, duration_string
from media.process import run
from media.thumbnail import jpeg
from transcripts import MAX_SEGMENTS, MAX_TEXT_BYTES, Segment, _seconds, normalize, parse_track


def test_url_validation_uses_host_boundaries_and_https():
    assert safe_https("https://WWW.YouTube.com:443/watch?v=test#section", ("youtube.com",)) == "https://www.youtube.com/watch?v=test"
    for url in ("http://youtube.com/", "https://cdn.example.org/", "https://youtube.com.example.org/"):
        with pytest.raises(ApiError):
            safe_https(url, ("youtube.com",))


@pytest.mark.parametrize("url", [
    "youtube.com/watch",                 # 无 HTTPS scheme
    "https://user:pass@youtube.com/",    # 嵌入用户名/密码
    "https://youtube.com:8443/",       # 非 443 端口
    "https://127.0.0.1/watch",          # 回环 IPv4
    "https://[::1]/watch",              # 回环 IPv6
])
def test_safe_https_rejects_non_scheme_credentials_private_and_port_urls(url):
    with pytest.raises(ApiError) as exc:
        safe_https(url, ("youtube.com",))
    assert exc.value.code == "UNSAFE_MEDIA_URL"


def test_safe_https_normalizes_443_and_keeps_query_drops_fragment():
    assert safe_https("https://youtube.com:443/watch?v=1#frag", ("youtube.com",)) == "https://youtube.com/watch?v=1"


@pytest.mark.parametrize("address", ["127.0.0.1", "10.3.4.5", "169.254.1.1", "100.64.0.1", "::1", "fd00::5", "::ffff:127.0.0.1"])
def test_nonpublic_destinations_are_rejected(address):
    assert not public_addr(address)


def test_guard_rejects_mixed_dns_and_pins_without_resolving_again():
    good = (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("93.184.216.34", 443))
    bad = good[:-1] + (("10.3.4.5", 443),)
    with pytest.raises(ApiError):
        resolve_public("media.example.org", resolver=lambda *a, **kw: [good, bad])
    assert resolve_public("media.example.org", resolver=lambda *a, **kw: [good]) == [(good[0], good[-1])]
    connected = []
    stream = SimpleNamespace(settimeout=lambda value: None, connect=lambda address: connected.append(address))
    assert open_pinned("media.example.org", resolve=lambda host: [(good[0], good[-1])],
                       socket_factory=lambda *args: stream) is stream
    assert connected == [good[-1]]


def test_thumbnail_is_reencoded_without_metadata(client, svc, monkeypatch):
    buf = BytesIO()
    Image.new("RGBA", (900, 500), "white").save(buf, "PNG")
    raw = buf.getvalue()
    addr = "https://thumb.example.org/cover"
    monkeypatch.setattr(svc.thumbnails.fetch, "read", lambda x, *args: raw if x == addr else b"")
    res = client.get(svc.thumbnails.issue(addr))
    assert res.mimetype == "image/jpeg"
    assert res.headers["X-Content-Type-Options"] == "nosniff"
    assert "sandbox" in res.headers["Content-Security-Policy"]
    with Image.open(BytesIO(res.data)) as converted:
        assert converted.size == (800, 444)
    with pytest.raises(ApiError, match="位图"):
        jpeg(b"this is not a bitmap")


def test_expired_thumbnail_returns_404_instead_of_dereferencing_none(svc, monkeypatch):
    addr = "https://thumb.example.org/cover"
    url = svc.thumbnails.issue(addr)
    key = re.search(r"id=([0-9a-f]{44})", url).group(1)
    monkeypatch.setattr(svc.thumbnails.fetch, "read", lambda *args: b"")
    with svc.thumbnails.lock:
        expired = time.monotonic() - 1
        svc.thumbnails.items[key] = (expired, addr, None)
    with pytest.raises(ApiError) as err:
        svc.thumbnails.get(key, None)
    assert err.value.status == 404 and err.value.code == "THUMBNAIL_NOT_FOUND"


def test_same_title_workspace_isolation_range_lease_and_cleanup(client, svc, account):
    user, auth = account
    owner = f"user:{user['id']}"
    with svc.artifacts.workspace() as a, svc.artifacts.workspace() as b:
        assert a != b
        items = []
        for p, content in ((a, b"abcdefg"), (b, b"test-second")):
            file = p / "asset.mp4"
            file.write_bytes(content)
            items.append(svc.artifacts.publish(p, file, "同名下载", owner))
    first_id, first = items[0]
    second_id, second = items[1]
    assert first.file != second.file and first.filename == second.filename
    assert client.get(f"/api/files/{first_id}").status_code == 404
    response = client.get(f"/api/files/{first_id}", headers=auth | {"Range": "bytes=1-3"}, buffered=False)
    try:
        assert response.status_code == 206
        assert "filename*" in response.headers["Content-Disposition"]
        assert first.readers == 1
        first.expires = 0
        svc.artifacts.sweep()
        assert first.file.exists()
        assert response.data == b"bcd"
    finally:
        response.close()
    assert first.readers == 0
    svc.artifacts.sweep()
    assert not first.file.exists()
    assert (res := client.get(f"/api/files/{second_id}", headers=auth)).data == b"test-second"
    res.close()
    workspace: Path
    with pytest.raises(RuntimeError), svc.artifacts.workspace() as workspace:
        (workspace / "asset.part").write_bytes(b"partial")
        raise RuntimeError("fixture failure")
    assert not workspace.exists()


def test_cache_limit_rejects_new_file_and_cleans_workspace(settings):
    artifacts = Artifacts(replace(settings, max_media_cache_bytes=5))
    with artifacts.workspace() as kept:
        file = kept / "asset.mp4"
        file.write_bytes(b"test")
        key, _ = artifacts.publish(kept, file, "one", "owner")
    with pytest.raises(ApiError) as err, artifacts.workspace() as rejected:
        file = rejected / "asset.mp4"
        file.write_bytes(b"14")
        artifacts.publish(rejected, file, "two", "owner")
    assert (err.value.status, err.value.code) == (507, "TEMP_CACHE_FULL")
    assert not rejected.exists()
    assert set(artifacts.items) == {key}
    assert kept.exists()


def test_cancellation_reaps_media_child_and_temp_files(svc):
    with svc.artifacts.workspace() as workspace:
        ready = workspace / "ready"
        deadline = time.monotonic() + 10

        class Context:
            def check(self):
                if ready.is_file():
                    raise ApiError(409, "JOB_CANCELLED", "测试取消")
                if time.monotonic() >= deadline:
                    raise AssertionError("fixture process did not start")

            def sleep(self, seconds):
                time.sleep(seconds)
                self.check()

        command = (
            "import os, time; from pathlib import Path; p = Path('pid.tmp'); "
            "p.write_text(str(os.getpid())); p.replace('ready'); time.sleep(60)"
        )
        with pytest.raises(ApiError, match="测试取消"):
            run([sys.executable, "-c", command], Context(), workspace, svc.artifacts, data=b"fixture")
        assert not psutil.pid_exists(int(ready.read_text()))
        assert not list(workspace.glob(".process-*"))
    assert not workspace.exists()


def test_guest_media_remains_in_same_browser_after_cookie_login(app, client, svc, monkeypatch):
    monkeypatch.setattr(svc.media, "parse", lambda *args: {"title": "guest fixture"})
    created = client.post("/api/parse", json={
        "url": "https://www.youtube.com/watch?v=fixture", "background": True,
    })
    assert created.status_code == 202
    job = "/api/jobs/" + created.json["data"]["job_id"]
    guest = client.get_cookie("vid_guest", path="/api")
    with svc.artifacts.workspace() as workspace:
        file = workspace / "asset.mp4"
        file.write_bytes(b"guest content")
        file_id, _ = svc.artifacts.publish(workspace, file, "fixture", "guest:" + guest.value)
    download = "/api/files/" + file_id
    assert app.test_client().get(job).status_code == 404
    login = client.post("/api/auth/register", json={
        "email": "browser@example.test", "password": "Login fixture password", "session_mode": "cookie",
    })
    assert login.status_code == 200
    assert client.get(job).status_code == 200
    with client.get(download) as res:
        assert res.data == b"guest content"
    bearer = client.post("/api/auth/login", json={
        "email": "browser@example.test", "password": "Login fixture password",
    }).json["data"]["token"]
    assert client.get(job, headers={"Authorization": "Bearer " + bearer}).status_code == 404


def test_asr_slices_audio_and_keeps_absolute_timestamps(svc, monkeypatch):
    files, starts, seconds = [], [], []
    settings = replace(svc.settings, openai_key="fixture", ffmpeg="ffmpeg", ffprobe="ffprobe")

    def audio(url, ctx, workspace):
        source = workspace / "source.m4a"
        source.write_bytes(b"audio fixture")
        files.append(source)
        return source

    def media_tool(args, *_args, **_kwargs):
        assert args[args.index("-protocol_whitelist") + 1] == "file,pipe"
        if args[0] == "ffprobe":
            return b'{"format": {"duration": "605.5"}}'
        starts.append(int(args[args.index("-ss") + 1]))
        args[-1].write_bytes(b"chunk fixture")
        files.append(args[-1])

    def fake_upload(chunk, ctx, duration):
        assert chunk.read_bytes() == b"chunk fixture"
        seconds.append(duration)
        return SimpleNamespace(language="zh", segments=[SimpleNamespace(start=1.0, end=10.0, text="转写片段")])

    media = SimpleNamespace(provider=lambda url: SimpleNamespace(audio=audio))
    asr = ASR(settings, media, svc.artifacts, svc.quota, proxy=None)
    monkeypatch.setattr("asr.run", media_tool)
    monkeypatch.setattr(asr, "_upload", fake_upload)
    transcript = asr.transcribe("fixture", SimpleNamespace(progress=lambda *args, **kwargs: None))
    assert starts == [0, 600]
    assert seconds == [600, 6]
    assert [(x.start, x.end) for x in transcript.segments] == [(1.0, 10.0), (601.0, 605.5)]
    assert all(not file.exists() for file in files)


@pytest.mark.parametrize(("variant", "body"), [
    ("json3", b'{"events":[{"tStartMs":1250,"dDurationMs":750,"segs":[{"utf8":"test"}]}]}'),
    ("json", b'{"body":[{"from":1.25,"to":2,"content":"test"}]}'),
    ("vtt", b"WEBVTT\r\n\r\n00:01.250 --> 00:02.000 align:middle\r\ntest\r\n"),
    ("srt", b"1\n00:00:01,250 --> 00:00:02,000\ntest\n"),
])
def test_supported_caption_formats_keep_seconds(variant, body):
    item, = parse_track(body, variant)
    assert (item.start, item.end, item.text) == (1.25, 2.0, "test")


def test_duration_string_formats_common_and_unknown():
    assert duration_string(0) == "0:00"
    assert duration_string(59) == "0:59"
    assert duration_string(60) == "1:00"
    assert duration_string(3661) == "1:01:01"
    assert duration_string("未提供") == "未知"


def test_choose_format_rejects_reserved_words_and_invalid_ids():
    assert choose_format("") == DEFAULT_FORMAT
    assert choose_format(DEFAULT_FORMAT) == DEFAULT_FORMAT
    assert choose_format("fixture720") == "fixture720"
    for reserved in ("best", "worst", "bestaudio", "bestvideo", "all", "audio", "video"):
        with pytest.raises(ApiError) as exc:
            choose_format(reserved)
        assert exc.value.code == "INVALID_FORMAT"
    for invalid in ("bad format", "a" * 81):
        with pytest.raises(ApiError) as exc:
            choose_format(invalid)
        assert exc.value.code == "INVALID_FORMAT"


def test_display_filename_sanitizes_reserved_names_and_illegal_chars():
    assert display_filename("  ", ".mp4") == "video.mp4"
    assert display_filename("a/b\\c*d?e", ".mp4") == "a_b_c_d_e.mp4"
    assert display_filename("CON", ".mp4") == "_CON.mp4"
    assert display_filename("nul", ".mp3") == "_nul.mp3"
    # 标题已带相同后缀时，不应保留后缀再追加一份，也不应把后缀误判为保留名。
    assert display_filename("CON.mp4", ".mp4") == "_CON.mp4"
    assert display_filename("com1.mp4", ".mp4") == "_com1.mp4"
    assert display_filename("nul.mp3", ".mp4") == "_nul.mp3.mp4"


def test_normalize_sorts_segments_and_drops_close_duplicates():
    ordered = [Segment(5.0, 6.0, "靠后"), Segment(1.0, 2.0, "同"),
               Segment(1.2, 2.0, "同"), Segment(3.0, 4.0, "中间")]
    out = normalize(ordered)
    assert [(round(x.start, 2), x.text) for x in out] == [(1.0, "同"), (3.0, "中间"), (5.0, "靠后")]


def test_normalize_rejects_one_segment_over_the_total_limit():
    segs = [Segment(float(i), float(i + 1), "x") for i in range(MAX_SEGMENTS + 1)]
    with pytest.raises(ApiError) as err:
        normalize(segs)
    assert err.value.code == "TRANSCRIPT_TOO_LARGE"
    assert len(normalize(segs[:MAX_SEGMENTS])) == MAX_SEGMENTS


def test_normalize_allows_close_duplicate_at_segment_limit():
    segs = [Segment(float(i), float(i + 1), "x") for i in range(MAX_SEGMENTS)]
    # 第 MAX_SEGMENTS+1 条与末条为相邻重复（时间差 < 0.35s），去重后不超限
    dup = Segment(segs[-1].start + 0.1, segs[-1].end + 0.1, "x")
    assert len(normalize(segs + [dup])) == MAX_SEGMENTS
    # 去重后若再接一条新段，仍须返回 413
    extra = Segment(segs[-1].start + 1.0, segs[-1].end + 1.0, "x")
    with pytest.raises(ApiError) as err:
        normalize(segs + [dup, extra])
    assert err.value.code == "TRANSCRIPT_TOO_LARGE"


def test_normalize_ignores_close_duplicate_for_byte_limit():
    # 单段上限 MAX_SEGMENT_CHARS=1600 字节，凑足恰好 MAX_TEXT_BYTES 字节
    chunk = "a" * 1000
    count = MAX_TEXT_BYTES // len(chunk)
    assert count * len(chunk) == MAX_TEXT_BYTES
    segs = [Segment(float(i), float(i + 1), chunk) for i in range(count)]
    dup = Segment(segs[-1].start + 0.1, segs[-1].end + 0.1, chunk)
    # 相邻重复段在累加字节数前被丢弃，不应误触发 413
    assert len(normalize(segs + [dup])) == count
    # 真正的非重复段超过 MAX_TEXT_BYTES 时仍须返回 413
    with pytest.raises(ApiError) as err:
        normalize(segs + [Segment(segs[-1].start + 1.0, segs[-1].end + 1.0, "z")])
    assert err.value.code == "TRANSCRIPT_TOO_LARGE"


def test_douyin_video_id_extracted_from_path_or_query():
    assert _parse_video_id("https://www.douyin.com/video/7456123456789012345") == "7456123456789012345"
    assert _parse_video_id("https://www.iesdouyin.com/share/video/7456123456789012345/") == "7456123456789012345"
    assert _parse_video_id("https://www.douyin.com/?modal_id=7456123456789012345") == "7456123456789012345"
    # 路径中的编号优先于查询参数
    assert _parse_video_id("https://www.iesdouyin.com/share/video/7456111111111111111/?modal_id=7456222222222222222") == "7456111111111111111"
    assert _parse_video_id("https://www.douyin.com/video/123") is None
    assert _parse_video_id("https://www.douyin.com/?aweme_id=not-a-number") is None


def test_douyin_url_matches_only_boundary_hosts():
    assert is_douyin_url("https://www.douyin.com/video/1")
    assert is_douyin_url("https://iesdouyin.com/")
    assert not is_douyin_url("https://douyin.com.evil.com/")
    assert not is_douyin_url("https://notdouyin.com/")


def test_caption_timestamp_parser_normalizes_colon_and_comma():
    assert _seconds("00:01,250") == pytest.approx(1.25)
    assert _seconds("01:02:03.500") == pytest.approx(3723.5)
    assert _seconds("1:02") == pytest.approx(62.0)
