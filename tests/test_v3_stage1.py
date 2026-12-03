"""Unit tests for daozai-ippure v3.0 Stage 1 (50/40 hysteresis, daily cap, dual-channel, history)."""

from __future__ import annotations

import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from daozai_ippure.clash_switcher import ClashAutoSwitcher
from daozai_ippure.config import AppConfig
from daozai_ippure.config_migration import ClashAutoSwitchConfig
from daozai_ippure.monitor import IPPureMonitor
from daozai_ippure.parser import IPPureReading
from daozai_ippure.probes import ProbeOutcome
from daozai_ippure.server import IPPureHTTPServer
from daozai_ippure.switch_history import SwitchHistoryStore


class _FakeNotice:
    def __init__(self) -> None:
        self.calls: list[dict[str, str]] = []

    def notify(self, notice_id: str, title: str, markdown: str = "", **_kw):
        self.calls.append({"id": notice_id, "title": title, "markdown": markdown})
        return {"ok": True}


def _reading(score: int, residential: bool = True) -> IPPureReading:
    return IPPureReading(
        ip="203.0.113.55",
        location="US · Los Angeles",
        asn="AS13335",
        as_org="ExampleNet",
        fraud_score=score,
        is_residential=residential,
        is_broadcast=False,
    )


def _http_req(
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


def _dual_proxies(prod_now: str = "US-01", probe_now: str = "US-01", include_probe: bool = True):
    proxies = {
        "Proxy": {
            "type": "Selector",
            "now": prod_now,
            "all": ["US-01", "US-02", "US-03", "US-04"],
        },
        "US-01": {"type": "Hysteria2", "history": [{"delay": 50}]},
        "US-02": {"type": "Hysteria2", "history": [{"delay": 40}]},
        "US-03": {"type": "Hysteria2", "history": [{"delay": 60}]},
        "US-04": {"type": "Hysteria2", "history": [{"delay": 70}]},
    }
    if include_probe:
        proxies["IPPure-Probe"] = {
            "type": "Selector",
            "now": probe_now,
            "all": ["US-01", "US-02", "US-03", "US-04"],
        }
    return {"proxies": proxies}


class TestV3Stage1(unittest.TestCase):
    def test_v2_config_migration_and_50_40_hysteresis(self) -> None:
        sw_default = ClashAutoSwitchConfig.from_dict({"enabled": True, "policy_group": "Proxy"})
        self.assertEqual(sw_default.target_threshold, 40)
        self.assertEqual(sw_default.trigger_threshold, 50)
        self.assertEqual(sw_default.max_auto_switches_per_day, 2)

        sw_legacy = ClashAutoSwitchConfig.from_dict({"score_threshold": 30})
        self.assertEqual(sw_legacy.target_threshold, 30)
        self.assertEqual(sw_legacy.trigger_threshold, 50)

        sw_clamp = ClashAutoSwitchConfig.from_dict({"target_threshold": 45, "trigger_threshold": 20})
        self.assertEqual(sw_clamp.trigger_threshold, 45)

        with tempfile.TemporaryDirectory() as td:
            cfg = AppConfig(
                config_path=Path(td) / "config.json",
                clash_auto_switch=ClashAutoSwitchConfig(
                    enabled=True, policy_group="Proxy", trigger_threshold=50, target_threshold=40
                ),
            )
            switcher = ClashAutoSwitcher(
                cfg,
                probe_clash_fn=lambda: ProbeOutcome(kind="ok", reading=_reading(20)),
                notice_client=_FakeNotice(),  # type: ignore[arg-type]
                sleeper=lambda _: None,
            )
            self.assertFalse(switcher.should_trigger_auto(ProbeOutcome(kind="ok", reading=_reading(40))))
            self.assertFalse(switcher.should_trigger_auto(ProbeOutcome(kind="ok", reading=_reading(41))))
            self.assertFalse(switcher.should_trigger_auto(ProbeOutcome(kind="ok", reading=_reading(50))))
            self.assertTrue(switcher.should_trigger_auto(ProbeOutcome(kind="ok", reading=_reading(51))))
            self.assertTrue(switcher.should_trigger_auto(ProbeOutcome(kind="unreachable", error="timeout")))
            self.assertTrue(switcher.is_outcome_passing(ProbeOutcome(kind="ok", reading=_reading(40))))
            self.assertFalse(switcher.is_outcome_passing(ProbeOutcome(kind="ok", reading=_reading(41))))

    def test_strict_conservative_stay_put_vs_unreachable_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            now = [1000.0]
            group_now = {"Proxy": "US-01", "IPPure-Probe": "US-01"}
            prod_switches: list[str] = []

            def selector(_url, group, node, _secret, _timeout):
                group_now[group] = node
                if group == "Proxy":
                    prod_switches.append(node)

            scores = {"US-02": 42, "US-03": 45, "US-04": 55}
            cfg = AppConfig(
                config_path=Path(td) / "config.json",
                clash_auto_switch=ClashAutoSwitchConfig(
                    enabled=True,
                    policy_group="Proxy",
                    probe_policy_group="IPPure-Probe",
                    probe_proxy_url="http://127.0.0.1:17897",
                    trigger_threshold=50,
                    target_threshold=40,
                    probe_delay_seconds=0.0,
                ),
            )
            sw = ClashAutoSwitcher(
                cfg,
                probe_clash_fn=lambda: ProbeOutcome(kind="unreachable"),
                probe_proxy_fn=lambda _p: ProbeOutcome(kind="ok", reading=_reading(scores[group_now["IPPure-Probe"]])),
                notice_client=_FakeNotice(),  # type: ignore[arg-type]
                fetcher=lambda *_: _dual_proxies(group_now["Proxy"], group_now["IPPure-Probe"]),
                selector=selector,
                clock=lambda: now[0],
                wall_clock=lambda: now[0],
                sleeper=lambda _: None,
            )
            # Reachable original (score 65) + best candidate 42 (>40) -> STAY PUT, 0 prod switches!
            res = sw.optimize(manual=False, initial_outcome=ProbeOutcome(kind="ok", reading=_reading(65)))
            self.assertEqual(res.final_node, "US-01")
            self.assertEqual(prod_switches, [])
            self.assertTrue(sw.in_saturation_backoff())

            # Unreachable original -> clears backoff & falls back to best reachable candidate (US-02, 42)
            sw.clear_dirty_pool()
            res2 = sw.optimize(manual=False, initial_outcome=ProbeOutcome(kind="unreachable", error="down"))
            self.assertEqual(res2.final_node, "US-02")
            self.assertEqual(prod_switches, ["US-02"])

    def test_daily_auto_switch_quota_persistence_and_manual_cached_score(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            wall = [1796198400.0]  # fixed local day
            mono = [1000.0]
            group_now = {"Proxy": "US-01", "IPPure-Probe": "US-01"}

            def selector(_url, group, node, _secret, _timeout):
                group_now[group] = node

            cfg = AppConfig(
                config_path=Path(td) / "config.json",
                clash_auto_switch=ClashAutoSwitchConfig(
                    enabled=True,
                    policy_group="Proxy",
                    probe_policy_group="IPPure-Probe",
                    probe_proxy_url="http://127.0.0.1:17897",
                    trigger_threshold=50,
                    target_threshold=40,
                    max_auto_switches_per_day=2,
                    probe_delay_seconds=0.0,
                    global_cooldown_minutes=0.0,
                    dirty_cooldown_minutes=0.0,
                ),
            )
            sw = ClashAutoSwitcher(
                cfg,
                probe_clash_fn=lambda: ProbeOutcome(kind="ok", reading=_reading(25)),
                probe_proxy_fn=lambda _p: ProbeOutcome(kind="ok", reading=_reading(25)),
                notice_client=_FakeNotice(),  # type: ignore[arg-type]
                fetcher=lambda *_: _dual_proxies(group_now["Proxy"], group_now["IPPure-Probe"]),
                selector=selector,
                clock=lambda: mono[0],
                wall_clock=lambda: wall[0],
                sleeper=lambda _: None,
            )
            # 1st and 2nd auto switch succeed
            r1 = sw.optimize(manual=False, initial_outcome=ProbeOutcome(kind="ok", reading=_reading(60)))
            self.assertTrue(r1.ok)
            r2 = sw.optimize(manual=False, initial_outcome=ProbeOutcome(kind="ok", reading=_reading(60)))
            self.assertTrue(r2.ok)
            self.assertEqual(sw.get_status()["daily_auto_switches_used"], 2)

            # 3rd auto switch same day is blocked by daily cap
            r3 = sw.optimize(manual=False, initial_outcome=ProbeOutcome(kind="ok", reading=_reading(60)))
            self.assertEqual(r3.status, "skipped")
            self.assertIn("今日自动切换已达上限", r3.message)

            # Manual optimize and unreachable bypass daily cap
            r_man = sw.optimize(manual=True, initial_outcome=ProbeOutcome(kind="ok", reading=_reading(60)))
            self.assertTrue(r_man.ok)
            r_unr = sw.optimize(manual=False, initial_outcome=ProbeOutcome(kind="unreachable", error="down"))
            self.assertTrue(r_unr.ok)

            # Restart hydration preserves today's 2/2 cap
            sw_restarted = ClashAutoSwitcher(
                cfg,
                probe_clash_fn=lambda: ProbeOutcome(kind="ok", reading=_reading(25)),
                probe_proxy_fn=lambda _p: ProbeOutcome(kind="ok", reading=_reading(25)),
                notice_client=_FakeNotice(),  # type: ignore[arg-type]
                fetcher=lambda *_: _dual_proxies(group_now["Proxy"], group_now["IPPure-Probe"]),
                selector=selector,
                clock=lambda: mono[0],
                wall_clock=lambda: wall[0],
                sleeper=lambda _: None,
            )
            self.assertEqual(sw_restarted.get_status()["daily_auto_switches_used"], 2)

            # Next day resets quota automatically
            wall[0] += 86400.0
            self.assertEqual(sw_restarted.get_status()["daily_auto_switches_used"], 0)

            # Monitor manual optimize passes cached score (fixes '暂无有效分数')
            mon = IPPureMonitor(
                cfg,
                probe_fns={"clash": lambda: ProbeOutcome(kind="ok", reading=_reading(58))},
                clock=lambda: mono[0],
                wall_clock=lambda: wall[0],
                enable_clash_watcher=False,
            )
            mon.probe_route("clash", allow_auto_optimize=False)
            mon.clash_switcher._fetcher = lambda *_: _dual_proxies("US-01", "US-01")
            mon.clash_switcher._selector = selector
            mon.clash_switcher._probe_proxy_fn = lambda _p: ProbeOutcome(kind="ok", reading=_reading(45))
            mon.clash_switcher.sleeper = lambda _: None
            res_m = mon.trigger_manual_optimize()
            self.assertEqual(res_m.final_score, 58)
            self.assertIn("风险分 58", res_m.message)
            mon.stop()

    def test_saturation_backoff_ladder_and_four_resets(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            now = [1000.0]
            group_now = {"Proxy": "US-01", "IPPure-Probe": "US-01"}

            def selector(_url, group, node, _secret, _timeout):
                group_now[group] = node

            cfg = AppConfig(
                config_path=Path(td) / "config.json",
                clash_auto_switch=ClashAutoSwitchConfig(
                    enabled=True,
                    policy_group="Proxy",
                    probe_policy_group="IPPure-Probe",
                    probe_proxy_url="http://127.0.0.1:17897",
                    trigger_threshold=50,
                    target_threshold=40,
                    probe_delay_seconds=0.0,
                    global_cooldown_minutes=0.0,
                    dirty_cooldown_minutes=0.0,
                ),
            )
            sw = ClashAutoSwitcher(
                cfg,
                probe_clash_fn=lambda: ProbeOutcome(kind="unreachable"),
                probe_proxy_fn=lambda _p: ProbeOutcome(kind="ok", reading=_reading(45)),
                notice_client=_FakeNotice(),  # type: ignore[arg-type]
                fetcher=lambda *_: _dual_proxies(group_now["Proxy"], group_now["IPPure-Probe"]),
                selector=selector,
                clock=lambda: now[0],
                wall_clock=lambda: now[0],
                sleeper=lambda _: None,
            )
            for expected_min in (10, 30, 60, 120, 120):
                sw.optimize(manual=False, initial_outcome=ProbeOutcome(kind="ok", reading=_reading(58)))
                self.assertEqual(sw.get_status()["saturation_backoff_remaining_sec"], expected_min * 60)
                skip = sw.optimize(manual=False, initial_outcome=ProbeOutcome(kind="ok", reading=_reading(58)))
                self.assertEqual(skip.status, "skipped")
                now[0] += expected_min * 60 + 1

            sw.optimize(manual=False, initial_outcome=ProbeOutcome(kind="ok", reading=_reading(58)))
            sw.record_manual_switch()
            self.assertFalse(sw.in_saturation_backoff())
            now[0] += 400

            sw.optimize(manual=False, initial_outcome=ProbeOutcome(kind="ok", reading=_reading(58)))
            sw.optimize(manual=True, initial_outcome=ProbeOutcome(kind="ok", reading=_reading(58)))
            self.assertEqual(sw.get_status()["saturation_backoff_step"], 0)

            sw.optimize(manual=False, initial_outcome=ProbeOutcome(kind="ok", reading=_reading(58)))
            sw.update_config(cfg)
            self.assertEqual(sw.get_status()["saturation_backoff_step"], 0)

            sw.optimize(manual=False, initial_outcome=ProbeOutcome(kind="ok", reading=_reading(58)))
            res_unreach = sw.optimize(
                manual=False, initial_outcome=ProbeOutcome(kind="unreachable", error="conn_reset")
            )
            self.assertNotEqual(res_unreach.status, "skipped")
            events = [h["event"] for h in sw.get_history(limit=50)]
            self.assertGreaterEqual(events.count("backoff_reset"), 4)

    def test_dual_channel_fallback_probe_group_ignored_and_history_http_api(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            now = [2000.0]
            hist_path = Path(td) / "switch_history.jsonl"
            store = SwitchHistoryStore(hist_path, max_entries=500, wall_clock=lambda: 1795921200.0)
            for i in range(520):
                store.append(
                    "probe_summary",
                    channel_mode="dual",
                    from_node=f"US-{i}",
                    to_node=f"US-{i+1}",
                    from_score=55,
                    to_score=20,
                    reason="secret=TOPSECRET_999 url=https://sub.example.com/sub?t=1 ip=203.0.113.88",
                    secrets=("TOPSECRET_999",),
                )
            reloaded = SwitchHistoryStore(hist_path, max_entries=500)
            self.assertEqual(len(reloaded.recent(limit=500)), 500)
            raw_text = hist_path.read_text(encoding="utf-8")
            self.assertNotIn("TOPSECRET_999", raw_text)
            self.assertNotIn("sub.example.com", raw_text)
            self.assertNotIn("203.0.113.88", raw_text)

            cfg = AppConfig(port=0, config_path=Path(td) / "config.json")
            mon = IPPureMonitor(cfg, enable_clash_watcher=False)
            srv = IPPureHTTPServer(("127.0.0.1", 0), mon)
            port = srv.server_address[1]
            base = f"http://127.0.0.1:{port}"
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()
            try:
                s_h, b_h = _http_req(f"{base}/api/clash/history?limit=10")
                self.assertEqual(s_h, 200)
                self.assertEqual(len(json.loads(b_h)["history"]), 10)

                s_bad_th, _ = _http_req(
                    f"{base}/api/config",
                    method="PUT",
                    body={"clash_auto_switch": {"trigger_threshold": 25, "target_threshold": 35}},
                    headers={"Origin": base},
                )
                self.assertEqual(s_bad_th, 400)

                s_bad_url, _ = _http_req(
                    f"{base}/api/config",
                    method="PUT",
                    body={"clash_auto_switch": {"probe_proxy_url": "ftp://127.0.0.1:17897"}},
                    headers={"Origin": base},
                )
                self.assertEqual(s_bad_url, 400)

                s_evil, _ = _http_req(
                    f"{base}/api/config",
                    method="PUT",
                    body={"clash_auto_switch": {"trigger_threshold": 50, "target_threshold": 40}},
                    headers={"Origin": "https://evil.example"},
                )
                self.assertEqual(s_evil, 403)

                s_ok, b_ok = _http_req(
                    f"{base}/api/config",
                    method="PUT",
                    body={
                        "clash_auto_switch": {
                            "trigger_threshold": 50,
                            "target_threshold": 40,
                            "max_auto_switches_per_day": 2,
                            "probe_policy_group": "IPPure-Probe",
                            "probe_proxy_url": "http://127.0.0.1:17897",
                        }
                    },
                    headers={"Origin": base},
                )
                self.assertEqual(s_ok, 200)
                saved_sw = json.loads(b_ok)["config"]["clash_auto_switch"]
                self.assertEqual(saved_sw["trigger_threshold"], 50)
                self.assertEqual(saved_sw["target_threshold"], 40)
                self.assertEqual(saved_sw["max_auto_switches_per_day"], 2)

                s_ui, html = _http_req(f"{base}/")
                self.assertEqual(s_ui, 200)
                self.assertIn("每日自动切换上限", html)
                self.assertIn("Script Override", html)
            finally:
                srv.shutdown()
                srv.server_close()
                mon.stop()


if __name__ == "__main__":
    unittest.main()
