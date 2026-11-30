"""Unit tests for loopback HTTP server, Web UI, CRUD API, local timezone, and CSRF/Host guard."""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

from daozai_ippure.config import AppConfig
from daozai_ippure.monitor import IPPureMonitor
from daozai_ippure.parser import IPPureReading
from daozai_ippure.probes import ProbeOutcome
from daozai_ippure.server import IPPureHTTPServer


def _request(
    url: str,
    *,
    method: str = "GET",
    body: dict | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, str]:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req_headers = {"Content-Type": "application/json"}
    if headers:
        req_headers.update(headers)
    req = urllib.request.Request(url, data=data, headers=req_headers, method=method)
    try:
        with opener.open(req, timeout=2.0) as resp:
            return resp.status, resp.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8")


def test_http_snapshot_local_time_console_and_csrf_guard(tmp_path: Path):
    probe_calls = {"lighthouse": 0, "clash": 0, "direct": 0}
    fixed_ts = 1795921200.0
    expected_local = datetime.fromtimestamp(fixed_ts).astimezone().strftime("%H:%M")

    def make_probe(route: str, ip: str, score: int):
        def _fn() -> ProbeOutcome:
            probe_calls[route] += 1
            return ProbeOutcome(
                kind="ok",
                reading=IPPureReading(
                    ip=ip,
                    location="JP · Tokyo",
                    asn="AS2516",
                    as_org="KDDI",
                    fraud_score=score,
                    is_residential=True,
                    is_broadcast=False,
                ),
                http_status=200,
                latency_ms=25,
            )

        return _fn

    cfg = AppConfig(port=0, mask_ip=True, config_path=tmp_path / "config.json")
    mon = IPPureMonitor(
        cfg,
        probe_fns={
            "lighthouse": make_probe("lighthouse", "192.0.2.40", 8),
            "clash": make_probe("clash", "198.51.100.7", 42),
            "direct": make_probe("direct", "203.0.113.9", 0),
        },
        wall_clock=lambda: fixed_ts,
        enable_clash_watcher=False,
    )
    mon.probe_all()
    assert probe_calls == {"lighthouse": 1, "clash": 1, "direct": 1}

    srv = IPPureHTTPServer(("127.0.0.1", 0), mon)
    port = srv.server_address[1]
    base = f"http://127.0.0.1:{port}"
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        # 1. Embedded offline Web UI
        ui_status, ui_html = _request(f"{base}/")
        assert ui_status == 200
        assert "IPPure 纯净度控制台" in ui_html
        assert "cdn.jsdelivr" not in ui_html

        # 2. Cached snapshot (zero external probe calls + updated_at_local)
        status, snap_raw = _request(f"{base}/api/daozai/snapshot")
        assert status == 200
        snap = json.loads(snap_raw)
        assert probe_calls == {"lighthouse": 1, "clash": 1, "direct": 1}
        assert snap["updated_at_local"] == expected_local
        assert snap["routes"][0]["updated_at_local"] == expected_local
        assert snap["pinned"]["text"] == "8 · 42 · 0"
        assert [r["id"] for r in snap["routes"]] == ["lighthouse", "clash", "direct"]
        assert snap["routes"][0]["ip"] == "192.*.*.40"

        # 3. Health endpoint
        h_status, h_raw = _request(f"{base}/health")
        assert h_status == 200
        health = json.loads(h_raw)
        assert health["status"] == "ok"
        assert set(health["routes"].keys()) == {"lighthouse", "clash", "direct"}

        # 4. CSRF / DNS Rebinding protection on write endpoints
        s_host, b_host = _request(
            f"{base}/api/clash/cooldown/clear",
            method="POST",
            body={},
            headers={"Host": f"evil.com:{port}"},
        )
        assert s_host == 403 and "forbidden_host" in b_host

        s_orig, b_orig = _request(
            f"{base}/api/clash/cooldown/clear",
            method="POST",
            body={},
            headers={"Origin": "https://evil.com"},
        )
        assert s_orig == 403 and "forbidden_origin" in b_orig

        s_ref, b_ref = _request(
            f"{base}/api/clash/cooldown/clear",
            method="POST",
            body={},
            headers={"Referer": "https://evil.com/attack"},
        )
        assert s_ref == 403 and "forbidden_referer" in b_ref

        # 5. Valid loopback Origin succeeds: add, update, reorder, delete target
        s_add, add_raw = _request(
            f"{base}/api/targets",
            method="POST",
            body={
                "id": "hk-s5",
                "name": "香港S5",
                "type": "proxy",
                "proxy_url": "socks5h://127.0.0.1:1080",
            },
            headers={"Origin": base},
        )
        assert s_add == 201
        assert json.loads(add_raw)["target"]["id"] == "hk-s5"

        s_re, re_raw = _request(
            f"{base}/api/targets/reorder",
            method="POST",
            body={"ids": ["hk-s5", "lighthouse", "clash", "direct"]},
            headers={"Origin": base},
        )
        assert s_re == 200
        assert [x["id"] for x in json.loads(re_raw)["targets"]] == [
            "hk-s5",
            "lighthouse",
            "clash",
            "direct",
        ]

        s_del, _ = _request(f"{base}/api/targets/hk-s5", method="DELETE", headers={"Origin": base})
        assert s_del == 200

        nf_status, nf_raw = _request(f"{base}/unknown")
        assert nf_status == 404
        assert json.loads(nf_raw)["error"] == "not_found"
    finally:
        srv.shutdown()
        srv.server_close()
        mon.stop()
