"""Unit tests for Mijia snapshot.py local timezone fix (updated_at_local)."""

from __future__ import annotations

import importlib.util
import sys
import types
from datetime import datetime
from pathlib import Path


def _load_mijia_snapshot_module():
    repo_root = Path(__file__).resolve().parents[2]
    snap_path = repo_root / "src" / "daozai_mijia" / "snapshot.py"

    # Provide minimal stub for sibling .i18n module when running isolated from full mijia repo
    pkg = types.ModuleType("daozai_mijia")
    pkg.__path__ = [str(snap_path.parent)]
    i18n_stub = types.ModuleType("daozai_mijia.i18n")
    i18n_stub.POWER_PROP_NAMES = {"on"}
    i18n_stub._key = lambda s: s.split("-")[0]
    i18n_stub.is_powered_on = lambda _d: False
    i18n_stub.describe_value = lambda _k, v, _m: str(v)
    i18n_stub.primary_power_name = lambda _d: ""
    i18n_stub.visible_property_names = lambda _d: []
    i18n_stub.is_climate_sensor = lambda _d: False
    i18n_stub.classify_device = lambda _d: "other"
    i18n_stub.is_fan_like = lambda _d: False
    i18n_stub.localize_device_name = lambda name, _model: name
    i18n_stub.build_header = lambda _devs: {}
    i18n_stub.select_priority_tiles = lambda _devs, limit=4: []

    sys.modules.setdefault("daozai_mijia", pkg)
    sys.modules.setdefault("daozai_mijia.i18n", i18n_stub)

    spec = importlib.util.spec_from_file_location("daozai_mijia.snapshot", snap_path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules["daozai_mijia.snapshot"] = mod
    spec.loader.exec_module(mod)
    return mod


def test_mijia_snapshot_contains_host_local_hhmm():
    mod = _load_mijia_snapshot_module()
    snap = mod.build_daozai_snapshot(
        [],
        web_url="http://127.0.0.1:18765",
        auth_expired=False,
        notice_authorized=True,
        muted=False,
    )
    expected = datetime.fromtimestamp(snap["observed_at"]).astimezone().strftime("%H:%M")
    assert snap["updated_at_local"] == expected
    assert len(snap["updated_at_local"]) == 5
    assert ":" in snap["updated_at_local"]
    assert "updated_at" in snap
