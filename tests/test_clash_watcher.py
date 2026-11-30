"""Unit tests for Clash /proxies watcher and 2-second debounce."""

from __future__ import annotations

import threading
import time

from daozai_ippure.clash_watcher import ClashWatcher, extract_group_selections


def test_extract_group_selections():
    payload = {
        "proxies": {
            "Proxy": {"type": "Selector", "now": "JP-01"},
            "Auto": {"type": "URLTest", "now": "SG-02"},
            "DIRECT": {"type": "Direct"},
        }
    }
    assert extract_group_selections(payload) == {"Proxy": "JP-01", "Auto": "SG-02"}


def test_clash_watcher_debounces_rapid_switches():
    states = [
        {"proxies": {"Proxy": {"now": "JP-01"}}},
        {"proxies": {"Proxy": {"now": "JP-02"}}},
        {"proxies": {"Proxy": {"now": "US-01"}}},
        {"proxies": {"Proxy": {"now": "SG-03"}}},
    ]
    idx = [0]
    fired: list[dict[str, tuple[str, str]]] = []
    event = threading.Event()

    def fetcher(_url: str, _secret: str, _timeout: float):
        val = states[min(idx[0], len(states) - 1)]
        idx[0] += 1
        return val

    def on_switch(changes: dict[str, tuple[str, str]]):
        fired.append(changes)
        event.set()

    # Use 0.18s debounce for fast deterministic test while verifying full debounce behavior
    watcher = ClashWatcher(
        controller_url="http://127.0.0.1:9097",
        on_switch=on_switch,
        debounce_sec=0.18,
        fetcher=fetcher,
    )

    # First poll establishes baseline -> no trigger
    assert watcher.poll_once() is True
    assert fired == []

    # Three rapid node switches within debounce window -> collapse into 1 callback
    assert watcher.poll_once() is True
    time.sleep(0.05)
    assert watcher.poll_once() is True
    time.sleep(0.05)
    assert watcher.poll_once() is True

    assert event.wait(timeout=1.0)
    time.sleep(0.05)
    assert len(fired) == 1
    assert fired[0]["Proxy"][1] == "SG-03"
    watcher.stop()


def test_clash_watcher_silent_backoff_on_failure():
    def failing_fetcher(_url: str, _secret: str, _timeout: float):
        raise ConnectionRefusedError("controller down")

    watcher = ClashWatcher(
        controller_url="http://127.0.0.1:9097",
        on_switch=lambda _c: None,
        poll_interval_sec=1.2,
        fetcher=failing_fetcher,
    )
    assert watcher.next_sleep_sec() == 1.2
    assert watcher.poll_once() is False
    assert watcher.next_sleep_sec() == 2.0
    assert watcher.poll_once() is False
    assert watcher.next_sleep_sec() == 5.0
    assert watcher.poll_once() is False
    assert watcher.next_sleep_sec() == 10.0
    assert watcher.poll_once() is False
    assert watcher.next_sleep_sec() == 30.0
    watcher.stop()
