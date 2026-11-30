"""Clash External Controller watcher with 2-second debounce and suppression."""

from __future__ import annotations

import json
import threading
import urllib.request
from typing import Any, Callable

FAILURE_BACKOFF_STEPS = (2.0, 5.0, 10.0, 30.0)
SELECTABLE_GROUP_TYPES = {"Selector", "URLTest", "Fallback", "LoadBalance"}


def fetch_clash_proxies(
    controller_url: str,
    secret: str = "",
    timeout_sec: float = 2.5,
) -> dict[str, Any]:
    """GET <controller_url>/proxies directly on loopback (never via system proxy)."""
    url = f"{controller_url.rstrip('/')}/proxies"
    headers = {"Accept": "application/json"}
    if secret:
        headers["Authorization"] = f"Bearer {secret}"
    req = urllib.request.Request(url, headers=headers, method="GET")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(req, timeout=timeout_sec) as resp:
        raw = resp.read(2 * 1024 * 1024).decode("utf-8", errors="replace")
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError("Clash /proxies payload is not a JSON object")
    return data


def list_policy_groups(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """Return selectable Clash policy groups from GET /proxies response."""
    proxies = payload.get("proxies")
    if not isinstance(proxies, dict):
        return []
    groups: list[dict[str, Any]] = []
    for name, info in proxies.items():
        if not isinstance(info, dict):
            continue
        gtype = str(info.get("type") or "")
        all_nodes = info.get("all")
        if gtype in SELECTABLE_GROUP_TYPES and isinstance(all_nodes, list):
            groups.append(
                {
                    "name": str(name),
                    "type": gtype,
                    "now": str(info.get("now") or ""),
                    "count": len(all_nodes),
                }
            )
    groups.sort(key=lambda g: (0 if g["type"] == "Selector" else 1, g["name"]))
    return groups


def extract_group_selections(payload: dict[str, Any]) -> dict[str, str]:
    """Extract {group_name: now_node} from Clash GET /proxies response."""
    proxies = payload.get("proxies")
    if not isinstance(proxies, dict):
        return {}
    selections: dict[str, str] = {}
    for name, info in proxies.items():
        if isinstance(info, dict):
            now = info.get("now")
            if isinstance(now, str) and now:
                selections[str(name)] = now
    return selections


class ClashWatcher:
    """Polls Clash /proxies on loopback and debounces node switches."""

    def __init__(
        self,
        controller_url: str,
        on_switch: Callable[[dict[str, tuple[str, str]]], None],
        secret: str = "",
        poll_interval_sec: float = 1.2,
        debounce_sec: float = 2.0,
        timeout_sec: float = 2.0,
        fetcher: Callable[[str, str, float], dict[str, Any]] | None = None,
        is_suppressed: Callable[[], bool] | None = None,
    ) -> None:
        self.controller_url = controller_url.rstrip("/")
        self.on_switch = on_switch
        self.secret = secret
        self.poll_interval_sec = max(0.2, float(poll_interval_sec))
        self.debounce_sec = max(0.0, float(debounce_sec))
        self.timeout_sec = timeout_sec
        self._fetcher = fetcher or fetch_clash_proxies
        self._is_suppressed = is_suppressed

        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._debounce_timer: threading.Timer | None = None
        self._last_selections: dict[str, str] | None = None
        self._pending_changes: dict[str, tuple[str, str]] = {}
        self._failure_count = 0

    def update_controller(self, controller_url: str, secret: str, debounce_sec: float) -> None:
        with self._lock:
            self.controller_url = controller_url.rstrip("/")
            self.secret = secret
            self.debounce_sec = max(0.0, float(debounce_sec))

    def sync_baseline(self, selections: dict[str, str] | None = None) -> None:
        """Reset baseline selections (e.g. after auto-switch finishes) to avoid self-triggering."""
        with self._lock:
            if selections is not None:
                self._last_selections = dict(selections)
            else:
                self._last_selections = None
            self._pending_changes.clear()
            if self._debounce_timer is not None:
                self._debounce_timer.cancel()
                self._debounce_timer = None

    def poll_once(self) -> bool:
        """Perform one poll cycle. Returns True if controller responded cleanly."""
        if self._is_suppressed is not None and self._is_suppressed():
            return True

        try:
            payload = self._fetcher(self.controller_url, self.secret, self.timeout_sec)
            selections = extract_group_selections(payload)
        except Exception:
            with self._lock:
                self._failure_count += 1
            return False

        changes: dict[str, tuple[str, str]] = {}
        with self._lock:
            self._failure_count = 0
            if self._is_suppressed is not None and self._is_suppressed():
                self._last_selections = selections
                return True

            if self._last_selections is None:
                self._last_selections = selections
                return True

            prev = self._last_selections
            all_keys = set(prev.keys()) | set(selections.keys())
            for key in all_keys:
                old_val = prev.get(key, "")
                new_val = selections.get(key, "")
                if old_val != new_val and new_val:
                    changes[key] = (old_val, new_val)

            self._last_selections = selections
            if changes:
                self._pending_changes.update(changes)
                self._schedule_debounced_fire_locked()

        return True

    def _schedule_debounced_fire_locked(self) -> None:
        if self._debounce_timer is not None:
            self._debounce_timer.cancel()
        if self.debounce_sec <= 0:
            pending = dict(self._pending_changes)
            self._pending_changes.clear()
            self._debounce_timer = None
            threading.Thread(target=self._safe_invoke, args=(pending,), daemon=True).start()
            return
        timer = threading.Timer(self.debounce_sec, self._fire_debounced)
        timer.daemon = True
        self._debounce_timer = timer
        timer.start()

    def _fire_debounced(self) -> None:
        with self._lock:
            pending = dict(self._pending_changes)
            self._pending_changes.clear()
            self._debounce_timer = None
        if self._is_suppressed is not None and self._is_suppressed():
            return
        if pending and not self._stop_event.is_set():
            self._safe_invoke(pending)

    def _safe_invoke(self, changes: dict[str, tuple[str, str]]) -> None:
        try:
            self.on_switch(changes)
        except Exception:
            pass

    def next_sleep_sec(self) -> float:
        with self._lock:
            if self._failure_count <= 0:
                return self.poll_interval_sec
            idx = min(self._failure_count - 1, len(FAILURE_BACKOFF_STEPS) - 1)
            return FAILURE_BACKOFF_STEPS[idx]

    def _run_loop(self) -> None:
        while not self._stop_event.is_set():
            self.poll_once()
            self._stop_event.wait(self.next_sleep_sec())

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._run_loop, name="clash-watcher", daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        with self._lock:
            if self._debounce_timer is not None:
                self._debounce_timer.cancel()
                self._debounce_timer = None
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None
