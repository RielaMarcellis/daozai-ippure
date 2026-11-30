"""Unit tests for pure-stdlib SOCKS5/SOCKS5H proxy client and multi-target probing."""

from __future__ import annotations

import json
import secrets
import socket
import struct
import threading

from daozai_ippure.config_migration import TargetConfig
from daozai_ippure.probes import probe_proxy, probe_target


def _start_mock_socks5_server(
    http_body: str,
    *,
    require_user: str | None = None,
    require_pass: str | None = None,
):
    """Minimal RFC 1928 SOCKS5 server that serves a fixed HTTP/1.1 response over the tunnel."""
    recorded: dict[str, object] = {}
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", 0))
    srv.listen(5)
    port = srv.getsockname()[1]

    def _recv_exact(conn: socket.socket, n: int) -> bytes:
        buf = bytearray()
        while len(buf) < n:
            chunk = conn.recv(n - len(buf))
            if not chunk:
                raise EOFError
            buf.extend(chunk)
        return bytes(buf)

    def _serve():
        try:
            conn, _ = srv.accept()
            with conn:
                ver, nmethods = _recv_exact(conn, 2)
                methods = _recv_exact(conn, nmethods)
                recorded["ver"] = ver
                recorded["methods"] = list(methods)
                if require_user is not None:
                    conn.sendall(b"\x05\x02")
                    aver, ulen = _recv_exact(conn, 2)
                    user = _recv_exact(conn, ulen).decode("utf-8")
                    plen = _recv_exact(conn, 1)[0]
                    pwd = _recv_exact(conn, plen).decode("utf-8")
                    recorded["auth"] = (aver, user, pwd)
                    ok = user == require_user and pwd == (require_pass or "")
                    conn.sendall(b"\x01" + (b"\x00" if ok else b"\x01"))
                    if not ok:
                        return
                else:
                    conn.sendall(b"\x05\x00")

                head = _recv_exact(conn, 4)
                atyp = head[3]
                recorded["atyp"] = atyp
                if atyp == 0x01:
                    addr = socket.inet_ntoa(_recv_exact(conn, 4))
                elif atyp == 0x03:
                    alen = _recv_exact(conn, 1)[0]
                    addr = _recv_exact(conn, alen).decode("utf-8")
                else:
                    addr = ""
                dest_port = struct.unpack("!H", _recv_exact(conn, 2))[0]
                recorded["dest"] = (addr, dest_port)

                # Reply success (BND.ADDR 127.0.0.1:0)
                conn.sendall(b"\x05\x00\x00\x01\x7f\x00\x00\x01\x00\x00")

                # Read HTTP GET request and send HTTP/1.1 200 JSON response
                req = conn.recv(4096)
                recorded["http_req"] = req.decode("utf-8", errors="replace")
                body_bytes = http_body.encode("utf-8")
                resp = (
                    f"HTTP/1.1 200 OK\r\n"
                    f"Content-Type: application/json\r\n"
                    f"Content-Length: {len(body_bytes)}\r\n"
                    f"Connection: close\r\n\r\n"
                ).encode("utf-8") + body_bytes
                conn.sendall(resp)
        finally:
            srv.close()

    t = threading.Thread(target=_serve, daemon=True)
    t.start()
    return port, recorded, t


def test_socks5h_remote_dns_and_json_parse():
    payload = json.dumps(
        {
            "ip": "203.0.113.88",
            "countryCode": "SG",
            "city": "Singapore",
            "asn": 13335,
            "asOrganization": "Cloudflare",
            "fraudScore": 15,
            "isResidential": False,
            "isBroadcast": False,
        }
    )
    port, recorded, t = _start_mock_socks5_server(payload)
    outcome = probe_proxy(
        "http://my.ippure.example/v1/info",
        f"socks5h://127.0.0.1:{port}",
        timeout_sec=3.0,
    )
    t.join(timeout=2.0)

    assert outcome.kind == "ok"
    assert outcome.reading is not None
    assert outcome.reading.ip == "203.0.113.88"
    assert outcome.reading.fraud_score == 15
    assert recorded["atyp"] == 0x03  # remote DNS domain
    assert recorded["dest"] == ("my.ippure.example", 80)


def test_socks5_with_auth_via_probe_target():
    payload = json.dumps(
        {
            "ip": "198.51.100.9",
            "countryCode": "JP",
            "city": "Tokyo",
            "asn": 2516,
            "asOrganization": "KDDI",
            "fraudScore": 5,
            "isResidential": True,
            "isBroadcast": False,
        }
    )
    user, password = "fixture", secrets.token_hex(8)
    port, recorded, t = _start_mock_socks5_server(
        payload, require_user=user, require_pass=password
    )
    target = TargetConfig(
        id="hk-socks",
        name="香港S5",
        type="proxy",
        proxy_url=f"socks5://{user}:{password}@127.0.0.1:{port}",
    )
    outcome = probe_target(target, "http://127.0.0.1/v1/info", timeout_sec=3.0)
    t.join(timeout=2.0)

    assert outcome.kind == "ok"
    assert outcome.reading is not None
    assert outcome.reading.fraud_score == 5
    assert recorded["auth"] == (1, user, password)
