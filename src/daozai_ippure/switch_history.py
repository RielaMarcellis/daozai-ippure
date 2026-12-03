"""Thread-safe JSONL audit log for Clash auto-switch events with privacy redaction."""

from __future__ import annotations

import json
import os
import re
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

DEFAULT_MAX_HISTORY_ENTRIES = 500
MAX_REASON_CHARS = 180

_URL_RE = re.compile(r"https?://[^\s'\"<>]+", re.IGNORECASE)
_IPV4_RE = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
_MASKED_IPV4_RE = re.compile(r"\b\d{1,3}\.\*\.\*\.\d{1,3}\b")
_IPV6_RE = re.compile(r"\b(?:[0-9a-fA-F]{0,4}:){2,7}[0-9a-fA-F]{0,4}\b")
_BEARER_RE = re.compile(r"(?i)(bearer\s+|token=|secret=|key=)[^\s&,'\"]+")


def sanitize_log_text(
    text: str,
    *,
    secrets: tuple[str, ...] = (),
    max_len: int = MAX_REASON_CHARS,
) -> str:
    """Strip secrets, subscription URLs, and IP addresses (raw or masked) from log text."""
    cleaned = str(text or "").strip()
    if not cleaned:
        return ""
    for sec in secrets:
        s = (sec or "").strip()
        if s and len(s) >= 2:
            cleaned = cleaned.replace(s, "[REDACTED]")
    cleaned = _BEARER_RE.sub(r"\1[REDACTED]", cleaned)
    cleaned = _URL_RE.sub("[URL_REDACTED]", cleaned)
    cleaned = _MASKED_IPV4_RE.sub("[IP_REDACTED]", cleaned)
    cleaned = _IPV4_RE.sub("[IP_REDACTED]", cleaned)
    cleaned = _IPV6_RE.sub(
        lambda m: "[IP_REDACTED]" if ":" in m.group(0) and len(m.group(0)) >= 6 else m.group(0),
        cleaned,
    )
    cleaned = " ".join(cleaned.split())
    if len(cleaned) > max_len:
        return cleaned[: max_len - 1] + "…"
    return cleaned


def _format_local_ts(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M:%S")


class SwitchHistoryStore:
    """Append-only JSONL history store with atomic compaction at max_entries."""

    def __init__(
        self,
        path: Path,
        *,
        max_entries: int = DEFAULT_MAX_HISTORY_ENTRIES,
        wall_clock: Callable[[], float] = time.time,
    ) -> None:
        self.path = Path(path)
        self.max_entries = max(10, int(max_entries))
        self.wall_clock = wall_clock
        self._lock = threading.Lock()
        self._line_count: int | None = None

    def _count_lines_locked(self) -> int:
        if not self.path.exists():
            return 0
        try:
            with self.path.open("r", encoding="utf-8", errors="replace") as fh:
                return sum(1 for line in fh if line.strip())
        except OSError:
            return 0

    def _compact_locked(self) -> None:
        if not self.path.exists():
            self._line_count = 0
            return
        try:
            with self.path.open("r", encoding="utf-8", errors="replace") as fh:
                lines = [ln.strip() for ln in fh if ln.strip()]
        except OSError:
            return
        kept = lines[-self.max_entries :]
        tmp = self.path.with_suffix(".jsonl.tmp")
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp.write_text("\n".join(kept) + ("\n" if kept else ""), encoding="utf-8")
            os.replace(tmp, self.path)
            self._line_count = len(kept)
        except OSError:
            try:
                if tmp.exists():
                    tmp.unlink()
            except OSError:
                pass

    def append(
        self,
        event: str,
        *,
        channel_mode: str = "",
        from_node: str = "",
        to_node: str = "",
        from_score: int | None = None,
        to_score: int | None = None,
        reason: str = "",
        probed_count: int | None = None,
        backoff_minutes: int | None = None,
        secrets: tuple[str, ...] = (),
        ts: float | None = None,
    ) -> dict[str, Any]:
        """Append one sanitized event record to switch_history.jsonl."""
        now_ts = self.wall_clock() if ts is None else float(ts)
        entry: dict[str, Any] = {
            "ts": int(now_ts),
            "time_local": _format_local_ts(now_ts),
            "event": sanitize_log_text(event, secrets=secrets, max_len=48),
            "channel_mode": sanitize_log_text(channel_mode, secrets=secrets, max_len=32),
            "from_node": sanitize_log_text(from_node, secrets=secrets, max_len=96),
            "to_node": sanitize_log_text(to_node, secrets=secrets, max_len=96),
            "from_score": from_score if isinstance(from_score, int) else None,
            "to_score": to_score if isinstance(to_score, int) else None,
            "reason": sanitize_log_text(reason, secrets=secrets, max_len=MAX_REASON_CHARS),
        }
        if probed_count is not None:
            entry["probed_count"] = int(probed_count)
        if backoff_minutes is not None:
            entry["backoff_minutes"] = int(backoff_minutes)

        raw_line = json.dumps(entry, ensure_ascii=False)
        with self._lock:
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                if self._line_count is None:
                    self._line_count = self._count_lines_locked()
                with self.path.open("a", encoding="utf-8") as fh:
                    fh.write(raw_line + "\n")
                self._line_count += 1
                if self._line_count > self.max_entries:
                    self._compact_locked()
            except OSError:
                pass
        return entry

    def recent(self, limit: int = 50) -> list[dict[str, Any]]:
        """Return up to `limit` most recent records, newest first."""
        capped = max(1, min(self.max_entries, int(limit)))
        with self._lock:
            if not self.path.exists():
                return []
            try:
                with self.path.open("r", encoding="utf-8", errors="replace") as fh:
                    lines = [ln.strip() for ln in fh if ln.strip()]
            except OSError:
                return []

        records: list[dict[str, Any]] = []
        for raw in reversed(lines):
            try:
                parsed = json.loads(raw)
            except json.JSONDecodeError:
                continue
            if isinstance(parsed, dict):
                records.append(parsed)
                if len(records) >= capped:
                    break
        return records
