"""Zero-dependency HTTP/HTTPS + SOCKS5/SOCKS5H client built on Python stdlib."""

from __future__ import annotations

import http.client
import ipaddress
import socket
import ssl
import struct
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Callable

USER_AGENT = "daozai-ippure/2.0"
MAX_BODY_BYTES = 256 * 1024


def _recv_exact(sock: socket.socket, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise ConnectionError("socks5_eof")
        buf.extend(chunk)
    return bytes(buf)


def socks5_connect(
    proxy_host: str,
    proxy_port: int,
    dest_host: str,
    dest_port: int,
    *,
    timeout_sec: float = 8.0,
    remote_dns: bool = True,
    username: str | None = None,
    password: str | None = None,
) -> socket.socket:
    """Establish a TCP tunnel through a SOCKS5/SOCKS5H proxy (RFC 1928)."""
    sock = socket.create_connection((proxy_host, proxy_port), timeout=timeout_sec)
    try:
        sock.settimeout(timeout_sec)
        methods = [0x00]
        if username is not None:
            methods.append(0x02)
        sock.sendall(bytes([0x05, len(methods), *methods]))
        ver, chosen = _recv_exact(sock, 2)
        if ver != 0x05:
            raise ConnectionError(f"socks5_invalid_version:{ver}")
        if chosen == 0xFF:
            raise ConnectionError("socks5_no_acceptable_auth")
        if chosen == 0x02:
            u_bytes = (username or "").encode("utf-8")
            p_bytes = (password or "").encode("utf-8")
            if len(u_bytes) > 255 or len(p_bytes) > 255:
                raise ValueError("socks5_credentials_too_long")
            sock.sendall(bytes([0x01, len(u_bytes)]) + u_bytes + bytes([len(p_bytes)]) + p_bytes)
            auth_ver, auth_status = _recv_exact(sock, 2)
            if auth_ver != 0x01 or auth_status != 0x00:
                raise ConnectionError("socks5_auth_failed")
        elif chosen != 0x00:
            raise ConnectionError(f"socks5_unsupported_auth:{chosen}")

        # Build CONNECT request
        addr_part = _encode_socks5_address(dest_host, remote_dns=remote_dns)
        req = b"\x05\x01\x00" + addr_part + struct.pack("!H", dest_port)
        sock.sendall(req)

        head = _recv_exact(sock, 4)
        if head[0] != 0x05:
            raise ConnectionError(f"socks5_bad_reply_version:{head[0]}")
        if head[1] != 0x00:
            raise ConnectionError(f"socks5_connect_failed:0x{head[1]:02x}")

        atyp = head[3]
        if atyp == 0x01:
            _recv_exact(sock, 4 + 2)
        elif atyp == 0x03:
            alen = _recv_exact(sock, 1)[0]
            _recv_exact(sock, alen + 2)
        elif atyp == 0x04:
            _recv_exact(sock, 16 + 2)
        else:
            raise ConnectionError(f"socks5_unknown_atyp:{atyp}")

        return sock
    except Exception:
        sock.close()
        raise


def _encode_socks5_address(host: str, *, remote_dns: bool) -> bytes:
    try:
        ip = ipaddress.ip_address(host)
        if isinstance(ip, ipaddress.IPv4Address):
            return b"\x01" + ip.packed
        return b"\x04" + ip.packed
    except ValueError:
        pass

    if not remote_dns:
        resolved = socket.gethostbyname(host)
        return b"\x01" + ipaddress.IPv4Address(resolved).packed

    host_bytes = host.encode("idna")
    if len(host_bytes) > 255:
        raise ValueError("socks5_hostname_too_long")
    return bytes([0x03, len(host_bytes)]) + host_bytes


class _Socks5HTTPConnection(http.client.HTTPConnection):
    def __init__(
        self,
        dest_host: str,
        dest_port: int,
        proxy_url: str,
        timeout: float,
        use_tls: bool,
    ) -> None:
        super().__init__(dest_host, dest_port, timeout=timeout)
        self._proxy_url = proxy_url
        self._use_tls = use_tls

    def connect(self) -> None:
        parsed = urllib.parse.urlparse(self._proxy_url)
        proxy_host = parsed.hostname or "127.0.0.1"
        proxy_port = parsed.port or 1080
        remote_dns = parsed.scheme.lower() == "socks5h"
        username = urllib.parse.unquote(parsed.username) if parsed.username is not None else None
        password = urllib.parse.unquote(parsed.password) if parsed.password is not None else None

        raw_sock = socks5_connect(
            proxy_host,
            proxy_port,
            self.host,
            self.port,
            timeout_sec=float(self.timeout or 8.0),
            remote_dns=remote_dns,
            username=username,
            password=password,
        )
        if self._use_tls:
            ctx = ssl.create_default_context()
            try:
                self.sock = ctx.wrap_socket(raw_sock, server_hostname=self.host)
            except Exception:
                raw_sock.close()
                raise
        else:
            self.sock = raw_sock


def http_get_via_socks5(
    url: str,
    proxy_url: str,
    timeout_sec: float = 8.0,
) -> tuple[int | None, str | None, str | None, int]:
    """Perform an HTTP/HTTPS GET request through a SOCKS5/SOCKS5H proxy."""
    parsed = urllib.parse.urlparse(url)
    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https"):
        return None, None, f"unsupported_scheme:{scheme}", 0
    dest_host = parsed.hostname
    if not dest_host:
        return None, None, "missing_target_host", 0
    dest_port = parsed.port or (443 if scheme == "https" else 80)
    path = parsed.path or "/"
    if parsed.query:
        path = f"{path}?{parsed.query}"

    start = time.monotonic()
    conn = _Socks5HTTPConnection(
        dest_host,
        dest_port,
        proxy_url=proxy_url,
        timeout=timeout_sec,
        use_tls=(scheme == "https"),
    )
    try:
        conn.request(
            "GET",
            path,
            headers={
                "Host": parsed.netloc,
                "Accept": "application/json",
                "User-Agent": USER_AGENT,
                "Connection": "close",
            },
        )
        resp = conn.getresponse()
        body = resp.read(MAX_BODY_BYTES).decode("utf-8", errors="replace")
        latency_ms = int((time.monotonic() - start) * 1000)
        return resp.status, body, None, latency_ms
    except Exception as exc:
        latency_ms = int((time.monotonic() - start) * 1000)
        return None, None, str(exc), latency_ms
    finally:
        conn.close()


def http_get_via_opener(
    url: str,
    handler: urllib.request.ProxyHandler,
    timeout_sec: float = 8.0,
    opener_factory: Callable[[urllib.request.ProxyHandler], urllib.request.OpenerDirector]
    | None = None,
) -> tuple[int | None, str | None, str | None, int]:
    """Perform an HTTP/HTTPS GET using an explicit ProxyHandler."""
    opener = opener_factory(handler) if opener_factory else urllib.request.build_opener(handler)
    req = urllib.request.Request(
        url,
        headers={"Accept": "application/json", "User-Agent": USER_AGENT},
        method="GET",
    )
    start = time.monotonic()
    try:
        with opener.open(req, timeout=timeout_sec) as resp:
            status = getattr(resp, "status", None) or resp.getcode()
            body = resp.read(MAX_BODY_BYTES).decode("utf-8", errors="replace")
            latency_ms = int((time.monotonic() - start) * 1000)
            return status, body, None, latency_ms
    except urllib.error.HTTPError as exc:
        latency_ms = int((time.monotonic() - start) * 1000)
        try:
            body = exc.read(MAX_BODY_BYTES).decode("utf-8", errors="replace")
        except Exception:
            body = None
        return exc.code, body, f"http_{exc.code}", latency_ms
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        latency_ms = int((time.monotonic() - start) * 1000)
        return None, None, str(exc), latency_ms
