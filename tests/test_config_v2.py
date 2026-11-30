"""Unit tests for v1 -> v2 config migration, persistence outside repo, and shortcut script."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from daozai_ippure.config import default_user_config_path, load_config, save_config
from daozai_ippure.config_migration import (
    SCHEMA_VERSION,
    TargetConfig,
    validate_target,
)

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))
import create_console_shortcut  # noqa: E402


def test_v1_to_v2_lossless_migration_and_backup(tmp_path: Path):
    cfg_file = tmp_path / "config.json"
    v1_payload = {
        "port": 18766,
        "clash_proxy": "http://127.0.0.1:7899",
        "clash_controller": "http://127.0.0.1:9099",
        "clash_secret": "s3cr3t",
        "probe_exe_path": str(tmp_path / "ippure-lighthouse-probe.exe"),
        "mask_ip": False,
        "fallback_interval_sec": 240,
        "clash_debounce_sec": 3.0,
        "notice_source_id": "riela.ippure",
    }
    cfg_file.write_text(json.dumps(v1_payload), encoding="utf-8")

    cfg = load_config(config_path=cfg_file, env={}, persist_migration=True)
    assert cfg.schema_version == SCHEMA_VERSION
    assert cfg.port == 18766
    assert cfg.clash_controller == "http://127.0.0.1:9099"
    assert cfg.clash_secret == "s3cr3t"
    assert cfg.mask_ip is False
    assert cfg.fallback_interval_sec == 240.0
    assert [t.id for t in cfg.targets] == ["lighthouse", "clash", "direct"]
    assert cfg.targets[0].type == "probe_exe"
    assert cfg.targets[0].exe_path == str(tmp_path / "ippure-lighthouse-probe.exe")
    assert cfg.targets[1].type == "proxy"
    assert cfg.targets[1].proxy_url == "http://127.0.0.1:7899"
    assert cfg.targets[1].clash_bound is True
    assert cfg.targets[2].type == "direct"
    assert all(t.enabled and t.pin_to_island for t in cfg.targets)

    # Backup and upgraded file written on disk
    assert (tmp_path / "config.v1.bak.json").exists()
    persisted = json.loads(cfg_file.read_text(encoding="utf-8"))
    assert persisted["schema_version"] == 2
    assert len(persisted["targets"]) == 3


def test_default_user_config_path_uses_localappdata_or_xdg():
    p_win = default_user_config_path({"LOCALAPPDATA": "/fake/localappdata"})
    assert p_win == Path("/fake/localappdata/daozai-ippure/config.json")

    p_xdg = default_user_config_path({"XDG_CONFIG_HOME": "/fake/xdg"})
    assert p_xdg == Path("/fake/xdg/daozai-ippure/config.json")


def test_validate_target_schemes():
    auth = "fixture:example"
    for url in (
        "http://127.0.0.1:7897",
        "https://127.0.0.1:8443",
        "socks5://127.0.0.1:1080",
        f"socks5h://{auth}@127.0.0.1:1080",
    ):
        validate_target(TargetConfig(id="p1", name="P1", type="proxy", proxy_url=url))

    with pytest.raises(ValueError):
        validate_target(TargetConfig(id="bad", name="Bad", type="proxy", proxy_url="ftp://192.0.2.4"))


def test_save_and_reload_config_public_redacts_secret(tmp_path: Path):
    cfg = load_config(config_path=tmp_path / "c.json", env={})
    cfg.clash_secret = "top-secret"
    save_config(cfg, tmp_path / "c.json")
    pub = cfg.to_public_dict()
    assert pub["clash_secret_configured"] is True
    assert pub["clash_secret"] == ""


def test_create_console_shortcut(tmp_path: Path):
    out = create_console_shortcut.create_url_shortcut(tmp_path, url="http://127.0.0.1:18766/")
    assert out.exists()
    text = out.read_text(encoding="utf-8")
    assert "[InternetShortcut]" in text
    assert "URL=http://127.0.0.1:18766/" in text
