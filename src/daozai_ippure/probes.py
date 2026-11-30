"""Multi-target exit probes: direct (no proxy), proxy (HTTP/SOCKS5), probe_exe (subprocess)."""

from __future__ import annotations

import json
import os
import subprocess
import time
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from .config_migration import TargetConfig
from .parser import IPPureReading, NonJsonResponseError, parse_ippure_payload
from .proxy_client import http_get_via_opener, http_get_via_socks5


@dataclass(frozen=True)
class ProbeOutcome:
    kind: str  # "ok" | "rate_limited" | "unreachable"
    reading: IPPureReading | None = None
    http_status: int | None = None
    error: str | None = None
    latency_ms: int | None = None


def _looks_like_block_or_non_json(body: str) -> bool:
    stripped = (body or "").lstrip()
    if not stripped:
        return False
    if stripped.startswith("<") or "cloudflare" in stripped.lower():
        return True
    return not stripped.startswith("{")


def classify_http_result(
    status: int | None,
    body: str | None,
    error: str | None,
    latency_ms: int | None,
) -> ProbeOutcome:
    if status == 429:
        return ProbeOutcome(
            kind="rate_limited",
            http_status=429,
            error="http_429",
            latency_ms=latency_ms,
        )

    if status is not None and 200 <= status < 300:
        if not body:
            return ProbeOutcome(
                kind="rate_limited",
                http_status=status,
                error="empty_body",
                latency_ms=latency_ms,
            )
        try:
            reading = parse_ippure_payload(body)
        except NonJsonResponseError as exc:
            return ProbeOutcome(
                kind="rate_limited",
                http_status=status,
                error=f"non_json_response: {exc}",
                latency_ms=latency_ms,
            )
        return ProbeOutcome(
            kind="ok",
            reading=reading,
            http_status=status,
            error=None,
            latency_ms=latency_ms,
        )

    if status in (403, 503) and body and _looks_like_block_or_non_json(body):
        return ProbeOutcome(
            kind="rate_limited",
            http_status=status,
            error=f"http_{status}_challenge",
            latency_ms=latency_ms,
        )

    return ProbeOutcome(
        kind="unreachable",
        http_status=status,
        error=error or (f"http_{status}" if status is not None else "unreachable"),
        latency_ms=latency_ms,
    )


def probe_exe(
    url: str,
    exe_path: Path,
    timeout_sec: float = 8.0,
    runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> ProbeOutcome:
    """Invoke a standalone probe executable silently with CREATE_NO_WINDOW on Windows."""
    exe = Path(exe_path)
    if not exe.exists():
        return ProbeOutcome(
            kind="unreachable",
            error=f"probe_exe_missing: {exe}",
            latency_ms=0,
        )

    timeout_ms = max(500, int(timeout_sec * 1000))
    cmd = [str(exe), "--url", url, "--timeout-ms", str(timeout_ms)]
    kwargs: dict[str, Any] = {
        "capture_output": True,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "timeout": timeout_sec + 2.0,
    }
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)

    start = time.monotonic()
    try:
        proc = runner(cmd, **kwargs)
    except subprocess.TimeoutExpired:
        return ProbeOutcome(
            kind="unreachable",
            error="subprocess_timeout",
            latency_ms=int((time.monotonic() - start) * 1000),
        )
    except OSError as exc:
        return ProbeOutcome(
            kind="unreachable",
            error=f"subprocess_error: {exc}",
            latency_ms=int((time.monotonic() - start) * 1000),
        )

    elapsed_ms = int((time.monotonic() - start) * 1000)
    raw_out = (proc.stdout or "").strip()
    if not raw_out:
        return ProbeOutcome(
            kind="unreachable",
            error=(proc.stderr or "empty_probe_stdout").strip()[:200],
            latency_ms=elapsed_ms,
        )

    first_line = raw_out.splitlines()[-1].strip()
    try:
        data = json.loads(first_line)
    except json.JSONDecodeError as exc:
        return ProbeOutcome(
            kind="unreachable",
            error=f"invalid_probe_json: {exc}",
            latency_ms=elapsed_ms,
        )

    if not isinstance(data, dict):
        return ProbeOutcome(
            kind="unreachable",
            error="probe_json_not_object",
            latency_ms=elapsed_ms,
        )

    http_status = data.get("http_status")
    body = data.get("body")
    error = data.get("error")
    latency = data.get("latency_ms")
    latency_ms = int(latency) if isinstance(latency, (int, float)) else elapsed_ms

    return classify_http_result(
        status=int(http_status) if isinstance(http_status, int) else None,
        body=str(body) if body is not None else None,
        error=str(error) if error is not None else None,
        latency_ms=latency_ms,
    )


def probe_lighthouse(
    url: str,
    probe_exe_path: Path,
    timeout_sec: float = 8.0,
    runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> ProbeOutcome:
    """Backward-compatible alias for probe_exe."""
    return probe_exe(url, probe_exe_path, timeout_sec=timeout_sec, runner=runner)


def probe_proxy(
    url: str,
    proxy_url: str,
    timeout_sec: float = 8.0,
    opener_factory: Callable[[urllib.request.ProxyHandler], urllib.request.OpenerDirector]
    | None = None,
) -> ProbeOutcome:
    """Probe IPPure via an explicit HTTP, HTTPS, SOCKS5, or SOCKS5H proxy."""
    p_url = (proxy_url or "").strip()
    low = p_url.lower()
    if low.startswith("socks5://") or low.startswith("socks5h://"):
        status, body, error, latency_ms = http_get_via_socks5(url, p_url, timeout_sec)
        return classify_http_result(status, body, error, latency_ms)
    if low.startswith("http://") or low.startswith("https://"):
        handler = urllib.request.ProxyHandler({"http": p_url, "https": p_url})
        status, body, error, latency_ms = http_get_via_opener(
            url, handler, timeout_sec, opener_factory=opener_factory
        )
        return classify_http_result(status, body, error, latency_ms)
    return ProbeOutcome(kind="unreachable", error=f"invalid_proxy_url: {p_url}", latency_ms=0)


def probe_clash(
    url: str,
    proxy_url: str,
    timeout_sec: float = 8.0,
    opener_factory: Callable[[urllib.request.ProxyHandler], urllib.request.OpenerDirector]
    | None = None,
) -> ProbeOutcome:
    """Backward-compatible alias for probe_proxy."""
    return probe_proxy(url, proxy_url, timeout_sec=timeout_sec, opener_factory=opener_factory)


def probe_direct(
    url: str,
    timeout_sec: float = 8.0,
    opener_factory: Callable[[urllib.request.ProxyHandler], urllib.request.OpenerDirector]
    | None = None,
) -> ProbeOutcome:
    """Probe IPPure directly with all environment/system proxies explicitly disabled."""
    handler = urllib.request.ProxyHandler({})
    status, body, error, latency_ms = http_get_via_opener(
        url, handler, timeout_sec, opener_factory=opener_factory
    )
    return classify_http_result(status, body, error, latency_ms)


def probe_target(
    target: TargetConfig,
    url: str,
    timeout_sec: float = 8.0,
    *,
    runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
    opener_factory: Callable[[urllib.request.ProxyHandler], urllib.request.OpenerDirector]
    | None = None,
) -> ProbeOutcome:
    """Dispatch probing strictly by target.type without cross-contaminating proxies."""
    if target.type == "direct":
        return probe_direct(url, timeout_sec=timeout_sec, opener_factory=opener_factory)
    if target.type == "proxy":
        return probe_proxy(
            url,
            target.proxy_url,
            timeout_sec=timeout_sec,
            opener_factory=opener_factory,
        )
    if target.type == "probe_exe":
        return probe_exe(
            url,
            Path(target.exe_path),
            timeout_sec=timeout_sec,
            runner=runner,
        )
    return ProbeOutcome(kind="unreachable", error=f"unsupported_type:{target.type}", latency_ms=0)
