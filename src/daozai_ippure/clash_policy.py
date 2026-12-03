"""Pure hysteresis, backoff, daily quota, candidate selection, and channel-mode policies."""

from __future__ import annotations

import json
import re
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from .config_migration import ClashAutoSwitchConfig, is_valid_proxy_url
from .probes import ProbeOutcome

SATURATION_BACKOFF_MINUTES: tuple[int, ...] = (10, 30, 60, 120)

NON_LEAF_PROXY_TYPES = {
    "Selector",
    "URLTest",
    "Fallback",
    "LoadBalance",
    "Relay",
    "Direct",
    "Reject",
    "Compatible",
    "Pass",
}


def local_date_key(wall_ts: float) -> str:
    """Return YYYY-MM-DD in host local timezone for daily switch quota tracking."""
    return datetime.fromtimestamp(wall_ts, tz=timezone.utc).astimezone().strftime("%Y-%m-%d")


def put_clash_proxy_selection(
    controller_url: str,
    group_name: str,
    node_name: str,
    secret: str = "",
    timeout_sec: float = 3.0,
) -> None:
    """PUT <controller_url>/proxies/<group> with {"name": node_name} on loopback."""
    encoded_group = urllib.parse.quote(group_name, safe="")
    url = f"{controller_url.rstrip('/')}/proxies/{encoded_group}"
    body = json.dumps({"name": node_name}, ensure_ascii=False).encode("utf-8")
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    if secret:
        headers["Authorization"] = f"Bearer {secret}"
    req = urllib.request.Request(url, data=body, headers=headers, method="PUT")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(req, timeout=timeout_sec) as resp:
        resp.read(4096)


def _compile_pattern(pattern: str) -> re.Pattern[str] | None:
    text = (pattern or "").strip()
    if not text:
        return None
    try:
        return re.compile(text, re.IGNORECASE)
    except re.error:
        return re.compile(re.escape(text), re.IGNORECASE)


def _latest_delay(node_info: dict[str, Any]) -> int | None:
    history = node_info.get("history")
    if not isinstance(history, list) or not history:
        return None
    last = history[-1]
    if isinstance(last, dict) and isinstance(last.get("delay"), (int, float)):
        return int(last["delay"])
    return None


@dataclass
class DirtyNodeEntry:
    node: str
    reason: str
    score: int | None
    marked_at: float
    expires_at: float


@dataclass
class OptimizeResult:
    ok: bool
    status: str  # "hit" | "rollback" | "rate_limited" | "skipped" | "no_candidates" | "error"
    final_node: str = ""
    final_score: int | None = None
    final_outcome: ProbeOutcome | None = None
    probed_count: int = 0
    channel_mode: str = "single_fallback"
    message: str = ""
    details: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "status": self.status,
            "final_node": self.final_node,
            "final_score": self.final_score,
            "probed_count": self.probed_count,
            "channel_mode": self.channel_mode,
            "message": self.message,
            "details": self.details,
        }


@dataclass
class DailySwitchQuota:
    """Tracks auto-switch count per local calendar day (resets automatically at midnight)."""

    date_key: str = ""
    count: int = 0

    def _sync_date(self, now_wall: float) -> None:
        today = local_date_key(now_wall)
        if self.date_key != today:
            self.date_key = today
            self.count = 0

    def today_count(self, now_wall: float) -> int:
        self._sync_date(now_wall)
        return self.count

    def is_exhausted(self, now_wall: float, max_per_day: int) -> bool:
        if max_per_day <= 0:
            return False
        return self.today_count(now_wall) >= max_per_day

    def record_switch(self, now_wall: float) -> int:
        self._sync_date(now_wall)
        self.count += 1
        return self.count

    def hydrate_from_history(self, records: list[dict[str, Any]], now_wall: float) -> None:
        """Restore today's auto-switch count from persisted JSONL history after restart."""
        today = local_date_key(now_wall)
        self.date_key = today
        used = 0
        for item in records:
            if item.get("event") != "switch_applied":
                continue
            reason = str(item.get("reason") or "")
            if reason.startswith("manual") or reason.startswith("unreachable"):
                continue
            ts = item.get("ts")
            if isinstance(ts, (int, float)) and local_date_key(float(ts)) == today:
                used += 1
        self.count = used


@dataclass
class SaturationBackoffState:
    """Exponential saturation backoff (10m -> 30m -> 60m -> 120m) when pool has no better node."""

    step: int = 0
    until_mono: float | None = None
    until_wall: float | None = None

    def is_active(self, now_mono: float) -> bool:
        return self.until_mono is not None and now_mono < self.until_mono

    def remaining_sec(self, now_mono: float) -> int:
        if self.until_mono is None:
            return 0
        return max(0, int(round(self.until_mono - now_mono)))

    def enter(self, now_mono: float, now_wall: float) -> int:
        """Advance one backoff step and return the applied backoff duration in minutes."""
        idx = min(self.step, len(SATURATION_BACKOFF_MINUTES) - 1)
        minutes = SATURATION_BACKOFF_MINUTES[idx]
        self.step = min(self.step + 1, len(SATURATION_BACKOFF_MINUTES))
        duration_sec = minutes * 60.0
        self.until_mono = now_mono + duration_sec
        self.until_wall = now_wall + duration_sec
        return minutes

    def reset(self) -> bool:
        """Reset backoff state; return True if any backoff state was cleared."""
        had_state = self.step > 0 or self.until_mono is not None
        self.step = 0
        self.until_mono = None
        self.until_wall = None
        return had_state


def resolve_channel_mode(
    sw: ClashAutoSwitchConfig,
    proxies_payload: dict[str, Any] | None,
) -> tuple[str, str]:
    """Return ('dual', '') if dual-channel probe group is valid, else ('single_fallback', reason)."""
    probe_group = (sw.probe_policy_group or "").strip()
    probe_url = (sw.probe_proxy_url or "").strip()
    if not probe_group or not probe_url:
        return "single_fallback", "未配置独立探测组或探测代理"
    if not is_valid_proxy_url(probe_url):
        return "single_fallback", "独立探测代理地址格式无效"
    if probe_group == sw.policy_group:
        return "single_fallback", "探测组与生产组相同"
    if proxies_payload is not None:
        proxies = proxies_payload.get("proxies")
        if not isinstance(proxies, dict) or not isinstance(proxies.get(probe_group), dict):
            return "single_fallback", f"Clash 中未找到探测组：{probe_group}"
    return "dual", ""


def filter_and_rank_candidates(
    proxies_payload: dict[str, Any],
    group_name: str,
    current_node: str,
    sw: ClashAutoSwitchConfig,
    dirty_names: set[str],
) -> list[str]:
    """Filter group nodes by dirty pool, whitelist/blacklist, leaf type, and rank by delay."""
    proxies = proxies_payload.get("proxies")
    if not isinstance(proxies, dict):
        return []
    group_info = proxies.get(group_name)
    if not isinstance(group_info, dict):
        return []
    all_names = group_info.get("all")
    if not isinstance(all_names, list):
        return []

    wl = _compile_pattern(sw.whitelist_pattern)
    bl = _compile_pattern(sw.blacklist_pattern)
    scored: list[tuple[int, int, str]] = []
    for idx, raw_name in enumerate(all_names):
        name = str(raw_name)
        if not name or name == current_node or name in dirty_names:
            continue
        if bl and bl.search(name):
            continue
        if wl and not wl.search(name):
            continue
        info = proxies.get(name)
        if isinstance(info, dict):
            if str(info.get("type") or "") in NON_LEAF_PROXY_TYPES:
                continue
            delay = _latest_delay(info)
            if delay is not None and delay <= 0:
                continue
            rank = delay if delay is not None else 999999
        else:
            rank = 999999
        scored.append((rank, idx, name))

    scored.sort(key=lambda item: (item[0], item[1]))
    return [item[2] for item in scored]


def is_outcome_passing_target(outcome: ProbeOutcome, sw: ClashAutoSwitchConfig) -> bool:
    """Return True if candidate meets target_threshold (and residential requirement)."""
    if outcome.kind != "ok" or outcome.reading is None:
        return False
    if outcome.reading.fraud_score > sw.target_threshold:
        return False
    if sw.require_residential and outcome.reading.is_residential is not True:
        return False
    return True


def should_trigger_auto_hysteresis(outcome: ProbeOutcome, sw: ClashAutoSwitchConfig) -> bool:
    """Return True when current node should trigger auto-optimization under hysteresis."""
    if not sw.enabled or not sw.policy_group:
        return False
    if outcome.kind == "rate_limited":
        return False
    if outcome.kind == "unreachable":
        return True
    if outcome.kind != "ok" or outcome.reading is None:
        return True
    if sw.require_residential and outcome.reading.is_residential is not True:
        return True
    return outcome.reading.fraud_score > sw.trigger_threshold


def should_fallback_on_unreachable(
    original_outcome: ProbeOutcome | None,
    candidate_outcome: ProbeOutcome | None,
    sw: ClashAutoSwitchConfig,
) -> bool:
    """Strict conservative policy: only fallback to non-target node when original is unreachable."""
    if candidate_outcome is None or candidate_outcome.kind != "ok" or candidate_outcome.reading is None:
        return False
    if sw.require_residential and candidate_outcome.reading.is_residential is not True:
        return False
    return original_outcome is not None and original_outcome.kind == "unreachable"
