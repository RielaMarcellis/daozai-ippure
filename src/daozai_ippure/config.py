"""Configuration loading and persistence for daozai_ippure v2."""

from __future__ import annotations

import json
import os
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .config_migration import (
    SCHEMA_VERSION,
    ClashAutoSwitchConfig,
    TargetConfig,
    default_targets,
    migrate_v1_dict_to_v2,
    normalize_targets,
)

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 18766
DEFAULT_CLASH_PROXY = "http://127.0.0.1:7897"
DEFAULT_CLASH_CONTROLLER = "http://127.0.0.1:9097"
DEFAULT_CLASH_SECRET = ""
DEFAULT_MASK_IP = True
DEFAULT_FALLBACK_INTERVAL_SEC = 180.0
DEFAULT_CLASH_DEBOUNCE_SEC = 2.0
DEFAULT_CLASH_POLL_INTERVAL_SEC = 1.2
DEFAULT_NOTICE_SOURCE_ID = "riela.ippure"
DEFAULT_IPPURE_URL = "https://my.ippure.com/v1/info"
DEFAULT_PROBE_TIMEOUT_SEC = 8.0
DEFAULT_ALERT_WINDOW_SEC = 60.0


def project_root() -> Path:
    """Return the ippure/ directory root."""
    return Path(__file__).resolve().parents[2]


def default_probe_exe_path() -> Path:
    """Auto-locate dist/ippure-lighthouse-probe.exe relative to ippure/."""
    return project_root() / "dist" / "ippure-lighthouse-probe.exe"


def default_user_config_path(env: dict[str, str] | None = None) -> Path:
    """Resolve persistent config outside repo (%LOCALAPPDATA%\\daozai-ippure\\config.json)."""
    environ = os.environ if env is None else env
    if environ.get("DAOZAI_IPPURE_CONFIG"):
        return Path(environ["DAOZAI_IPPURE_CONFIG"])
    local_app_data = environ.get("LOCALAPPDATA", "").strip()
    if local_app_data:
        return Path(local_app_data) / "daozai-ippure" / "config.json"
    xdg = environ.get("XDG_CONFIG_HOME", "").strip()
    if xdg:
        return Path(xdg) / "daozai-ippure" / "config.json"
    return Path.home() / ".config" / "daozai-ippure" / "config.json"


def resolve_daozai_notice_cred_path(source_id: str = DEFAULT_NOTICE_SOURCE_ID) -> Path:
    """Resolve %APPDATA%\\Daozai\\plugin-notices\\<source_id>.json."""
    appdata = os.environ.get("APPDATA")
    base = Path(appdata) if appdata else Path.home() / "AppData" / "Roaming"
    return base / "Daozai" / "plugin-notices" / f"{source_id}.json"


def _parse_bool(value: Any, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        low = value.strip().lower()
        if low in {"1", "true", "yes", "on"}:
            return True
        if low in {"0", "false", "no", "off"}:
            return False
    return default


@dataclass
class AppConfig:
    host: str = DEFAULT_HOST
    port: int = DEFAULT_PORT
    clash_proxy: str = DEFAULT_CLASH_PROXY
    clash_controller: str = DEFAULT_CLASH_CONTROLLER
    clash_secret: str = DEFAULT_CLASH_SECRET
    probe_exe_path: Path = None  # type: ignore[assignment]
    mask_ip: bool = DEFAULT_MASK_IP
    fallback_interval_sec: float = DEFAULT_FALLBACK_INTERVAL_SEC
    clash_debounce_sec: float = DEFAULT_CLASH_DEBOUNCE_SEC
    clash_poll_interval_sec: float = DEFAULT_CLASH_POLL_INTERVAL_SEC
    notice_source_id: str = DEFAULT_NOTICE_SOURCE_ID
    ippure_url: str = DEFAULT_IPPURE_URL
    probe_timeout_sec: float = DEFAULT_PROBE_TIMEOUT_SEC
    alert_window_sec: float = DEFAULT_ALERT_WINDOW_SEC
    schema_version: int = SCHEMA_VERSION
    targets: list[TargetConfig] = field(default_factory=list)
    clash_auto_switch: ClashAutoSwitchConfig = field(default_factory=ClashAutoSwitchConfig)
    config_path: Path | None = None

    def __post_init__(self) -> None:
        if self.probe_exe_path is None or str(self.probe_exe_path).strip() == "":
            self.probe_exe_path = default_probe_exe_path()
        elif not isinstance(self.probe_exe_path, Path):
            self.probe_exe_path = Path(self.probe_exe_path)
        if not self.targets:
            self.targets = default_targets(self.clash_proxy, str(self.probe_exe_path))
        self.targets = normalize_targets(self.targets)

    def to_persist_dict(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "port": self.port,
            "clash_proxy": self.clash_proxy,
            "clash_controller": self.clash_controller,
            "clash_secret": self.clash_secret,
            "probe_exe_path": str(self.probe_exe_path),
            "mask_ip": self.mask_ip,
            "fallback_interval_sec": self.fallback_interval_sec,
            "clash_debounce_sec": self.clash_debounce_sec,
            "clash_poll_interval_sec": self.clash_poll_interval_sec,
            "notice_source_id": self.notice_source_id,
            "ippure_url": self.ippure_url,
            "probe_timeout_sec": self.probe_timeout_sec,
            "alert_window_sec": self.alert_window_sec,
            "targets": [t.to_dict() for t in normalize_targets(self.targets)],
            "clash_auto_switch": self.clash_auto_switch.to_dict(),
        }

    def to_public_dict(self) -> dict[str, Any]:
        """Return config for Web UI GET without exposing raw clash_secret."""
        data = self.to_persist_dict()
        data["clash_secret_configured"] = bool(self.clash_secret)
        data["clash_secret"] = ""
        return data

    def safe_summary(self) -> dict[str, Any]:
        """Return a redacted config summary for /health."""
        return {
            "schema_version": self.schema_version,
            "host": self.host,
            "port": self.port,
            "clash_proxy": self.clash_proxy,
            "clash_controller": self.clash_controller,
            "clash_secret_configured": bool(self.clash_secret),
            "probe_exe_path": str(self.probe_exe_path),
            "probe_exe_exists": self.probe_exe_path.exists(),
            "mask_ip": self.mask_ip,
            "fallback_interval_sec": self.fallback_interval_sec,
            "clash_debounce_sec": self.clash_debounce_sec,
            "notice_source_id": self.notice_source_id,
            "targets_total": len(self.targets),
            "targets_enabled": sum(1 for t in self.targets if t.enabled),
            "clash_auto_switch_enabled": self.clash_auto_switch.enabled,
        }


def save_config(config: AppConfig, path: Path | None = None) -> Path:
    """Atomically write v2 config JSON to disk."""
    dest = path or config.config_path or default_user_config_path()
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(".json.tmp")
    tmp.write_text(
        json.dumps(config.to_persist_dict(), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    os.replace(tmp, dest)
    config.config_path = dest
    return dest


def load_config(
    config_path: str | Path | None = None,
    env: dict[str, str] | None = None,
    persist_migration: bool = True,
) -> AppConfig:
    """Load config from persistent JSON (auto-migrating v1 -> v2), then apply env overrides."""
    environ = os.environ if env is None else env
    raw: dict[str, Any] = {}
    migrated = False

    if config_path is not None:
        resolved_path = Path(config_path)
    else:
        resolved_path = default_user_config_path(environ)

    legacy_repo_cfg = project_root() / "config.json"
    source_path: Path | None = None
    if resolved_path.exists():
        source_path = resolved_path
    elif config_path is None and legacy_repo_cfg.exists():
        source_path = legacy_repo_cfg

    if source_path is not None:
        loaded = json.loads(source_path.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            raw, migrated = migrate_v1_dict_to_v2(
                loaded,
                default_clash_proxy=DEFAULT_CLASH_PROXY,
                default_probe_exe_path=str(default_probe_exe_path()),
            )
            if migrated and persist_migration:
                try:
                    backup = source_path.with_suffix(".v1.bak.json")
                    if not backup.exists():
                        shutil.copy2(source_path, backup)
                except OSError:
                    pass

    def _str(key: str, env_key: str, default: str) -> str:
        if env_key in environ and environ[env_key] != "":
            return environ[env_key]
        val = raw.get(key)
        return str(val) if val not in (None, "") else default

    def _int(key: str, env_key: str, default: int) -> int:
        if env_key in environ and environ[env_key] != "":
            return int(environ[env_key])
        val = raw.get(key)
        return int(val) if val is not None else default

    def _float(key: str, env_key: str, default: float) -> float:
        if env_key in environ and environ[env_key] != "":
            return float(environ[env_key])
        val = raw.get(key)
        return float(val) if val is not None else default

    def _bool(key: str, env_key: str, default: bool) -> bool:
        if env_key in environ and environ[env_key] != "":
            return _parse_bool(environ[env_key], default)
        if key in raw:
            return _parse_bool(raw[key], default)
        return default

    probe_raw = _str("probe_exe_path", "DAOZAI_IPPURE_PROBE_EXE_PATH", "")
    probe_path = Path(probe_raw) if probe_raw else default_probe_exe_path()
    clash_proxy = _str("clash_proxy", "DAOZAI_IPPURE_CLASH_PROXY", DEFAULT_CLASH_PROXY)

    clash_secret = environ.get("DAOZAI_IPPURE_CLASH_SECRET")
    if clash_secret is None:
        clash_secret = str(raw.get("clash_secret", DEFAULT_CLASH_SECRET) or "")

    targets_raw = raw.get("targets")
    if isinstance(targets_raw, list) and targets_raw:
        targets = [
            TargetConfig.from_dict(item, default_order=idx)
            for idx, item in enumerate(targets_raw)
            if isinstance(item, dict)
        ]
    else:
        targets = default_targets(clash_proxy, str(probe_path))

    cfg = AppConfig(
        host=DEFAULT_HOST,
        port=_int("port", "DAOZAI_IPPURE_PORT", DEFAULT_PORT),
        clash_proxy=clash_proxy,
        clash_controller=_str(
            "clash_controller",
            "DAOZAI_IPPURE_CLASH_CONTROLLER",
            DEFAULT_CLASH_CONTROLLER,
        ),
        clash_secret=clash_secret,
        probe_exe_path=probe_path,
        mask_ip=_bool("mask_ip", "DAOZAI_IPPURE_MASK_IP", DEFAULT_MASK_IP),
        fallback_interval_sec=_float(
            "fallback_interval_sec",
            "DAOZAI_IPPURE_FALLBACK_INTERVAL_SEC",
            DEFAULT_FALLBACK_INTERVAL_SEC,
        ),
        clash_debounce_sec=_float(
            "clash_debounce_sec",
            "DAOZAI_IPPURE_CLASH_DEBOUNCE_SEC",
            DEFAULT_CLASH_DEBOUNCE_SEC,
        ),
        clash_poll_interval_sec=_float(
            "clash_poll_interval_sec",
            "DAOZAI_IPPURE_CLASH_POLL_INTERVAL_SEC",
            DEFAULT_CLASH_POLL_INTERVAL_SEC,
        ),
        notice_source_id=_str(
            "notice_source_id",
            "DAOZAI_IPPURE_NOTICE_SOURCE_ID",
            DEFAULT_NOTICE_SOURCE_ID,
        ),
        ippure_url=_str("ippure_url", "DAOZAI_IPPURE_URL", DEFAULT_IPPURE_URL),
        probe_timeout_sec=_float(
            "probe_timeout_sec",
            "DAOZAI_IPPURE_PROBE_TIMEOUT_SEC",
            DEFAULT_PROBE_TIMEOUT_SEC,
        ),
        alert_window_sec=_float(
            "alert_window_sec",
            "DAOZAI_IPPURE_ALERT_WINDOW_SEC",
            DEFAULT_ALERT_WINDOW_SEC,
        ),
        schema_version=SCHEMA_VERSION,
        targets=targets,
        clash_auto_switch=ClashAutoSwitchConfig.from_dict(raw.get("clash_auto_switch")),
        config_path=resolved_path,
    )

    if migrated and persist_migration:
        try:
            save_config(cfg, resolved_path)
        except OSError:
            pass

    return cfg
