"""HTTPS-only egress guard. CONNECT is pinned to checked public DNS addresses."""

import ipaddress
import os
import re
import select
import socket
import socketserver
import threading
import time
from contextlib import contextmanager
from urllib.parse import urljoin, urlsplit, urlunsplit

import httpx

from api_common import ApiError

HOST = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+")
BLOCKED_TLDS = {"localhost", "local", "internal", "lan", "home", "test", "invalid", "onion"}
V6_PUBLIC = ipaddress.ip_network("2000::/3")
V6_SPECIAL = tuple(map(ipaddress.ip_network, ["2001::/23", "2001:db8::/32", "2002::/16", "3fff::/20"]))
REDIRECT = {301, 302, 303, 307, 308}


def host_name(host) -> str:
    try:
        name = (host or "").rstrip(".").encode("idna").decode().lower()
    except (ValueError, UnicodeError):
        name = ""
    if (len(name) > 253 or not HOST.fullmatch(name) or not name.rsplit(".", 1)[-1][0].isalpha()
            or name.rsplit(".", 1)[-1] in BLOCKED_TLDS):
        raise ApiError(400, "UNSAFE_MEDIA_URL", "只允许有效的公开 HTTPS 媒体地址")
    return name


def safe_https(value: str, hosts=None, *, limit=4096):
    try:
        if not isinstance(value, str) or not value or len(value) > limit or any(
            ord(c) <= 32 or ord(c) == 127 or c == "\\" for c in value
        ):
            raise ValueError("invalid address")
        loc = urlsplit(value)
        if loc.scheme != "https" or loc.username is not None or loc.password is not None or loc.port not in {None, 443}:
            raise ValueError("invalid address")
        host = host_name(loc.hostname)
        if loc.netloc.endswith(":"):
            raise ValueError("invalid address")
    except (ValueError, UnicodeError):
        raise ApiError(400, "UNSAFE_MEDIA_URL", "只允许有效的公开 HTTPS 媒体地址") from None
    if hosts and not any(host == allowed or host.endswith("." + allowed) for allowed in hosts):
        raise ApiError(400, "UNSUPPORTED_PLATFORM", "该平台未开放；请使用配置中允许的平台链接")
    return urlunsplit(("https", host, loc.path or "/", loc.query, ""))


def public_addr(ip):
    ip = ipaddress.ip_address(ip)
    if ip.version == 6:
        if ip.ipv4_mapped or ip not in V6_PUBLIC or any(ip in reserved for reserved in V6_SPECIAL):
            return False
    return ip.is_global and not (ip.is_multicast or ip.is_reserved or ip.is_loopback or ip.is_link_local)


def resolve_public(host, resolver=socket.getaddrinfo):
    host = host_name(host)
    endpoints = resolver(host + ".", 443, type=socket.SOCK_STREAM, proto=socket.IPPROTO_TCP)
    if not endpoints or any(not public_addr(addr[0]) for _, _, _, _, addr in endpoints):
        raise ApiError(400, "UNSAFE_MEDIA_URL", "出站地址不属于公网")
    return [(family, addr) for family, _, _, _, addr in endpoints]


def open_pinned(host, resolve=resolve_public, socket_factory=socket.socket):
    for family, addr in dict.fromkeys(resolve(host)):
        conn = socket_factory(family, socket.SOCK_STREAM)
        try:
            conn.settimeout(4)
            conn.connect(addr)
            return conn
        except OSError:
            conn.close()
    raise OSError("public destination unavailable")


class _Tunnel(socketserver.StreamRequestHandler):
    def _send_status(self, status):
        self.wfile.write(f"HTTP/1.1 {status}\r\nConnection: close\r\n\r\n".encode("ascii"))

    def handle(self):
        self.connection.settimeout(5)
        try:
            line = self.rfile.readline(2048)
            if not line.endswith(b"\r\n"):
                return
            parts = line.decode("ascii").split()
            if (len(parts) != 3 or parts[0] != "CONNECT" or parts[2] not in {"HTTP/1.1", "HTTP/1.0"}
                    or not parts[1].endswith(":443")):
                self._send_status("403 Forbidden")
                return
            target = host_name(parts[1][:-4])
            for _ in range(32):
                header = self.rfile.readline(4096)
                if header == b"\r\n":
                    break
                if not header.endswith(b"\r\n"):
                    return
            else:
                return
            remote = open_pinned(target)
        except (ApiError, OSError, ValueError):
            try:
                self._send_status("403 Forbidden")
            except OSError:
                pass
            return
        with remote:
            try:
                self.wfile.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
                remote.settimeout(10)
                self.connection.settimeout(10)
                end = time.monotonic() + self.server.max_seconds
                pair = (self.connection, remote)
                while time.monotonic() < end:
                    ready, _, _ = select.select(pair, [], [], 30)
                    if not ready:
                        return
                    for source in ready:
                        data = source.recv(32768)
                        if not data:
                            return
                        (remote if source is self.connection else self.connection).sendall(data)
            except OSError:
                return


class EgressProxy(socketserver.ThreadingTCPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address, max_seconds=1800, concurrency=48):
        super().__init__(address, _Tunnel)
        self.max_seconds = max_seconds
        self._slots = threading.BoundedSemaphore(concurrency)

    def process_request(self, request, client_address):
        if not self._slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self._slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._slots.release()

    def handle_error(self, request, client_address):
        return  # Do not log upstream addresses or data.


class Fetch:
    """Untrusted media input never uses ambient proxy settings or upstream credentials."""

    def __init__(self, proxy):
        self.proxy = proxy

    @contextmanager
    def stream(self, url, ctx, *, hosts=None, headers=None, attempts=2):
        address = safe_https(url, hosts, limit=8192)
        timeout = min(ctx.remaining(), 9)
        with httpx.Client(
            proxy=self.proxy, trust_env=False, follow_redirects=False,
            timeout=httpx.Timeout(timeout, connect=min(timeout, 5)),
            headers={"Accept-Encoding": "identity", "User-Agent": "VidDownAI/1", **(headers or {})},
        ) as client:
            for hop in range(6):
                next_url = None
                for attempt in range(attempts):
                    ctx.check()
                    build = client.build_request("GET", address)
                    client.cookies.clear()
                    # No received cookies should be attached to a subsequent request.
                    build.headers.pop("cookie", None)
                    try:
                        resp = client.send(build, stream=True)
                    except (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError):
                        if attempt < attempts - 1:
                            ctx.sleep(0.25 * (2 ** attempt))
                            continue
                        raise ApiError(502, "UPSTREAM_UNAVAILABLE", "平台暂时不可用") from None
                    except httpx.ProxyError:
                        raise ApiError(502, "EGRESS_DENIED", "平台连接不可用或被出站策略拒绝") from None
                    with _close_response(resp):
                        if resp.status_code in REDIRECT:
                            loc = resp.headers.get("location")
                            if not loc:
                                raise ApiError(502, "INVALID_REDIRECT", "平台重定向无效")
                            next_url = safe_https(urljoin(address, loc), hosts, limit=8192)
                            break
                        if resp.status_code in {429, 502, 503, 504} and attempt < attempts - 1:
                            wait = resp.headers.get("retry-after", "")
                            delay = min(5, int(wait)) if wait.isascii() and wait.isdigit() and len(wait) <= 3 else (0.4 * 2 ** attempt)
                            resp.close()
                            ctx.sleep(delay)
                            continue
                        if resp.status_code < 200 or resp.status_code >= 300:
                            code = "PLATFORM_RESTRICTED" if resp.status_code in {401, 403, 429} else "UPSTREAM_UNAVAILABLE"
                            raise ApiError(502, code, "平台拒绝访问或资源暂不可用")
                        yield resp
                        return
                if next_url:
                    address = next_url
                else:
                    break
        raise ApiError(502, "REDIRECT_LIMIT", "平台重定向次数超出限制")

    @staticmethod
    def chunks(response, ctx, max_bytes):
        length = response.headers.get("content-length", "")
        encoding = response.headers.get("content-encoding", "identity").strip().lower()
        if encoding not in {"", "identity"}:
            raise ApiError(502, "UNSUPPORTED_ENCODING", "平台返回了不支持的内容编码")
        if length.isdigit() and (len(length) > 12 or int(length) > max_bytes):
            raise ApiError(413, "MEDIA_TOO_LARGE", "资源超出大小限制")
        size = 0
        try:
            for chunk in response.iter_raw(chunk_size=65536):
                ctx.check()
                size += len(chunk)
                if size > max_bytes:
                    raise ApiError(413, "MEDIA_TOO_LARGE", "资源超出大小限制")
                yield chunk
        except httpx.TransportError:
            raise ApiError(502, "UPSTREAM_INTERRUPTED", "平台响应已中断") from None

    def read(self, url, ctx, max_bytes, **kwargs):
        with self.stream(url, ctx, **kwargs) as resp:
            return b"".join(self.chunks(resp, ctx, max_bytes))


@contextmanager
def _close_response(resp):
    try:
        yield resp
    finally:
        resp.close()


if __name__ == "__main__":
    # Compose publishes no port for this service. Local apps bind their guard to loopback.
    with EgressProxy((os.getenv("EGRESS_BIND", "127.0.0.1"), int(os.getenv("EGRESS_PORT", "8888")))) as proxy:
        proxy.serve_forever()
