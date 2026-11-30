"""Unit tests for 3-route probes and 429/non-JSON exponential backoff preserving old readings."""

from __future__ import annotations

import io
import json
import subprocess
import urllib.error
import urllib.request
from pathlib import Path

from daozai_ippure.config import AppConfig
from daozai_ippure.monitor import BACKOFF_SCHEDULE_SEC, IPPureMonitor
from daozai_ippure.parser import IPPureReading
from daozai_ippure.probes import ProbeOutcome, probe_clash, probe_direct, probe_lighthouse


class _FakeResponse:
    def __init__(self, status: int, body: str) -> None:
        self.status = status
        self._body = body.encode("utf-8")

    def read(self, _n: int = -1) -> bytes:
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class _FakeOpener:
    def __init__(self, result: _FakeResponse | Exception) -> None:
        self._result = result

    def open(self, req, timeout=None):
        if isinstance(self._result, Exception):
            raise self._result
        return self._result


SAMPLE_JSON = json.dumps(
    {
        "ip": "198.51.100.22",
        "countryCode": "JP",
        "city": "Osaka",
        "asn": 2516,
        "asOrganization": "KDDI",
        "fraudScore": 12,
        "isResidential": True,
        "isBroadcast": False,
    }
)


def test_probe_lighthouse_mock_subprocess(tmp_path: Path):
    fake_exe = tmp_path / "ippure-lighthouse-probe.exe"
    fake_exe.write_bytes(b"MZ")
    captured_cmd: list[str] = []

    def fake_runner(cmd, **kwargs):
        captured_cmd.extend(cmd)
        payload = {
            "ok": True,
            "http_status": 200,
            "body": SAMPLE_JSON,
            "error": None,
            "latency_ms": 55,
        }
        return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(payload) + "\n", stderr="")

    outcome = probe_lighthouse(
        "https://my.ippure.com/v1/info",
        fake_exe,
        timeout_sec=6.0,
        runner=fake_runner,
    )
    assert outcome.kind == "ok"
    assert outcome.reading is not None
    assert outcome.reading.fraud_score == 12
    assert outcome.latency_ms == 55
    assert "--timeout-ms" in captured_cmd
    assert "6000" in captured_cmd


def test_probe_lighthouse_429_and_html(tmp_path: Path):
    fake_exe = tmp_path / "ippure-lighthouse-probe.exe"
    fake_exe.write_bytes(b"MZ")

    def runner_429(cmd, **kwargs):
        payload = {"ok": False, "http_status": 429, "body": "Too Many", "error": "http_status_429", "latency_ms": 30}
        return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(payload), stderr="")

    out_429 = probe_lighthouse("https://my.ippure.com/v1/info", fake_exe, runner=runner_429)
    assert out_429.kind == "rate_limited"
    assert out_429.http_status == 429

    def runner_html(cmd, **kwargs):
        payload = {"ok": True, "http_status": 200, "body": "<html>Cloudflare</html>", "error": None, "latency_ms": 40}
        return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(payload), stderr="")

    out_html = probe_lighthouse("https://my.ippure.com/v1/info", fake_exe, runner=runner_html)
    assert out_html.kind == "rate_limited"


def test_probe_clash_uses_configured_proxy():
    seen_proxies: dict[str, str] = {}

    def factory(handler: urllib.request.ProxyHandler):
        seen_proxies.update(handler.proxies)
        return _FakeOpener(_FakeResponse(200, SAMPLE_JSON))

    outcome = probe_clash(
        "https://my.ippure.com/v1/info",
        "http://127.0.0.1:7897",
        opener_factory=factory,
    )
    assert outcome.kind == "ok"
    assert seen_proxies == {
        "http": "http://127.0.0.1:7897",
        "https": "http://127.0.0.1:7897",
    }


def test_probe_direct_disables_all_proxies():
    seen_proxies: dict[str, str] = {"placeholder": "x"}

    def factory(handler: urllib.request.ProxyHandler):
        seen_proxies.clear()
        seen_proxies.update(handler.proxies)
        return _FakeOpener(_FakeResponse(200, SAMPLE_JSON))

    outcome = probe_direct("https://my.ippure.com/v1/info", opener_factory=factory)
    assert outcome.kind == "ok"
    assert seen_proxies == {}


def test_probe_http_429_and_html_challenge():
    err_429 = urllib.error.HTTPError(
        "https://my.ippure.com/v1/info", 429, "Too Many", {}, io.BytesIO(b"rate limit")
    )
    out_429 = probe_direct(
        "https://my.ippure.com/v1/info",
        opener_factory=lambda _h: _FakeOpener(err_429),
    )
    assert out_429.kind == "rate_limited"

    out_html = probe_direct(
        "https://my.ippure.com/v1/info",
        opener_factory=lambda _h: _FakeOpener(_FakeResponse(200, "<!DOCTYPE html><html>blocked</html>")),
    )
    assert out_html.kind == "rate_limited"


def test_monitor_backoff_preserves_last_valid_reading():
    now = [1000.0]
    reading = IPPureReading(
        ip="192.0.2.4",
        location="JP · Tokyo",
        asn="AS2516",
        as_org="KDDI",
        fraud_score=8,
        is_residential=True,
        is_broadcast=False,
    )
    responses = [
        ProbeOutcome(kind="ok", reading=reading, http_status=200, latency_ms=20),
        ProbeOutcome(kind="rate_limited", http_status=429, error="http_429", latency_ms=15),
        ProbeOutcome(kind="rate_limited", http_status=200, error="non_json_response", latency_ms=15),
    ]
    calls = [0]

    def fake_probe() -> ProbeOutcome:
        idx = min(calls[0], len(responses) - 1)
        calls[0] += 1
        return responses[idx]

    cfg = AppConfig(mask_ip=True)
    mon = IPPureMonitor(
        cfg,
        probe_fns={"lighthouse": fake_probe, "clash": fake_probe, "direct": fake_probe},
        clock=lambda: now[0],
        wall_clock=lambda: now[0],
        enable_clash_watcher=False,
    )

    # 1. Valid reading
    mon.probe_route("lighthouse")
    snap1 = mon.get_snapshot()
    lh1 = snap1["routes"][0]
    assert lh1["status"] == "ok"
    assert lh1["fraud_score"] == 8
    assert lh1["ip"] == "192.*.*.4"

    # 2. First 429 -> enters 60s backoff, preserves old reading
    now[0] += 10.0
    mon.probe_route("lighthouse")
    snap2 = mon.get_snapshot()
    lh2 = snap2["routes"][0]
    assert lh2["status"] == "stale"
    assert lh2["rate_limited"] is True
    assert lh2["fraud_score"] == 8
    assert lh2["ip"] == "192.*.*.4"

    # 3. Within backoff window -> skipped (calls does not increment)
    now[0] += 30.0
    assert mon.probe_route("lighthouse") is None
    assert calls[0] == 2

    # 4. After 60s -> probes again, hits non-JSON -> escalates to 120s backoff
    now[0] += 35.0
    mon.probe_route("lighthouse")
    assert calls[0] == 3
    health = mon.get_health()
    assert health["routes"]["lighthouse"]["backoff_step"] == 2
    assert health["routes"]["lighthouse"]["backoff_remaining_sec"] == BACKOFF_SCHEDULE_SEC[1]
    assert mon.get_snapshot()["routes"][0]["fraud_score"] == 8
