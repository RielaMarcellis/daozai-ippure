"""Unit tests for AlertEngine: 3 triggers, dedup, and 60s multi-route aggregation."""

from __future__ import annotations

from daozai_ippure.alerting import AlertEngine
from daozai_ippure.parser import IPPureReading
from daozai_ippure.probes import ProbeOutcome


class _FakeNoticeClient:
    def __init__(self) -> None:
        self.calls: list[dict[str, str]] = []

    def notify(
        self,
        notice_id: str,
        title: str,
        markdown: str = "",
        session: str = "",
        action_label: str = "",
    ) -> dict[str, object]:
        self.calls.append(
            {"id": notice_id, "title": title, "markdown": markdown}
        )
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


def test_alert_three_triggers_and_60s_aggregation():
    now = [100.0]
    client = _FakeNoticeClient()
    engine = AlertEngine(
        notice_client=client,  # type: ignore[arg-type]
        window_sec=60.0,
        clock=lambda: now[0],
        auto_timer=False,
    )

    # 1. Lighthouse: tier change green (10) -> yellow (45) at t=100
    ev1 = engine.evaluate(
        "lighthouse",
        _reading(10, True),
        ProbeOutcome(kind="ok", reading=_reading(45, True)),
    )
    assert len(ev1) == 1 and ev1[0].event_type == "tier_change"

    # 2. Clash: unreachable at t=115
    now[0] = 115.0
    ev2 = engine.evaluate(
        "clash",
        _reading(12, True),
        ProbeOutcome(kind="unreachable", error="connection_timeout"),
    )
    assert len(ev2) == 1 and ev2[0].event_type == "unreachable"

    # 3. Direct: residential -> datacenter at t=140
    now[0] = 140.0
    ev3 = engine.evaluate(
        "direct",
        _reading(5, True),
        ProbeOutcome(kind="ok", reading=_reading(18, False)),
    )
    assert len(ev3) == 1 and ev3[0].event_type == "residential_drop"

    # Before 60s window expires -> nothing sent yet
    now[0] = 159.0
    assert engine.flush_due() is None
    assert len(client.calls) == 0

    # At t=160 (60s since first event) -> ONE merged summary notice!
    now[0] = 160.0
    res = engine.flush_due()
    assert res == {"ok": True}
    assert len(client.calls) == 1
    sent = client.calls[0]
    assert "灯塔" in sent["markdown"]
    assert "Clash" in sent["markdown"]
    assert "本机" in sent["markdown"]
    assert "共 3 项" in sent["title"]


def test_alert_dedup_and_429_does_not_alert_unreachable():
    now = [0.0]
    client = _FakeNoticeClient()
    engine = AlertEngine(
        notice_client=client,  # type: ignore[arg-type]
        window_sec=0.0,
        clock=lambda: now[0],
        auto_timer=False,
    )

    # 429 rate-limit must NOT trigger unreachable alert
    ev_429 = engine.evaluate(
        "clash",
        _reading(10, True),
        ProbeOutcome(kind="rate_limited", http_status=429, error="http_429"),
    )
    assert ev_429 == []
    assert len(client.calls) == 0

    # Repeated unreachable on same route deduplicates
    ev_u1 = engine.evaluate("clash", _reading(10), ProbeOutcome(kind="unreachable", error="timeout"))
    ev_u2 = engine.evaluate("clash", _reading(10), ProbeOutcome(kind="unreachable", error="timeout"))
    assert len(ev_u1) == 1
    assert ev_u2 == []
    assert len(client.calls) == 1

    # Recovery clears unreachable dedup state -> subsequent failure alerts again
    engine.evaluate("clash", _reading(10), ProbeOutcome(kind="ok", reading=_reading(10)))
    ev_u3 = engine.evaluate("clash", _reading(10), ProbeOutcome(kind="unreachable", error="timeout"))
    assert len(ev_u3) == 1
    assert len(client.calls) == 2
