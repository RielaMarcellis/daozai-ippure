"""Clash auto-switch pure IP engine with 4 anti-rate-limit/anti-flap guardrails."""

from __future__ import annotations

import json
import re
import threading
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Callable

from .clash_watcher import fetch_clash_proxies
from .config import AppConfig
from .notice_client import DaozaiNoticeClient
from .probes import ProbeOutcome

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
    message: str = ""
    details: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "status": self.status,
            "final_node": self.final_node,
            "final_score": self.final_score,
            "probed_count": self.probed_count,
            "message": self.message,
            "details": self.details,
        }


class ClashAutoSwitcher:
    """Scoped single-group Clash pure-IP optimizer with cooldowns and rollback."""

    def __init__(
        self,
        config: AppConfig,
        probe_clash_fn: Callable[[], ProbeOutcome],
        notice_client: DaozaiNoticeClient,
        *,
        fetcher: Callable[[str, str, float], dict[str, Any]] = fetch_clash_proxies,
        selector: Callable[[str, str, str, str, float], None] = put_clash_proxy_selection,
        clock: Callable[[], float] = time.monotonic,
        wall_clock: Callable[[], float] = time.time,
        sleeper: Callable[[float], None] = time.sleep,
        on_state_changed: Callable[[str, ProbeOutcome | None], None] | None = None,
        on_watcher_sync: Callable[[], None] | None = None,
    ) -> None:
        self.config = config
        self._probe_clash_fn = probe_clash_fn
        self.notice_client = notice_client
        self._fetcher = fetcher
        self._selector = selector
        self.clock = clock
        self.wall_clock = wall_clock
        self.sleeper = sleeper
        self._on_state_changed = on_state_changed
        self._on_watcher_sync = on_watcher_sync

        self._lock = threading.Lock()
        self._run_lock = threading.Lock()
        self._is_optimizing = False
        self._dirty_pool: dict[str, DirtyNodeEntry] = {}
        self._last_auto_run_at: float | None = None
        self._manual_grace_until: float | None = None
        self._last_result: dict[str, Any] | None = None
        self._seq = 0

    @property
    def is_optimizing(self) -> bool:
        with self._lock:
            return self._is_optimizing

    def update_config(self, config: AppConfig) -> None:
        with self._lock:
            self.config = config

    def record_manual_switch(self) -> None:
        """Start manual-switch grace period so auto-optimizer won't fight the user."""
        with self._lock:
            grace_sec = self.config.clash_auto_switch.manual_grace_minutes * 60.0
            if grace_sec > 0:
                self._manual_grace_until = self.clock() + grace_sec

    def in_manual_grace(self) -> bool:
        with self._lock:
            if self._manual_grace_until is None:
                return False
            return self.clock() < self._manual_grace_until

    def in_global_cooldown(self) -> bool:
        with self._lock:
            if self._last_auto_run_at is None:
                return False
            cd = self.config.clash_auto_switch.global_cooldown_minutes * 60.0
            return (self.clock() - self._last_auto_run_at) < cd

    def _prune_dirty_locked(self, now: float) -> None:
        expired = [k for k, v in self._dirty_pool.items() if now >= v.expires_at]
        for k in expired:
            self._dirty_pool.pop(k, None)

    def mark_dirty(self, node: str, reason: str, score: int | None) -> None:
        if not node:
            return
        now = self.clock()
        with self._lock:
            ttl = self.config.clash_auto_switch.dirty_cooldown_minutes * 60.0
            if ttl <= 0:
                return
            self._dirty_pool[node] = DirtyNodeEntry(
                node=node,
                reason=reason,
                score=score,
                marked_at=now,
                expires_at=now + ttl,
            )

    def clear_dirty_pool(self) -> int:
        with self._lock:
            count = len(self._dirty_pool)
            self._dirty_pool.clear()
            return count

    def get_dirty_pool(self) -> list[dict[str, Any]]:
        now = self.clock()
        with self._lock:
            self._prune_dirty_locked(now)
            return [
                {
                    "node": e.node,
                    "reason": e.reason,
                    "score": e.score,
                    "remaining_sec": max(0, int(round(e.expires_at - now))),
                }
                for e in sorted(self._dirty_pool.values(), key=lambda x: x.expires_at)
            ]

    def get_status(self) -> dict[str, Any]:
        now = self.clock()
        with self._lock:
            self._prune_dirty_locked(now)
            cd_rem = 0
            if self._last_auto_run_at is not None:
                cd_total = self.config.clash_auto_switch.global_cooldown_minutes * 60.0
                cd_rem = max(0, int(round(cd_total - (now - self._last_auto_run_at))))
            grace_rem = 0
            if self._manual_grace_until is not None:
                grace_rem = max(0, int(round(self._manual_grace_until - now)))
            return {
                "enabled": self.config.clash_auto_switch.enabled,
                "policy_group": self.config.clash_auto_switch.policy_group,
                "is_optimizing": self._is_optimizing,
                "global_cooldown_remaining_sec": cd_rem,
                "manual_grace_remaining_sec": grace_rem,
                "dirty_pool": [
                    {
                        "node": e.node,
                        "reason": e.reason,
                        "score": e.score,
                        "remaining_sec": max(0, int(round(e.expires_at - now))),
                    }
                    for e in sorted(self._dirty_pool.values(), key=lambda x: x.expires_at)
                ],
                "last_result": self._last_result,
            }

    def is_outcome_passing(self, outcome: ProbeOutcome) -> bool:
        if outcome.kind != "ok" or outcome.reading is None:
            return False
        sw = self.config.clash_auto_switch
        if outcome.reading.fraud_score > sw.score_threshold:
            return False
        if sw.require_residential and outcome.reading.is_residential is not True:
            return False
        return True

    def should_trigger_auto(self, outcome: ProbeOutcome) -> bool:
        sw = self.config.clash_auto_switch
        if not sw.enabled or not sw.policy_group:
            return False
        if outcome.kind == "rate_limited":
            return False
        if outcome.kind == "unreachable":
            return True
        return not self.is_outcome_passing(outcome)

    def select_candidates(
        self,
        proxies_payload: dict[str, Any],
        group_name: str,
        current_node: str,
    ) -> list[str]:
        proxies = proxies_payload.get("proxies")
        if not isinstance(proxies, dict):
            return []
        group_info = proxies.get(group_name)
        if not isinstance(group_info, dict):
            return []
        all_names = group_info.get("all")
        if not isinstance(all_names, list):
            return []

        sw = self.config.clash_auto_switch
        wl = _compile_pattern(sw.whitelist_pattern)
        bl = _compile_pattern(sw.blacklist_pattern)

        now = self.clock()
        with self._lock:
            self._prune_dirty_locked(now)
            dirty_names = set(self._dirty_pool.keys())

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
                ptype = str(info.get("type") or "")
                if ptype in NON_LEAF_PROXY_TYPES:
                    continue
                delay = _latest_delay(info)
                if delay is not None and delay <= 0:
                    # Explicitly timed out in Clash delay test
                    continue
                rank = delay if delay is not None else 999999
            else:
                rank = 999999
            scored.append((rank, idx, name))

        scored.sort(key=lambda item: (item[0], item[1]))
        return [item[2] for item in scored]

    def optimize(
        self,
        *,
        manual: bool = False,
        initial_outcome: ProbeOutcome | None = None,
    ) -> OptimizeResult:
        """Run one pure-IP optimization round with all 4 guardrails."""
        sw = self.config.clash_auto_switch
        if not sw.policy_group:
            return OptimizeResult(ok=False, status="skipped", message="未配置 Clash 策略组")

        if not manual:
            if not sw.enabled:
                return OptimizeResult(ok=False, status="skipped", message="自动优选未开启")
            if self.in_manual_grace():
                return OptimizeResult(ok=False, status="skipped", message="手动切换宽限期内，跳过自动优选")
            if self.in_global_cooldown():
                return OptimizeResult(ok=False, status="skipped", message="全局冷却期内，跳过自动优选")

        if not self._run_lock.acquire(blocking=False):
            return OptimizeResult(ok=False, status="skipped", message="优选任务正在执行中")

        with self._lock:
            self._is_optimizing = True

        try:
            return self._execute_round(manual=manual, initial_outcome=initial_outcome)
        finally:
            with self._lock:
                self._is_optimizing = False
            if self._on_watcher_sync is not None:
                try:
                    self._on_watcher_sync()
                except Exception:
                    pass
            self._run_lock.release()

    def _execute_round(
        self,
        *,
        manual: bool,
        initial_outcome: ProbeOutcome | None,
    ) -> OptimizeResult:
        cfg = self.config
        sw = cfg.clash_auto_switch
        group = sw.policy_group

        try:
            proxies_payload = self._fetcher(cfg.clash_controller, cfg.clash_secret, 3.0)
        except Exception as exc:
            res = OptimizeResult(ok=False, status="error", message=f"无法读取 Clash /proxies：{exc}")
            self._record_result(res)
            return res

        proxies = proxies_payload.get("proxies") or {}
        group_info = proxies.get(group) if isinstance(proxies, dict) else None
        if not isinstance(group_info, dict):
            res = OptimizeResult(ok=False, status="error", message=f"策略组不存在：{group}")
            self._record_result(res)
            return res

        original_node = str(group_info.get("now") or "")
        best_node = original_node
        best_outcome: ProbeOutcome | None = None
        if initial_outcome is not None and initial_outcome.kind == "ok" and initial_outcome.reading:
            best_outcome = initial_outcome
            if not self.is_outcome_passing(initial_outcome) and original_node:
                self.mark_dirty(
                    original_node,
                    f"score={initial_outcome.reading.fraud_score}",
                    initial_outcome.reading.fraud_score,
                )
        elif initial_outcome is not None and initial_outcome.kind == "unreachable" and original_node:
            self.mark_dirty(original_node, initial_outcome.error or "unreachable", None)

        candidates = self.select_candidates(proxies_payload, group, original_node)
        if not candidates:
            res = OptimizeResult(
                ok=False,
                status="no_candidates",
                final_node=original_node,
                final_score=best_outcome.reading.fraud_score if best_outcome and best_outcome.reading else None,
                message="无可用候选节点（可能均在冷却池或被黑白名单过滤）",
            )
            self._record_result(res)
            return res

        if not manual:
            with self._lock:
                self._last_auto_run_at = self.clock()

        max_probes = sw.max_probes_per_round
        details: list[dict[str, Any]] = []
        probed = 0
        current_selected = original_node

        for node in candidates[:max_probes]:
            try:
                self._selector(cfg.clash_controller, group, node, cfg.clash_secret, 3.0)
                current_selected = node
            except Exception as exc:
                details.append({"node": node, "status": "select_failed", "error": str(exc)})
                continue

            if sw.probe_delay_seconds > 0:
                self.sleeper(sw.probe_delay_seconds)

            outcome = self._probe_clash_fn()
            probed += 1

            if outcome.kind == "rate_limited":
                details.append({"node": node, "status": "rate_limited", "error": outcome.error})
                msg = f"Clash 优选遇限流（429/拦截）已熔断中止，当前保留 {current_selected}"
                res = OptimizeResult(
                    ok=False,
                    status="rate_limited",
                    final_node=current_selected,
                    final_score=best_outcome.reading.fraud_score if best_outcome and best_outcome.reading else None,
                    final_outcome=outcome,
                    probed_count=probed,
                    message=msg,
                    details=details,
                )
                self._finish_round(res, send_notice=True)
                return res

            if outcome.kind == "ok" and outcome.reading is not None:
                sc = outcome.reading.fraud_score
                details.append(
                    {
                        "node": node,
                        "status": "ok",
                        "score": sc,
                        "is_residential": outcome.reading.is_residential,
                    }
                )
                if self.is_outcome_passing(outcome):
                    msg = f"Clash 已优选切换至 {node}（风险分 {sc}）"
                    res = OptimizeResult(
                        ok=True,
                        status="hit",
                        final_node=node,
                        final_score=sc,
                        final_outcome=outcome,
                        probed_count=probed,
                        message=msg,
                        details=details,
                    )
                    self._finish_round(res, send_notice=True)
                    return res

                reason = f"score={sc}" if sc > sw.score_threshold else "non_residential"
                self.mark_dirty(node, reason, sc)
                if (
                    best_outcome is None
                    or best_outcome.reading is None
                    or sc < best_outcome.reading.fraud_score
                ):
                    best_node = node
                    best_outcome = outcome
            else:
                details.append({"node": node, "status": "unreachable", "error": outcome.error})
                self.mark_dirty(node, outcome.error or "unreachable", None)

        # Exhausted round without a passing node -> rollback to lowest-score reachable node
        if best_node and best_node != current_selected:
            try:
                self._selector(cfg.clash_controller, group, best_node, cfg.clash_secret, 3.0)
                current_selected = best_node
            except Exception:
                pass

        best_score = best_outcome.reading.fraud_score if best_outcome and best_outcome.reading else None
        score_str = f"风险分 {best_score}" if best_score is not None else "暂无有效分数"
        msg = f"Clash 试探 {probed} 个节点均未达标，已回滚至最优节点 {current_selected}（{score_str}）"
        res = OptimizeResult(
            ok=False,
            status="rollback",
            final_node=current_selected,
            final_score=best_score,
            final_outcome=best_outcome,
            probed_count=probed,
            message=msg,
            details=details,
        )
        self._finish_round(res, send_notice=True)
        return res

    def _record_result(self, res: OptimizeResult) -> None:
        with self._lock:
            self._last_result = res.to_dict()

    def _finish_round(self, res: OptimizeResult, *, send_notice: bool) -> None:
        self._record_result(res)
        if self._on_state_changed is not None:
            try:
                self._on_state_changed(res.final_node, res.final_outcome)
            except Exception:
                pass
        if send_notice:
            self._seq += 1
            notice_id = f"ippure-clash-opt-{int(self.wall_clock())}-{self._seq}"
            title = res.message[:120]
            md = f"- 结果：{res.message}\n- 本轮试探：{res.probed_count} 个节点"
            try:
                self.notice_client.notify(notice_id=notice_id, title=title, markdown=md)
            except Exception:
                pass
