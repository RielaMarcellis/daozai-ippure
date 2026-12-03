"""Clash auto-switch pure IP engine with hysteresis, daily quota, dual-channel probing & log."""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any, Callable

from .clash_policy import (
    NON_LEAF_PROXY_TYPES,
    DailySwitchQuota,
    DirtyNodeEntry,
    OptimizeResult,
    SaturationBackoffState,
    filter_and_rank_candidates,
    is_outcome_passing_target,
    put_clash_proxy_selection,
    resolve_channel_mode,
    should_fallback_on_unreachable,
    should_trigger_auto_hysteresis,
)
from .clash_watcher import fetch_clash_proxies
from .config import AppConfig, default_user_config_path
from .notice_client import DaozaiNoticeClient
from .probes import ProbeOutcome, probe_proxy
from .switch_history import SwitchHistoryStore

__all__ = [
    "ClashAutoSwitcher",
    "DirtyNodeEntry",
    "NON_LEAF_PROXY_TYPES",
    "OptimizeResult",
    "put_clash_proxy_selection",
]


class ClashAutoSwitcher:
    """Clash pure-IP optimizer with hysteresis, daily cap, backoff, dual-channel probing & log."""

    def __init__(
        self,
        config: AppConfig,
        probe_clash_fn: Callable[[], ProbeOutcome],
        notice_client: DaozaiNoticeClient,
        *,
        probe_proxy_fn: Callable[[str], ProbeOutcome] | None = None,
        history_store: SwitchHistoryStore | None = None,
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
        self._probe_proxy_fn = probe_proxy_fn or self._default_probe_proxy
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
        self._backoff = SaturationBackoffState()
        self._daily_quota = DailySwitchQuota()
        self._channel_mode, self._channel_fallback_reason = resolve_channel_mode(
            config.clash_auto_switch, None
        )
        if history_store is not None:
            self.history_store = history_store
        else:
            base_dir = (
                config.config_path.parent
                if config.config_path is not None
                else default_user_config_path().parent
            )
            self.history_store = SwitchHistoryStore(
                Path(base_dir) / "switch_history.jsonl", wall_clock=wall_clock
            )
        self._daily_quota.hydrate_from_history(self.history_store.recent(limit=100), wall_clock())

    def _default_probe_proxy(self, proxy_url: str) -> ProbeOutcome:
        return probe_proxy(
            self.config.ippure_url, proxy_url, timeout_sec=self.config.probe_timeout_sec
        )

    def _log_event(self, event: str, **kwargs: Any) -> None:
        sec = (self.config.clash_secret or "").strip()
        self.history_store.append(event, secrets=(sec,) if sec else (), **kwargs)

    @property
    def is_optimizing(self) -> bool:
        with self._lock:
            return self._is_optimizing

    def reset_saturation_backoff(self, reason: str) -> bool:
        with self._lock:
            cleared = self._backoff.reset()
            mode = self._channel_mode
        if cleared:
            self._log_event("backoff_reset", channel_mode=mode, reason=reason)
        return cleared

    def update_config(self, config: AppConfig) -> None:
        with self._lock:
            self.config = config
            self._channel_mode, self._channel_fallback_reason = resolve_channel_mode(
                config.clash_auto_switch, None
            )
        self.reset_saturation_backoff("config_updated")

    def record_manual_switch(self) -> None:
        """Start manual-switch grace period and reset saturation backoff."""
        with self._lock:
            grace_sec = self.config.clash_auto_switch.manual_grace_minutes * 60.0
            if grace_sec > 0:
                self._manual_grace_until = self.clock() + grace_sec
        self.reset_saturation_backoff("manual_switch")

    def in_manual_grace(self) -> bool:
        with self._lock:
            return self._manual_grace_until is not None and self.clock() < self._manual_grace_until

    def in_global_cooldown(self) -> bool:
        with self._lock:
            if self._last_auto_run_at is None:
                return False
            return (self.clock() - self._last_auto_run_at) < (
                self.config.clash_auto_switch.global_cooldown_minutes * 60.0
            )

    def in_saturation_backoff(self) -> bool:
        with self._lock:
            return self._backoff.is_active(self.clock())

    def is_daily_quota_exhausted(self) -> bool:
        with self._lock:
            return self._daily_quota.is_exhausted(
                self.wall_clock(), self.config.clash_auto_switch.max_auto_switches_per_day
            )

    def _prune_dirty_locked(self, now: float) -> None:
        for k in [k for k, v in self._dirty_pool.items() if now >= v.expires_at]:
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
                node=node, reason=reason, score=score, marked_at=now, expires_at=now + ttl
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

    def get_history(self, limit: int = 50) -> list[dict[str, Any]]:
        return self.history_store.recent(limit=limit)

    def get_status(self) -> dict[str, Any]:
        now = self.clock()
        now_wall = self.wall_clock()
        with self._lock:
            self._prune_dirty_locked(now)
            sw = self.config.clash_auto_switch
            cd_rem = (
                max(0, int(round(sw.global_cooldown_minutes * 60.0 - (now - self._last_auto_run_at))))
                if self._last_auto_run_at is not None
                else 0
            )
            grace_rem = (
                max(0, int(round(self._manual_grace_until - now)))
                if self._manual_grace_until is not None
                else 0
            )
            return {
                "enabled": sw.enabled,
                "policy_group": sw.policy_group,
                "probe_policy_group": sw.probe_policy_group,
                "channel_mode": self._channel_mode,
                "channel_fallback_reason": self._channel_fallback_reason,
                "trigger_threshold": sw.trigger_threshold,
                "target_threshold": sw.target_threshold,
                "max_auto_switches_per_day": sw.max_auto_switches_per_day,
                "daily_auto_switches_used": self._daily_quota.today_count(now_wall),
                "is_optimizing": self._is_optimizing,
                "global_cooldown_remaining_sec": cd_rem,
                "manual_grace_remaining_sec": grace_rem,
                "saturation_backoff_step": self._backoff.step,
                "saturation_backoff_remaining_sec": self._backoff.remaining_sec(now),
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
        return is_outcome_passing_target(outcome, self.config.clash_auto_switch)

    def should_trigger_auto(self, outcome: ProbeOutcome) -> bool:
        return should_trigger_auto_hysteresis(outcome, self.config.clash_auto_switch)

    def select_candidates(
        self, proxies_payload: dict[str, Any], group_name: str, current_node: str
    ) -> list[str]:
        now = self.clock()
        with self._lock:
            self._prune_dirty_locked(now)
            dirty_names = set(self._dirty_pool.keys())
        return filter_and_rank_candidates(
            proxies_payload, group_name, current_node, self.config.clash_auto_switch, dirty_names
        )

    def _confirm_group_selection(self, group_name: str, expected_node: str) -> bool:
        cfg = self.config
        for attempt in range(3):
            try:
                payload = self._fetcher(cfg.clash_controller, cfg.clash_secret, 3.0)
                proxies = payload.get("proxies")
                if isinstance(proxies, dict):
                    ginfo = proxies.get(group_name)
                    if isinstance(ginfo, dict) and str(ginfo.get("now") or "") == expected_node:
                        return True
            except Exception:
                pass
            if attempt < 2:
                self.sleeper(0.15)
        return False

    def optimize(
        self, *, manual: bool = False, initial_outcome: ProbeOutcome | None = None
    ) -> OptimizeResult:
        """Run one pure-IP optimization round with hysteresis, daily cap, backoff & dual-channel."""
        sw = self.config.clash_auto_switch
        if not sw.policy_group:
            return OptimizeResult(ok=False, status="skipped", message="未配置 Clash 策略组")

        is_unreachable = initial_outcome is not None and initial_outcome.kind == "unreachable"
        if manual:
            self.reset_saturation_backoff("manual_optimize")
        else:
            if not sw.enabled:
                return OptimizeResult(ok=False, status="skipped", message="自动优选未开启")
            if is_unreachable:
                self.reset_saturation_backoff("target_unreachable")
            elif self.is_daily_quota_exhausted():
                used = self._daily_quota.today_count(self.wall_clock())
                msg = f"今日自动切换已达上限（{used}/{sw.max_auto_switches_per_day} 次），跳过自动优选"
                return OptimizeResult(ok=False, status="skipped", message=msg)
            if self.in_manual_grace():
                return OptimizeResult(ok=False, status="skipped", message="手动切换宽限期内，跳过自动优选")
            if self.in_saturation_backoff():
                return OptimizeResult(ok=False, status="skipped", message="饱和退避期内，跳过自动优选")
            if not is_unreachable and self.in_global_cooldown():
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

    def _enter_saturation_backoff(self, mode: str, node: str, score: int | None, reason: str) -> int:
        with self._lock:
            minutes = self._backoff.enter(self.clock(), self.wall_clock())
        self._log_event(
            "backoff_entered",
            channel_mode=mode,
            from_node=node,
            to_node=node,
            from_score=score,
            to_score=score,
            reason=reason,
            backoff_minutes=minutes,
        )
        return minutes

    def _execute_round(
        self, *, manual: bool, initial_outcome: ProbeOutcome | None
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

        mode, fallback_reason = resolve_channel_mode(sw, proxies_payload)
        with self._lock:
            self._channel_mode = mode
            self._channel_fallback_reason = fallback_reason
        is_dual = mode == "dual"
        probe_group = sw.probe_policy_group if is_dual else group

        original_node = str(group_info.get("now") or "")
        orig_score = (
            initial_outcome.reading.fraud_score
            if initial_outcome and initial_outcome.kind == "ok" and initial_outcome.reading
            else None
        )
        self._log_event(
            "optimize_trigger",
            channel_mode=mode,
            from_node=original_node,
            from_score=orig_score,
            reason="manual" if manual else (initial_outcome.kind if initial_outcome else "auto"),
        )

        if initial_outcome is not None and initial_outcome.kind == "ok" and initial_outcome.reading:
            if not self.is_outcome_passing(initial_outcome) and original_node:
                self.mark_dirty(original_node, f"score={orig_score}", orig_score)
        elif initial_outcome is not None and initial_outcome.kind == "unreachable" and original_node:
            self.mark_dirty(original_node, initial_outcome.error or "unreachable", None)

        candidates = self.select_candidates(proxies_payload, probe_group, original_node)
        if not candidates:
            res = OptimizeResult(
                ok=False, status="no_candidates", final_node=original_node, final_score=orig_score,
                channel_mode=mode, message="无可用候选节点（可能均在冷却池或被黑白名单过滤）",
            )
            self._log_event(
                "stay_put", channel_mode=mode, from_node=original_node, to_node=original_node,
                from_score=orig_score, to_score=orig_score, reason="no_candidates", probed_count=0,
            )
            if not manual:
                self._enter_saturation_backoff(mode, original_node, orig_score, "no_candidates")
            self._record_result(res)
            return res

        if not manual:
            with self._lock:
                self._last_auto_run_at = self.clock()

        details: list[dict[str, Any]] = []
        probed = 0
        current_selected = original_node
        best_cand_node = ""
        best_cand_outcome: ProbeOutcome | None = None

        for node in candidates[: sw.max_probes_per_round]:
            try:
                self._selector(cfg.clash_controller, probe_group, node, cfg.clash_secret, 3.0)
                if not is_dual:
                    current_selected = node
            except Exception as exc:
                details.append({"node": node, "status": "select_failed", "error": str(exc)})
                continue

            if is_dual and not self._confirm_group_selection(probe_group, node):
                details.append({"node": node, "status": "confirm_failed"})
                continue

            if sw.probe_delay_seconds > 0:
                self.sleeper(sw.probe_delay_seconds)

            outcome = self._probe_proxy_fn(sw.probe_proxy_url) if is_dual else self._probe_clash_fn()
            probed += 1

            if outcome.kind == "rate_limited":
                details.append({"node": node, "status": "rate_limited", "error": outcome.error})
                final_n = original_node if is_dual else current_selected
                res = OptimizeResult(
                    ok=False, status="rate_limited", final_node=final_n, final_score=orig_score,
                    final_outcome=outcome, probed_count=probed, channel_mode=mode,
                    message=f"Clash 优选遇限流（429/拦截）已熔断中止，当前保留 {final_n}", details=details,
                )
                self._log_event(
                    "rate_limited", channel_mode=mode, from_node=original_node, to_node=final_n,
                    from_score=orig_score, reason=outcome.error or "rate_limited", probed_count=probed,
                )
                self._finish_round(res, send_notice=True)
                return res

            if outcome.kind == "ok" and outcome.reading is not None:
                sc = outcome.reading.fraud_score
                details.append({"node": node, "status": "ok", "score": sc, "is_residential": outcome.reading.is_residential})
                if self.is_outcome_passing(outcome):
                    if is_dual:
                        self._selector(cfg.clash_controller, group, node, cfg.clash_secret, 3.0)
                    self.reset_saturation_backoff("target_hit")
                    is_unreach = initial_outcome is not None and initial_outcome.kind == "unreachable"
                    if not manual and not is_unreach:
                        with self._lock:
                            self._daily_quota.record_switch(self.wall_clock())
                    if manual:
                        reason_tag = f"manual_hit<={sw.target_threshold}"
                    elif is_unreach:
                        reason_tag = f"unreachable_hit<={sw.target_threshold}"
                    else:
                        reason_tag = f"hit_target<={sw.target_threshold}"
                    res = OptimizeResult(
                        ok=True, status="hit", final_node=node, final_score=sc,
                        final_outcome=outcome, probed_count=probed, channel_mode=mode,
                        message=f"Clash 已优选切换至 {node}（风险分 {sc}）", details=details,
                    )
                    self._log_event(
                        "switch_applied", channel_mode=mode, from_node=original_node, to_node=node,
                        from_score=orig_score, to_score=sc, reason=reason_tag, probed_count=probed,
                    )
                    self._finish_round(res, send_notice=True)
                    return res

                self.mark_dirty(node, f"score={sc}" if sc > sw.target_threshold else "non_residential", sc)
                if best_cand_outcome is None or best_cand_outcome.reading is None or sc < best_cand_outcome.reading.fraud_score:
                    best_cand_node, best_cand_outcome = node, outcome
            else:
                details.append({"node": node, "status": "unreachable", "error": outcome.error})
                self.mark_dirty(node, outcome.error or "unreachable", None)

        return self._conclude_no_target_hit(
            manual=manual, is_dual=is_dual, mode=mode, group=group, original_node=original_node,
            orig_score=orig_score, initial_outcome=initial_outcome, current_selected=current_selected,
            best_cand_node=best_cand_node, best_cand_outcome=best_cand_outcome, probed=probed, details=details,
        )

    def _conclude_no_target_hit(
        self, *, manual: bool, is_dual: bool, mode: str, group: str, original_node: str,
        orig_score: int | None, initial_outcome: ProbeOutcome | None, current_selected: str,
        best_cand_node: str, best_cand_outcome: ProbeOutcome | None, probed: int, details: list[dict[str, Any]],
    ) -> OptimizeResult:
        cfg = self.config
        sw = cfg.clash_auto_switch
        cand_score = best_cand_outcome.reading.fraud_score if best_cand_outcome and best_cand_outcome.reading else None
        self._log_event(
            "probe_summary", channel_mode=mode, from_node=original_node,
            to_node=best_cand_node or original_node, from_score=orig_score,
            to_score=cand_score if cand_score is not None else orig_score,
            reason=f"probed={probed}, no_node<={sw.target_threshold}", probed_count=probed,
        )

        # Strict conservative policy: only fallback to non-target node when original is unreachable
        if best_cand_node and should_fallback_on_unreachable(initial_outcome, best_cand_outcome, sw):
            if is_dual or best_cand_node != current_selected:
                try:
                    self._selector(cfg.clash_controller, group, best_cand_node, cfg.clash_secret, 3.0)
                    current_selected = best_cand_node
                except Exception:
                    pass
            else:
                current_selected = best_cand_node
            score_str = f"风险分 {cand_score}" if cand_score is not None else "暂无有效分数"
            res = OptimizeResult(
                ok=False, status="rollback", final_node=current_selected, final_score=cand_score,
                final_outcome=best_cand_outcome, probed_count=probed, channel_mode=mode,
                message=f"原节点不可达，试探 {probed} 个节点均未达标，已保底切换至 {current_selected}（{score_str}）", details=details,
            )
            self._log_event(
                "switch_applied", channel_mode=mode, from_node=original_node, to_node=current_selected,
                from_score=orig_score, to_score=cand_score, reason="unreachable_fallback", probed_count=probed,
            )
            self._finish_round(res, send_notice=True)
            return res

        # Otherwise stay put on original node (0 production switch in dual mode; rollback in single)
        if not is_dual and original_node and current_selected != original_node:
            try:
                self._selector(cfg.clash_controller, group, original_node, cfg.clash_secret, 3.0)
                current_selected = original_node
            except Exception:
                pass
        final_node = original_node if is_dual else current_selected
        score_str = f"风险分 {orig_score}" if orig_score is not None else "暂无有效分数"
        stay_reason = f"no_node<={sw.target_threshold}"
        if sw.require_residential and cand_score is not None and cand_score <= sw.target_threshold:
            stay_reason = "non_residential_only"
        res = OptimizeResult(
            ok=False, status="rollback", final_node=final_node, final_score=orig_score,
            final_outcome=initial_outcome, probed_count=probed, channel_mode=mode,
            message=f"Clash 试探 {probed} 个节点未发现 <={sw.target_threshold} 干净节点，维持原节点 {final_node}（{score_str}）",
            details=details,
        )
        self._log_event(
            "stay_put", channel_mode=mode, from_node=original_node, to_node=final_node,
            from_score=orig_score, to_score=orig_score, reason=stay_reason, probed_count=probed,
        )
        if not manual:
            self._enter_saturation_backoff(mode, final_node, orig_score, "pool_saturated")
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
            md = f"- 结果：{res.message}\n- 本轮试探：{res.probed_count} 个节点（{res.channel_mode}）"
            try:
                self.notice_client.notify(notice_id=notice_id, title=res.message[:120], markdown=md)
            except Exception:
                pass
