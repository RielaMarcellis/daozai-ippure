"""Unit tests for ClashAutoSwitcher: 4 guardrails, manual grace, dedup, and rollback."""

from __future__ import annotations

from daozai_ippure.clash_switcher import ClashAutoSwitcher
from daozai_ippure.config import AppConfig
from daozai_ippure.config_migration import ClashAutoSwitchConfig
from daozai_ippure.parser import IPPureReading
from daozai_ippure.probes import ProbeOutcome


class _FakeNoticeClient:
    def __init__(self) -> None:
        self.calls: list[dict[str, str]] = []

    def notify(self, notice_id: str, title: str, markdown: str = "", **_kw):
        self.calls.append({"id": notice_id, "title": title, "markdown": markdown})
        return {"ok": True}


def _reading(score: int, residential: bool = True) -> IPPureReading:
    return IPPureReading(
        ip="192.0.2.4",
        location="JP · Tokyo",
        asn="AS2516",
        as_org="KDDI",
        fraud_score=score,
        is_residential=residential,
        is_broadcast=False,
    )


def _mock_proxies(current: str = "JP-01"):
    return {
        "proxies": {
            "Proxy": {
                "type": "Selector",
                "now": current,
                "all": [
                    "剩余流量：120GB",
                    "官网地址",
                    "AUTO",
                    "DIRECT",
                    "JP-01",
                    "JP-Timeout",
                    "JP-02",
                    "JP-03",
                    "JP-04",
                    "JP-05",
                    "JP-06",
                    "JP-07",
                ],
            },
            "AUTO": {"type": "URLTest", "now": "JP-01", "all": ["JP-01", "JP-02"]},
            "DIRECT": {"type": "Direct"},
            "JP-01": {"type": "Shadowsocks", "history": [{"delay": 50}]},
            "JP-Timeout": {"type": "Shadowsocks", "history": [{"delay": 0}]},
            "JP-02": {"type": "Shadowsocks", "history": [{"delay": 80}]},
            "JP-03": {"type": "Shadowsocks", "history": [{"delay": 40}]},
            "JP-04": {"type": "Shadowsocks", "history": [{"delay": 90}]},
            "JP-05": {"type": "Shadowsocks", "history": [{"delay": 100}]},
            "JP-06": {"type": "Shadowsocks", "history": [{"delay": 110}]},
            "JP-07": {"type": "Shadowsocks", "history": [{"delay": 120}]},
        }
    }


def _make_config(**sw_overrides) -> AppConfig:
    sw_defaults = {
        "enabled": True,
        "policy_group": "Proxy",
        "score_threshold": 30,
        "require_residential": False,
        "max_probes_per_round": 5,
        "probe_delay_seconds": 0.0,
        "dirty_cooldown_minutes": 30.0,
        "global_cooldown_minutes": 10.0,
        "manual_grace_minutes": 5.0,
    }
    sw_defaults.update(sw_overrides)
    return AppConfig(clash_auto_switch=ClashAutoSwitchConfig(**sw_defaults))


def test_hit_and_stop_immediately_with_candidate_filtering():
    now = [1000.0]
    selected: list[str] = []
    notice = _FakeNoticeClient()
    outcomes_by_node = {
        "JP-03": ProbeOutcome(kind="ok", reading=_reading(55)),  # fail (>30)
        "JP-02": ProbeOutcome(kind="ok", reading=_reading(12)),  # hit! (<=30)
        "JP-04": ProbeOutcome(kind="ok", reading=_reading(5)),   # must NOT be probed
    }

    def selector(_url, _group, node, _secret, _timeout):
        selected.append(node)

    def probe_fn():
        return outcomes_by_node[selected[-1]]

    sw = ClashAutoSwitcher(
        _make_config(),
        probe_clash_fn=probe_fn,
        notice_client=notice,  # type: ignore[arg-type]
        fetcher=lambda *_: _mock_proxies("JP-01"),
        selector=selector,
        clock=lambda: now[0],
        wall_clock=lambda: now[0],
        sleeper=lambda _s: None,
    )

    res = sw.optimize(manual=False, initial_outcome=ProbeOutcome(kind="ok", reading=_reading(70)))
    assert res.ok is True
    assert res.status == "hit"
    assert res.final_node == "JP-02"
    assert res.final_score == 12
    assert res.probed_count == 2
    # Verified: JP-03 (40ms) tested first, then JP-02 (80ms) hit -> stopped! No blacklist/AUTO/timeout probed.
    assert selected == ["JP-03", "JP-02"]
    assert len(notice.calls) == 1
    assert "JP-02" in notice.calls[0]["title"]
    # Dirty pool contains JP-01 (initial) and JP-03 (failed)
    dirty_names = {d["node"] for d in sw.get_dirty_pool()}
    assert dirty_names == {"JP-01", "JP-03"}


def test_all_fail_rollback_to_lowest_score_and_max_5_probes():
    now = [1000.0]
    selected: list[str] = []
    notice = _FakeNoticeClient()
    scores = {"JP-03": 80, "JP-02": 42, "JP-04": 65, "JP-05": 90, "JP-06": 77, "JP-07": 10}

    def selector(_url, _group, node, _secret, _timeout):
        selected.append(node)

    def probe_fn():
        return ProbeOutcome(kind="ok", reading=_reading(scores[selected[-1]]))

    sw = ClashAutoSwitcher(
        _make_config(max_probes_per_round=5),
        probe_clash_fn=probe_fn,
        notice_client=notice,  # type: ignore[arg-type]
        fetcher=lambda *_: _mock_proxies("JP-01"),
        selector=selector,
        clock=lambda: now[0],
        wall_clock=lambda: now[0],
        sleeper=lambda _s: None,
    )

    res = sw.optimize(manual=False, initial_outcome=ProbeOutcome(kind="ok", reading=_reading(88)))
    assert res.ok is False
    assert res.status == "rollback"
    assert res.probed_count == 5
    # JP-07 (6th candidate) must NOT be probed; rolled back to JP-02 (lowest score 42)
    assert "JP-07" not in selected
    assert selected[-1] == "JP-02"
    assert res.final_node == "JP-02"
    assert res.final_score == 42
    assert len(notice.calls) == 1
    assert "回滚" in notice.calls[0]["title"]


def test_429_circuit_breaker_aborts_immediately():
    now = [1000.0]
    selected: list[str] = []
    notice = _FakeNoticeClient()

    def selector(_url, _group, node, _secret, _timeout):
        selected.append(node)

    sw = ClashAutoSwitcher(
        _make_config(),
        probe_clash_fn=lambda: ProbeOutcome(kind="rate_limited", http_status=429, error="http_429"),
        notice_client=notice,  # type: ignore[arg-type]
        fetcher=lambda *_: _mock_proxies("JP-01"),
        selector=selector,
        clock=lambda: now[0],
        wall_clock=lambda: now[0],
        sleeper=lambda _s: None,
    )

    res = sw.optimize(manual=True)
    assert res.ok is False
    assert res.status == "rate_limited"
    assert res.probed_count == 1
    assert len(selected) == 1
    assert len(notice.calls) == 1
    assert "熔断" in notice.calls[0]["title"]


def test_dirty_30m_cooldown_global_10m_cooldown_and_manual_5m_grace():
    now = [1000.0]
    selected: list[str] = []
    notice = _FakeNoticeClient()

    def selector(_url, _group, node, _secret, _timeout):
        selected.append(node)

    sw = ClashAutoSwitcher(
        _make_config(
            dirty_cooldown_minutes=30.0,
            global_cooldown_minutes=10.0,
            manual_grace_minutes=5.0,
        ),
        probe_clash_fn=lambda: ProbeOutcome(kind="ok", reading=_reading(10)),
        notice_client=notice,  # type: ignore[arg-type]
        fetcher=lambda *_: _mock_proxies("JP-01"),
        selector=selector,
        clock=lambda: now[0],
        wall_clock=lambda: now[0],
        sleeper=lambda _s: None,
    )

    # 1. Manual switch starts 5-minute grace period -> auto optimize skipped
    sw.record_manual_switch()
    r_grace = sw.optimize(manual=False)
    assert r_grace.status == "skipped"
    assert "宽限期" in r_grace.message

    # After 5 minutes (300s) -> auto optimize allowed
    now[0] += 301.0
    sw.mark_dirty("JP-03", "score=80", 80)
    r_auto = sw.optimize(manual=False)
    assert r_auto.status == "hit"
    # JP-03 was in dirty pool -> skipped, selected JP-02 instead
    assert r_auto.final_node == "JP-02"

    # 2. Global 10-minute cooldown blocks second auto run
    now[0] += 120.0
    r_cd = sw.optimize(manual=False)
    assert r_cd.status == "skipped"
    assert "全局冷却" in r_cd.message

    # Manual trigger bypasses global cooldown
    r_man = sw.optimize(manual=True)
    assert r_man.status == "hit"

    # 3. Clear dirty pool restores JP-03 immediately
    assert sw.clear_dirty_pool() >= 1
    assert sw.get_dirty_pool() == []
