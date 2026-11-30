"""Alert evaluation, same-state deduplication, and 60s multi-target aggregation."""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from typing import Callable

from .notice_client import DaozaiNoticeClient
from .parser import IPPureReading, risk_tier
from .probes import ProbeOutcome

ROUTE_LABELS = {
    "lighthouse": "灯塔",
    "clash": "Clash",
    "direct": "本机",
}

TIER_LABELS = {
    "green": "低风险(绿)",
    "yellow": "中风险(黄)",
    "red": "高风险(红)",
}


@dataclass(frozen=True)
class AlertItem:
    route: str
    event_type: str  # "tier_change" | "unreachable" | "residential_drop"
    summary: str
    label: str = ""


class AlertEngine:
    """Detects 3 anomaly classes, deduplicates same-state repeats, and merges within 60s."""

    def __init__(
        self,
        notice_client: DaozaiNoticeClient,
        window_sec: float = 60.0,
        clock: Callable[[], float] = time.monotonic,
        auto_timer: bool = False,
    ) -> None:
        self.notice_client = notice_client
        self.window_sec = max(0.0, float(window_sec))
        self.clock = clock
        self.auto_timer = auto_timer

        self._lock = threading.Lock()
        self._active_unreachable: set[str] = set()
        self._active_residential_drop: set[str] = set()
        self._last_tier_alert: dict[str, str] = {}

        self._pending: list[AlertItem] = []
        self._pending_keys: set[tuple[str, str, str]] = set()
        self._window_started_at: float | None = None
        self._flush_timer: threading.Timer | None = None
        self._seq = 0

    def evaluate(
        self,
        route: str,
        prev_reading: IPPureReading | None,
        outcome: ProbeOutcome,
        *,
        route_label: str | None = None,
        suppressed: bool = False,
    ) -> list[AlertItem]:
        """Evaluate a target probe result and queue any deduplicated alert items."""
        if suppressed:
            return []
        label = route_label or ROUTE_LABELS.get(route, route)
        emitted: list[AlertItem] = []

        with self._lock:
            if outcome.kind == "rate_limited":
                return []

            if outcome.kind == "unreachable":
                if route not in self._active_unreachable:
                    self._active_unreachable.add(route)
                    reason = (outcome.error or "超时/不可达").strip()
                    if len(reason) > 48:
                        reason = reason[:45] + "..."
                    emitted.append(
                        AlertItem(
                            route=route,
                            event_type="unreachable",
                            summary=f"{label} 出口超时或不可达（{reason}）",
                            label=label,
                        )
                    )
            elif outcome.kind == "ok" and outcome.reading is not None:
                reading = outcome.reading
                self._active_unreachable.discard(route)

                if prev_reading is not None:
                    old_tier = risk_tier(prev_reading.fraud_score)
                    new_tier = risk_tier(reading.fraud_score)
                    if old_tier != new_tier:
                        sig = f"{old_tier}->{new_tier}"
                        if self._last_tier_alert.get(route) != sig:
                            self._last_tier_alert[route] = sig
                            emitted.append(
                                AlertItem(
                                    route=route,
                                    event_type="tier_change",
                                    summary=(
                                        f"{label} 风险档位变更："
                                        f"{TIER_LABELS.get(old_tier, old_tier)} → "
                                        f"{TIER_LABELS.get(new_tier, new_tier)}（{reading.fraud_score}）"
                                    ),
                                    label=label,
                                )
                            )
                    else:
                        self._last_tier_alert.pop(route, None)

                if reading.is_residential is True:
                    self._active_residential_drop.discard(route)
                elif (
                    prev_reading is not None
                    and prev_reading.is_residential is True
                    and reading.is_residential is False
                ):
                    if route not in self._active_residential_drop:
                        self._active_residential_drop.add(route)
                        emitted.append(
                            AlertItem(
                                route=route,
                                event_type="residential_drop",
                                summary=f"{label} 住宅 IP 掉为机房 IP（风险分 {reading.fraud_score}）",
                                label=label,
                            )
                        )

            if emitted:
                self._enqueue_locked(emitted)

        if emitted and self.window_sec <= 0:
            self.flush_due()

        return emitted

    def _enqueue_locked(self, items: list[AlertItem]) -> None:
        now = self.clock()
        if self._window_started_at is None:
            self._window_started_at = now
            if self.auto_timer and self.window_sec > 0:
                self._schedule_timer_locked(self.window_sec)

        for item in items:
            key = (item.route, item.event_type, item.summary)
            if key not in self._pending_keys:
                self._pending_keys.add(key)
                self._pending.append(item)

    def _schedule_timer_locked(self, delay: float) -> None:
        if self._flush_timer is not None:
            self._flush_timer.cancel()
        timer = threading.Timer(delay, self.flush_due)
        timer.daemon = True
        self._flush_timer = timer
        timer.start()

    def pending_count(self) -> int:
        with self._lock:
            return len(self._pending)

    def flush_due(self, force: bool = False) -> dict[str, object] | None:
        """Flush aggregated alerts as ONE summary notice when window expires or forced."""
        with self._lock:
            if not self._pending:
                return None
            now = self.clock()
            if not force and self._window_started_at is not None:
                if (now - self._window_started_at) < self.window_sec:
                    return None
            batch = list(self._pending)
            self._pending.clear()
            self._pending_keys.clear()
            self._window_started_at = None
            if self._flush_timer is not None:
                self._flush_timer.cancel()
                self._flush_timer = None
            self._seq += 1
            notice_id = f"ippure-alert-{int(time.time())}-{self._seq}"

        if len(batch) == 1:
            title = f"IPPure 异常：{batch[0].summary}"[:120]
            markdown = f"- {batch[0].summary}"
        else:
            routes: list[str] = []
            for item in batch:
                lbl = item.label or ROUTE_LABELS.get(item.route, item.route)
                if lbl not in routes:
                    routes.append(lbl)
            title = f"IPPure 异常汇总（{' / '.join(routes)}，共 {len(batch)} 项）"[:120]
            markdown = "\n".join(f"- {item.summary}" for item in batch)

        return self.notice_client.notify(
            notice_id=notice_id,
            title=title,
            markdown=markdown,
        )

    def stop(self) -> None:
        with self._lock:
            if self._flush_timer is not None:
                self._flush_timer.cancel()
                self._flush_timer = None
