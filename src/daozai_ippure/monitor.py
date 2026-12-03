"""Multi-target monitor coordinator with independent backoff, local time, and Clash integration."""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable

from .alerting import AlertEngine
from .clash_switcher import ClashAutoSwitcher, OptimizeResult
from .clash_watcher import ClashWatcher, fetch_clash_proxies, list_policy_groups
from .config import AppConfig, save_config
from .config_migration import TargetConfig, normalize_targets
from .notice_client import DaozaiNoticeClient
from .parser import IPPureReading, mask_ip_address, risk_tier
from .probes import ProbeOutcome, probe_target

ROUTES = ("lighthouse", "clash", "direct")
BACKOFF_SCHEDULE_SEC = (60.0, 120.0, 300.0, 600.0)


def _iso_utc(ts: float | None) -> str | None:
    if ts is None:
        return None
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat()


def format_local_hhmm(ts: float | None) -> str | None:
    """Format unix timestamp as HH:MM in host local timezone (bypasses QuickJS UTC+0)."""
    if ts is None:
        return None
    return datetime.fromtimestamp(ts, tz=timezone.utc).astimezone().strftime("%H:%M")


@dataclass
class RouteState:
    route: str
    last_reading: IPPureReading | None = None
    reachable: bool = False
    rate_limited: bool = False
    stale: bool = False
    backoff_step: int = 0
    backoff_until_mono: float | None = None
    backoff_until_wall: float | None = None
    last_attempt_at: float | None = None
    last_success_at: float | None = None
    last_latency_ms: int | None = None
    last_error: str | None = None


class IPPureMonitor:
    """Manages dynamic targets[], independent backoff, Clash watcher/switcher, and snapshot cache."""

    def __init__(
        self,
        config: AppConfig,
        notice_client: DaozaiNoticeClient | None = None,
        alert_engine: AlertEngine | None = None,
        probe_fns: dict[str, Callable[[], ProbeOutcome]] | None = None,
        clock: Callable[[], float] = time.monotonic,
        wall_clock: Callable[[], float] = time.time,
        enable_clash_watcher: bool = True,
    ) -> None:
        self.config = config
        self.clock = clock
        self.wall_clock = wall_clock
        self._started_at = clock()

        self.notice_client = notice_client or DaozaiNoticeClient(
            source_id=config.notice_source_id
        )
        self.alert_engine = alert_engine or AlertEngine(
            notice_client=self.notice_client,
            window_sec=config.alert_window_sec,
            clock=clock,
            auto_timer=True,
        )

        self._custom_probe_fns: dict[str, Callable[[], ProbeOutcome]] = dict(probe_fns or {})
        self._lock = threading.Lock()
        self._states: dict[str, RouteState] = {
            t.id: RouteState(route=t.id) for t in config.targets
        }
        self._stop_event = threading.Event()
        self._fallback_thread: threading.Thread | None = None

        self.clash_switcher = ClashAutoSwitcher(
            config=config,
            probe_clash_fn=self._probe_primary_clash_raw,
            notice_client=self.notice_client,
            clock=clock,
            wall_clock=wall_clock,
            on_state_changed=self._on_switcher_finished,
            on_watcher_sync=self._sync_watcher_baseline,
        )

        self._clash_watcher: ClashWatcher | None = None
        if enable_clash_watcher:
            self._clash_watcher = ClashWatcher(
                controller_url=config.clash_controller,
                on_switch=self._on_clash_manual_switch,
                secret=config.clash_secret,
                poll_interval_sec=config.clash_poll_interval_sec,
                debounce_sec=config.clash_debounce_sec,
                is_suppressed=lambda: self.clash_switcher.is_optimizing,
            )

    def _get_target(self, target_id: str) -> TargetConfig | None:
        for t in self.config.targets:
            if t.id == target_id:
                return t
        return None

    def _clash_bound_targets(self) -> list[TargetConfig]:
        return [t for t in self.config.targets if t.enabled and t.type == "proxy" and t.clash_bound]

    def _probe_primary_clash_raw(self) -> ProbeOutcome:
        targets = self._clash_bound_targets()
        if not targets:
            return ProbeOutcome(kind="unreachable", error="no_clash_bound_target", latency_ms=0)
        target = targets[0]
        if target.id in self._custom_probe_fns:
            return self._custom_probe_fns[target.id]()
        return probe_target(target, self.config.ippure_url, timeout_sec=self.config.probe_timeout_sec)

    def _sync_watcher_baseline(self) -> None:
        if self._clash_watcher is not None:
            self._clash_watcher.sync_baseline(None)

    def _on_switcher_finished(self, _node: str, outcome: ProbeOutcome | None) -> None:
        if outcome is None:
            return
        targets = self._clash_bound_targets()
        if not targets:
            return
        self._apply_outcome(targets[0], outcome, suppressed_alert=True)

    def _on_clash_manual_switch(self, changes: dict[str, tuple[str, str]]) -> None:
        # Ignore probe_policy_group changes to prevent self-triggering manual grace or backoff reset
        probe_group = (self.config.clash_auto_switch.probe_policy_group or "").strip()
        if changes and probe_group:
            effective = {g: v for g, v in changes.items() if g != probe_group}
            if not effective:
                return
        self.clash_switcher.record_manual_switch()
        for target in self._clash_bound_targets():
            self.probe_route(target.id, respect_backoff=True, allow_auto_optimize=False)

    def apply_config(self, new_config: AppConfig, *, persist: bool = True) -> None:
        """Hot-reload targets & Clash settings cleanly without losing cached readings for existing IDs."""
        new_config.targets = normalize_targets(new_config.targets)
        with self._lock:
            self.config = new_config
            new_ids = {t.id for t in new_config.targets}
            for tid in list(self._states.keys()):
                if tid not in new_ids:
                    self._states.pop(tid, None)
            for t in new_config.targets:
                if t.id not in self._states:
                    self._states[t.id] = RouteState(route=t.id)
        self.clash_switcher.update_config(new_config)
        if self._clash_watcher is not None:
            self._clash_watcher.update_controller(
                new_config.clash_controller,
                new_config.clash_secret,
                new_config.clash_debounce_sec,
            )
        if persist:
            save_config(new_config)

    def _apply_outcome(
        self,
        target: TargetConfig,
        outcome: ProbeOutcome,
        *,
        suppressed_alert: bool = False,
    ) -> IPPureReading | None:
        now_mono = self.clock()
        now_wall = self.wall_clock()
        with self._lock:
            state = self._states.setdefault(target.id, RouteState(route=target.id))
            prev_reading = state.last_reading
            state.last_attempt_at = now_wall
            state.last_latency_ms = outcome.latency_ms

            if outcome.kind == "ok" and outcome.reading is not None:
                state.last_reading = outcome.reading
                state.reachable = True
                state.rate_limited = False
                state.stale = False
                state.backoff_step = 0
                state.backoff_until_mono = None
                state.backoff_until_wall = None
                state.last_success_at = now_wall
                state.last_error = None
            elif outcome.kind == "rate_limited":
                delay = BACKOFF_SCHEDULE_SEC[
                    min(state.backoff_step, len(BACKOFF_SCHEDULE_SEC) - 1)
                ]
                state.backoff_step += 1
                state.backoff_until_mono = now_mono + delay
                state.backoff_until_wall = now_wall + delay
                state.rate_limited = True
                state.stale = state.last_reading is not None
                state.last_error = outcome.error or "rate_limited"
            else:
                state.reachable = False
                state.last_error = outcome.error or "unreachable"

        self.alert_engine.evaluate(
            target.id,
            prev_reading,
            outcome,
            route_label=target.name,
            suppressed=suppressed_alert or self.clash_switcher.is_optimizing,
        )
        return prev_reading

    def probe_route(
        self,
        route: str,
        respect_backoff: bool = True,
        allow_auto_optimize: bool = True,
    ) -> ProbeOutcome | None:
        """Probe a single target by ID with independent rate-limit backoff."""
        with self._lock:
            target = self._get_target(route)
            if target is None:
                raise ValueError(f"Unknown route: {route}")
            if not target.enabled:
                return None
            state = self._states.setdefault(route, RouteState(route=route))
            now_mono = self.clock()
            if (
                respect_backoff
                and state.backoff_until_mono is not None
                and now_mono < state.backoff_until_mono
            ):
                return None
            url = self.config.ippure_url
            timeout_sec = self.config.probe_timeout_sec
            custom_fn = self._custom_probe_fns.get(route)

        outcome = custom_fn() if custom_fn else probe_target(target, url, timeout_sec=timeout_sec)
        self._apply_outcome(target, outcome)

        if (
            allow_auto_optimize
            and target.clash_bound
            and self.clash_switcher.should_trigger_auto(outcome)
        ):
            threading.Thread(
                target=self.clash_switcher.optimize,
                kwargs={"manual": False, "initial_outcome": outcome},
                name="clash-auto-optimize",
                daemon=True,
            ).start()

        return outcome

    def probe_all(self, respect_backoff: bool = True) -> dict[str, ProbeOutcome | None]:
        """Probe all enabled targets concurrently."""
        with self._lock:
            enabled_ids = [t.id for t in self.config.targets if t.enabled]

        results: dict[str, ProbeOutcome | None] = {}
        threads: list[threading.Thread] = []

        def _worker(tid: str) -> None:
            results[tid] = self.probe_route(tid, respect_backoff=respect_backoff)

        for tid in enabled_ids:
            t = threading.Thread(target=_worker, args=(tid,), daemon=True)
            t.start()
            threads.append(t)
        for t in threads:
            t.join()
        return results

    def list_clash_groups(self) -> list[dict[str, Any]]:
        payload = fetch_clash_proxies(
            self.config.clash_controller,
            self.config.clash_secret,
            timeout_sec=3.0,
        )
        return list_policy_groups(payload)

    def _cached_primary_clash_outcome(self) -> ProbeOutcome | None:
        targets = self._clash_bound_targets()
        if not targets:
            return None
        with self._lock:
            st = self._states.get(targets[0].id)
            if st is None:
                return None
            if st.reachable and st.last_reading is not None:
                return ProbeOutcome(kind="ok", reading=st.last_reading, latency_ms=st.last_latency_ms)
            if not st.reachable and st.last_attempt_at is not None:
                return ProbeOutcome(kind="unreachable", error=st.last_error or "unreachable")
        return None

    def trigger_manual_optimize(self) -> OptimizeResult:
        initial = self._cached_primary_clash_outcome()
        return self.clash_switcher.optimize(manual=True, initial_outcome=initial)

    def get_switch_history(self, limit: int = 50) -> list[dict[str, Any]]:
        return self.clash_switcher.get_history(limit=limit)

    def get_snapshot(self) -> dict[str, Any]:
        """Return pure in-memory cached snapshot (zero external I/O) with local HH:MM time."""
        now_wall = self.wall_clock()
        now_mono = self.clock()
        routes_out: list[dict[str, Any]] = []
        pinned_parts: list[str] = []
        scores: list[int | None] = []
        latest_obs: float | None = None

        with self._lock:
            ordered_targets = sorted(self.config.targets, key=lambda t: t.order)
            mask_ip = self.config.mask_ip
            for target in ordered_targets:
                st = self._states.setdefault(target.id, RouteState(route=target.id))
                reading = st.last_reading
                in_backoff = (
                    st.backoff_until_mono is not None
                    and now_mono < st.backoff_until_mono
                )
                if st.last_success_at is not None:
                    if latest_obs is None or st.last_success_at > latest_obs:
                        latest_obs = st.last_success_at

                if st.rate_limited and reading is not None:
                    status = "stale"
                    score: int | None = reading.fraud_score
                elif st.reachable and reading is not None:
                    status = "ok"
                    score = reading.fraud_score
                else:
                    status = "offline"
                    score = None

                tier = risk_tier(score)
                if target.enabled and target.pin_to_island and len(scores) < 5:
                    scores.append(score)
                    pinned_parts.append("--" if score is None else str(score))

                display_reading = reading if status in ("ok", "stale") else None
                routes_out.append(
                    {
                        "id": target.id,
                        "label": target.name,
                        "type": target.type,
                        "enabled": target.enabled,
                        "pin_to_island": target.pin_to_island,
                        "order": target.order,
                        "clash_bound": target.clash_bound,
                        "status": status,
                        "reachable": st.reachable,
                        "rate_limited": st.rate_limited and in_backoff,
                        "stale": status == "stale",
                        "backoff_until": int(st.backoff_until_wall)
                        if (st.backoff_until_wall and in_backoff)
                        else None,
                        "fraud_score": score,
                        "tier": tier,
                        "ip": mask_ip_address(display_reading.ip, mask_ip)
                        if display_reading
                        else "",
                        "location": display_reading.location if display_reading else "",
                        "asn": display_reading.asn if display_reading else "",
                        "as_org": display_reading.as_org if display_reading else "",
                        "is_residential": display_reading.is_residential
                        if display_reading
                        else None,
                        "is_broadcast": display_reading.is_broadcast
                        if display_reading
                        else None,
                        "updated_at": _iso_utc(st.last_success_at),
                        "updated_at_local": format_local_hhmm(st.last_success_at),
                        "observed_at": int(st.last_success_at)
                        if st.last_success_at
                        else None,
                        "latency_ms": st.last_latency_ms,
                        "error": st.last_error,
                    }
                )

        obs_ts = latest_obs if latest_obs is not None else now_wall
        return {
            "version": 2,
            "updated_at": _iso_utc(obs_ts),
            "updated_at_local": format_local_hhmm(obs_ts),
            "observed_at": int(obs_ts),
            "mask_ip": self.config.mask_ip,
            "pinned": {
                "text": " · ".join(pinned_parts) if pinned_parts else "--",
                "scores": scores,
            },
            "routes": routes_out,
        }

    def get_health(self) -> dict[str, Any]:
        """Return daemon health, per-target refresh/backoff state, and safe config summary."""
        now_mono = self.clock()
        route_health: dict[str, Any] = {}
        with self._lock:
            for target in sorted(self.config.targets, key=lambda t: t.order):
                st = self._states.setdefault(target.id, RouteState(route=target.id))
                in_backoff = (
                    st.backoff_until_mono is not None
                    and now_mono < st.backoff_until_mono
                )
                route_health[target.id] = {
                    "name": target.name,
                    "type": target.type,
                    "enabled": target.enabled,
                    "reachable": st.reachable,
                    "has_cached_reading": st.last_reading is not None,
                    "rate_limited": st.rate_limited and in_backoff,
                    "backoff_step": st.backoff_step,
                    "backoff_remaining_sec": round(st.backoff_until_mono - now_mono, 1)
                    if (st.backoff_until_mono and in_backoff)
                    else 0.0,
                    "last_attempt_at": _iso_utc(st.last_attempt_at),
                    "last_success_at": _iso_utc(st.last_success_at),
                    "last_success_local": format_local_hhmm(st.last_success_at),
                    "last_error": st.last_error,
                }
            cfg_summary = self.config.safe_summary()
        return {
            "status": "ok",
            "uptime_sec": round(now_mono - self._started_at, 2),
            "pending_alerts": self.alert_engine.pending_count(),
            "routes": route_health,
            "clash_switcher": self.clash_switcher.get_status(),
            "config": cfg_summary,
        }

    def _fallback_loop(self) -> None:
        self.probe_all(respect_backoff=True)
        while not self._stop_event.wait(self.config.fallback_interval_sec):
            self.probe_all(respect_backoff=True)

    def start(self) -> None:
        self._stop_event.clear()
        self._fallback_thread = threading.Thread(
            target=self._fallback_loop, name="ippure-fallback", daemon=True
        )
        self._fallback_thread.start()
        if self._clash_watcher is not None:
            self._clash_watcher.start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._clash_watcher is not None:
            self._clash_watcher.stop()
        self.alert_engine.stop()
        if self._fallback_thread is not None:
            self._fallback_thread.join(timeout=2.0)
            self._fallback_thread = None
