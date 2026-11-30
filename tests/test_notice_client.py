"""Unit tests for DaozaiNoticeClient over real local loopback TCP mock server."""

from __future__ import annotations

import json
import socket
import threading
from pathlib import Path

from daozai_ippure.notice_client import DaozaiNoticeClient


def _start_tcp_mock(reply: dict[str, object]):
    received: list[dict[str, object]] = []
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", 0))
    srv.listen(5)
    port = srv.getsockname()[1]

    def _serve():
        try:
            conn, _ = srv.accept()
            with conn:
                buf = b""
                while not buf.endswith(b"\n"):
                    chunk = conn.recv(4096)
                    if not chunk:
                        break
                    buf += chunk
                if buf:
                    received.append(json.loads(buf.decode("utf-8").splitlines()[0]))
                conn.sendall((json.dumps(reply) + "\n").encode("utf-8"))
        finally:
            srv.close()

    t = threading.Thread(target=_serve, daemon=True)
    t.start()
    return port, received, t


def test_notice_client_missing_credentials(tmp_path: Path):
    client = DaozaiNoticeClient(
        source_id="riela.ippure",
        cred_path=tmp_path / "missing.json",
    )
    assert client.is_authorized() is False
    res = client.notify("id-1", "title", "body")
    assert res["ok"] is False
    assert res["authorized"] is False
    assert res["error"] == "not_authorized"


def test_notice_client_tcp_notify_and_reread(tmp_path: Path):
    cred_file = tmp_path / "riela.ippure.json"
    port, received, thread = _start_tcp_mock({"ok": True, "delivered": True})

    cred_file.write_text(
        json.dumps(
            {
                "version": 1,
                "host": "127.0.0.1",
                "port": port,
                "source": "riela.ippure",
                "token": "tok-abc-123",
            }
        ),
        encoding="utf-8",
    )

    client = DaozaiNoticeClient(source_id="riela.ippure", cred_path=cred_file)
    assert client.is_authorized() is True
    resp = client.notify(
        notice_id="ippure-1",
        title="IPPure 异常汇总",
        markdown="- 灯塔 风险档位变更",
    )
    thread.join(timeout=2.0)

    assert resp["ok"] is True
    assert resp["authorized"] is True
    assert len(received) == 1
    msg = received[0]
    assert msg["version"] == 1
    assert msg["source"] == "riela.ippure"
    assert msg["token"] == "tok-abc-123"
    assert msg["method"] == "notify"
    assert msg["id"] == "ippure-1"
    assert msg["title"] == "IPPure 异常汇总"
