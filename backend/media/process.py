"""Run trusted media tools with deadlines and without application secrets."""

import os
import signal
import subprocess
import sys
from pathlib import Path

import psutil

from api_common import ApiError


def child_env(workspace, proxy=None):
    inherited = {k: v for k, v in os.environ.items() if k.upper() in {
        "PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "LANG", "LC_ALL",
    }}
    inherited.update({
        "PYTHONUTF8": "1", "PYTHONDONTWRITEBYTECODE": "1", "PYTHONNOUSERSITE": "1",
        "HOME": str(workspace), "USERPROFILE": str(workspace),
        "APPDATA": str(workspace), "LOCALAPPDATA": str(workspace),
        "TMP": str(workspace), "TEMP": str(workspace), "TMPDIR": str(workspace),
        "XDG_CONFIG_HOME": str(workspace), "XDG_CACHE_HOME": str(workspace),
    })
    if proxy:
        inherited.update({"HTTPS_PROXY": proxy, "HTTP_PROXY": proxy, "NO_PROXY": ""})
    return inherited


def stop_tree(proc):
    if sys.platform == "win32":
        try:
            head = psutil.Process(proc.pid)
            children = head.children(recursive=True)
            for child in [head, *reversed(children)]:
                try:
                    child.kill()
                except psutil.NoSuchProcess:
                    pass
            psutil.wait_procs(children, timeout=2)
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            if proc.poll() is None:
                proc.kill()
    else:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    proc.wait(timeout=3)


def run(args, ctx, workspace, artifacts, *, data=None, output=None, proxy=None, stdout_limit=4_000_000):
    ctx.check()
    workspace = Path(workspace)
    stdin_path = workspace / ".process-input"
    stdout_path = workspace / ".process-output"
    if data is not None:
        stdin_path.write_bytes(data)
    try:
        with (stdin_path if data is not None else Path(os.devnull)).open("rb") as stream_in, stdout_path.open("wb") as stream_out:
            try:
                proc = subprocess.Popen(
                    list(map(str, args)), stdin=stream_in, stdout=stream_out, stderr=subprocess.DEVNULL,
                    cwd=workspace, env=child_env(workspace, proxy),
                    start_new_session=sys.platform != "win32",
                    creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
                )
            except OSError:
                raise ApiError(503, "MEDIA_TOOL_UNAVAILABLE", "服务器媒体工具不可用") from None
            try:
                while proc.poll() is None:
                    ctx.sleep(0.15)
                    artifacts.check_disk(workspace)
                    if stdout_path.stat().st_size > stdout_limit:
                        raise ApiError(502, "METADATA_TOO_LARGE", "媒体工具返回了过多元数据")
                ctx.check()
                artifacts.check_disk(workspace)
                if stdout_path.stat().st_size > stdout_limit:
                    raise ApiError(502, "METADATA_TOO_LARGE", "媒体工具返回了过多元数据")
                if proc.returncode != 0:
                    raise ApiError(502, "MEDIA_TOOL_FAILED", "媒体处理失败或平台拒绝了请求")
            finally:
                if proc.poll() is None:
                    stop_tree(proc)
        return stdout_path.read_bytes() if output is None else output
    finally:
        stdin_path.unlink(missing_ok=True)
        stdout_path.unlink(missing_ok=True)
