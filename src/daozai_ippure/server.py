"""Loopback-only HTTP server with CSRF/DNS-Rebinding guard and embedded Web UI."""

from __future__ import annotations

import copy
import json
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from .config_migration import (
    ClashAutoSwitchConfig,
    TargetConfig,
    normalize_targets,
    validate_clash_auto_switch_payload,
    validate_target,
)
from .monitor import IPPureMonitor
from .web_ui import render_console_html

MAX_REQUEST_BODY_BYTES = 128 * 1024
ALLOWED_LOOPBACK_HOSTS = {"127.0.0.1", "localhost"}


def _is_allowed_loopback_host(host_header: str, expected_port: int) -> bool:
    raw = (host_header or "").strip().lower()
    if not raw:
        return False
    if ":" in raw:
        hostname, port_str = raw.rsplit(":", 1)
        if not port_str.isdigit() or int(port_str) != expected_port:
            return False
    else:
        hostname = raw
    return hostname in ALLOWED_LOOPBACK_HOSTS


def _is_allowed_origin_or_referer(header_val: str, expected_port: int) -> bool:
    raw = (header_val or "").strip()
    if not raw:
        return True
    parsed = urllib.parse.urlparse(raw)
    if parsed.scheme not in ("http", "https"):
        return False
    if (parsed.hostname or "").lower() not in ALLOWED_LOOPBACK_HOSTS:
        return False
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    return port == expected_port


class IPPureHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, server_address: tuple[str, int], monitor: IPPureMonitor) -> None:
        self.monitor = monitor
        super().__init__(server_address, IPPureRequestHandler)


class IPPureRequestHandler(BaseHTTPRequestHandler):
    server: IPPureHTTPServer  # type: ignore[assignment]

    def _bound_port(self) -> int:
        return int(self.server.server_address[1])

    def _send_json(self, status_code: int, payload: dict[str, Any]) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status_code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _send_html(self, status_code: int, html: str) -> None:
        body = html.encode("utf-8")
        self.send_response(status_code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _check_mutation_security(self) -> bool:
        """Enforce loopback Host and Origin/Referer on all POST/PUT/DELETE endpoints."""
        port = self._bound_port()
        host = self.headers.get("Host", "")
        if not _is_allowed_loopback_host(host, port):
            self._send_json(403, {"ok": False, "error": "forbidden_host"})
            return False
        origin = self.headers.get("Origin", "")
        if origin and not _is_allowed_origin_or_referer(origin, port):
            self._send_json(403, {"ok": False, "error": "forbidden_origin"})
            return False
        referer = self.headers.get("Referer", "")
        if referer and not _is_allowed_origin_or_referer(referer, port):
            self._send_json(403, {"ok": False, "error": "forbidden_referer"})
            return False
        return True

    def _read_json_body(self) -> dict[str, Any] | None:
        length_raw = self.headers.get("Content-Length", "0").strip()
        if not length_raw.isdigit():
            self._send_json(400, {"ok": False, "error": "invalid_content_length"})
            return None
        length = int(length_raw)
        if length > MAX_REQUEST_BODY_BYTES:
            self._send_json(413, {"ok": False, "error": "payload_too_large"})
            return None
        if length == 0:
            return {}
        raw = self.rfile.read(length).decode("utf-8", errors="replace")
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as exc:
            self._send_json(400, {"ok": False, "error": f"invalid_json: {exc}"})
            return None
        if not isinstance(data, dict):
            self._send_json(400, {"ok": False, "error": "body_must_be_object"})
            return None
        return data

    def do_GET(self) -> None:  # noqa: N802
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        mon = self.server.monitor

        if path == "/":
            self._send_html(200, render_console_html(self._bound_port()))
            return
        if path == "/api/daozai/snapshot":
            self._send_json(200, mon.get_snapshot())
            return
        if path == "/health":
            self._send_json(200, mon.get_health())
            return
        if path == "/api/config":
            self._send_json(200, {"ok": True, "config": mon.config.to_public_dict()})
            return
        if path == "/api/targets":
            self._send_json(
                200,
                {"ok": True, "targets": [t.to_dict() for t in mon.config.targets]},
            )
            return
        if path == "/api/clash/groups":
            try:
                groups = mon.list_clash_groups()
                self._send_json(200, {"ok": True, "groups": groups})
            except Exception as exc:
                self._send_json(502, {"ok": False, "error": str(exc), "groups": []})
            return
        if path == "/api/clash/status":
            self._send_json(200, {"ok": True, "clash": mon.clash_switcher.get_status()})
            return
        if path == "/api/clash/history":
            qs = urllib.parse.parse_qs(parsed.query)
            raw_limit = (qs.get("limit") or ["50"])[0]
            try:
                limit = max(1, min(500, int(raw_limit)))
            except ValueError:
                limit = 50
            self._send_json(200, {"ok": True, "history": mon.get_switch_history(limit=limit)})
            return
        self._send_json(404, {"ok": False, "error": "not_found", "path": path})

    def do_POST(self) -> None:  # noqa: N802
        if not self._check_mutation_security():
            return
        path = urllib.parse.urlparse(self.path).path.rstrip("/") or "/"
        mon = self.server.monitor

        if path == "/api/config":
            self._handle_update_config()
            return
        if path == "/api/targets":
            body = self._read_json_body()
            if body is None:
                return
            try:
                new_cfg = copy.deepcopy(mon.config)
                target = TargetConfig.from_dict(body, default_order=len(new_cfg.targets))
                validate_target(target)
                new_cfg.targets.append(target)
                new_cfg.targets = normalize_targets(new_cfg.targets)
                mon.apply_config(new_cfg, persist=True)
                threading.Thread(
                    target=mon.probe_route,
                    args=(target.id,),
                    kwargs={"respect_backoff": False},
                    daemon=True,
                ).start()
                self._send_json(201, {"ok": True, "target": target.to_dict()})
            except ValueError as exc:
                self._send_json(400, {"ok": False, "error": str(exc)})
            return
        if path == "/api/targets/reorder":
            body = self._read_json_body()
            if body is None:
                return
            ids = body.get("ids")
            if not isinstance(ids, list):
                self._send_json(400, {"ok": False, "error": "ids must be a list"})
                return
            order_map = {str(tid): idx for idx, tid in enumerate(ids)}
            new_cfg = copy.deepcopy(mon.config)
            for idx, t in enumerate(new_cfg.targets):
                t.order = order_map.get(t.id, len(ids) + idx)
            new_cfg.targets = normalize_targets(new_cfg.targets)
            mon.apply_config(new_cfg, persist=True)
            self._send_json(
                200,
                {"ok": True, "targets": [t.to_dict() for t in mon.config.targets]},
            )
            return
        if path == "/api/clash/optimize":
            res = mon.trigger_manual_optimize()
            self._send_json(200, {"ok": res.ok, "result": res.to_dict()})
            return
        if path == "/api/clash/cooldown/clear":
            cleared = mon.clash_switcher.clear_dirty_pool()
            self._send_json(200, {"ok": True, "cleared": cleared})
            return
        self._send_json(404, {"ok": False, "error": "not_found", "path": path})

    def do_PUT(self) -> None:  # noqa: N802
        if not self._check_mutation_security():
            return
        path = urllib.parse.urlparse(self.path).path.rstrip("/") or "/"
        mon = self.server.monitor

        if path == "/api/config":
            self._handle_update_config()
            return
        if path.startswith("/api/targets/"):
            target_id = urllib.parse.unquote(path[len("/api/targets/") :]).strip()
            body = self._read_json_body()
            if body is None:
                return
            new_cfg = copy.deepcopy(mon.config)
            idx = next((i for i, t in enumerate(new_cfg.targets) if t.id == target_id), None)
            if idx is None:
                self._send_json(404, {"ok": False, "error": "target_not_found"})
                return
            try:
                merged = new_cfg.targets[idx].to_dict()
                merged.update(body)
                merged["id"] = target_id
                updated = TargetConfig.from_dict(merged, default_order=new_cfg.targets[idx].order)
                validate_target(updated)
                new_cfg.targets[idx] = updated
                new_cfg.targets = normalize_targets(new_cfg.targets)
                mon.apply_config(new_cfg, persist=True)
                self._send_json(200, {"ok": True, "target": updated.to_dict()})
            except ValueError as exc:
                self._send_json(400, {"ok": False, "error": str(exc)})
            return
        self._send_json(404, {"ok": False, "error": "not_found", "path": path})

    def do_DELETE(self) -> None:  # noqa: N802
        if not self._check_mutation_security():
            return
        path = urllib.parse.urlparse(self.path).path.rstrip("/") or "/"
        mon = self.server.monitor

        if path.startswith("/api/targets/"):
            target_id = urllib.parse.unquote(path[len("/api/targets/") :]).strip()
            new_cfg = copy.deepcopy(mon.config)
            before = len(new_cfg.targets)
            new_cfg.targets = [t for t in new_cfg.targets if t.id != target_id]
            if len(new_cfg.targets) == before:
                self._send_json(404, {"ok": False, "error": "target_not_found"})
                return
            new_cfg.targets = normalize_targets(new_cfg.targets)
            mon.apply_config(new_cfg, persist=True)
            self._send_json(200, {"ok": True, "deleted": target_id})
            return
        self._send_json(404, {"ok": False, "error": "not_found", "path": path})

    def _handle_update_config(self) -> None:
        body = self._read_json_body()
        if body is None:
            return
        mon = self.server.monitor
        new_cfg = copy.deepcopy(mon.config)
        try:
            if "mask_ip" in body:
                new_cfg.mask_ip = bool(body["mask_ip"])
            if "clash_controller" in body:
                new_cfg.clash_controller = str(body["clash_controller"]).strip()
            if "clash_secret" in body and str(body["clash_secret"]) != "":
                new_cfg.clash_secret = str(body["clash_secret"])
            if body.get("clear_clash_secret"):
                new_cfg.clash_secret = ""
            if "fallback_interval_sec" in body:
                new_cfg.fallback_interval_sec = max(30.0, float(body["fallback_interval_sec"]))
            if "clash_debounce_sec" in body:
                new_cfg.clash_debounce_sec = max(0.0, float(body["clash_debounce_sec"]))
            if "clash_auto_switch" in body and isinstance(body["clash_auto_switch"], dict):
                patch = dict(body["clash_auto_switch"])
                merged_sw = new_cfg.clash_auto_switch.to_dict()
                if "score_threshold" in patch and "target_threshold" not in patch:
                    patch["target_threshold"] = patch["score_threshold"]
                merged_sw.update(patch)
                validate_clash_auto_switch_payload(merged_sw)
                new_cfg.clash_auto_switch = ClashAutoSwitchConfig.from_dict(merged_sw)
            if "targets" in body and isinstance(body["targets"], list):
                parsed = [
                    TargetConfig.from_dict(item, default_order=i)
                    for i, item in enumerate(body["targets"])
                    if isinstance(item, dict)
                ]
                for t in parsed:
                    validate_target(t)
                new_cfg.targets = normalize_targets(parsed)
            mon.apply_config(new_cfg, persist=True)
            self._send_json(200, {"ok": True, "config": mon.config.to_public_dict()})
        except (ValueError, TypeError) as exc:
            self._send_json(400, {"ok": False, "error": str(exc)})

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return


def create_server(monitor: IPPureMonitor) -> IPPureHTTPServer:
    """Create a loopback HTTP server bound strictly to 127.0.0.1:<port>."""
    return IPPureHTTPServer(("127.0.0.1", monitor.config.port), monitor)
