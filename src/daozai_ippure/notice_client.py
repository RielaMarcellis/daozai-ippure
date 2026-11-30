"""Daozai plugin-notices v1 TCP JSON-lines client."""

from __future__ import annotations

import json
import socket
from pathlib import Path
from typing import Any

from .config import DEFAULT_NOTICE_SOURCE_ID, resolve_daozai_notice_cred_path


class DaozaiNoticeClient:
    """Client for Daozai plugin-notices v1 (127.0.0.1 TCP line-delimited JSON)."""

    def __init__(
        self,
        source_id: str = DEFAULT_NOTICE_SOURCE_ID,
        cred_path: Path | None = None,
        timeout_sec: float = 2.0,
    ) -> None:
        self.source_id = source_id
        self._cred_path = cred_path
        self.timeout_sec = timeout_sec

    @property
    def cred_path(self) -> Path:
        return self._cred_path or resolve_daozai_notice_cred_path(self.source_id)

    def load_credentials(self) -> dict[str, Any] | None:
        """Re-read credential file before every request; return None if missing/invalid."""
        path = self.cred_path
        if not path.exists():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return None
        if not isinstance(data, dict):
            return None
        if not data.get("host") or not data.get("port") or not data.get("token"):
            return None
        return data

    def is_authorized(self) -> bool:
        """Return True if the user has authorized this source in Daozai settings."""
        return self.load_credentials() is not None

    def _send_request(self, method: str, **fields: Any) -> dict[str, Any]:
        creds = self.load_credentials()
        if creds is None:
            return {"ok": False, "authorized": False, "error": "not_authorized"}

        payload: dict[str, Any] = {
            "version": int(creds.get("version", 1)),
            "source": str(creds.get("source") or self.source_id),
            "token": str(creds["token"]),
            "method": method,
        }
        for key, value in fields.items():
            if value is not None and value != "":
                payload[key] = value

        raw_line = (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")
        try:
            with socket.create_connection(
                (str(creds["host"]), int(creds["port"])),
                timeout=self.timeout_sec,
            ) as sock:
                sock.settimeout(self.timeout_sec)
                sock.sendall(raw_line)
                buf = b""
                while not buf.endswith(b"\n"):
                    chunk = sock.recv(4096)
                    if not chunk:
                        break
                    buf += chunk
            if not buf:
                return {"ok": False, "authorized": True, "error": "empty_response"}
            resp = json.loads(buf.decode("utf-8").splitlines()[0])
            if isinstance(resp, dict):
                resp.setdefault("authorized", True)
                return resp
            return {"ok": False, "authorized": True, "error": "invalid_response"}
        except Exception as exc:
            return {"ok": False, "authorized": True, "error": str(exc)}

    def get_status(self) -> dict[str, Any]:
        return self._send_request("status")

    def notify(
        self,
        notice_id: str,
        title: str,
        markdown: str = "",
        session: str = "",
        action_label: str = "",
    ) -> dict[str, Any]:
        return self._send_request(
            "notify",
            id=notice_id[:128],
            title=title[:120],
            markdown=markdown,
            session=session,
            action_label=action_label[:6] if action_label else "",
        )

    def status_update(
        self,
        status_id: str,
        title: str,
        ttl_seconds: int = 60,
        markdown: str = "",
        session: str = "",
        action_label: str = "",
    ) -> dict[str, Any]:
        ttl = max(2, min(120, int(ttl_seconds)))
        return self._send_request(
            "status_update",
            id=status_id[:128],
            title=title[:120],
            ttl_seconds=ttl,
            markdown=markdown,
            session=session,
            action_label=action_label[:6] if action_label else "",
        )

    def status_clear(self, status_id: str) -> dict[str, Any]:
        return self._send_request("status_clear", id=status_id[:128])
