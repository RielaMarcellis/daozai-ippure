"""v2/v3 schema dataclasses, target validation, and lossless config migration."""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from typing import Any

SCHEMA_VERSION = 2
VALID_TARGET_TYPES = ("direct", "proxy", "probe_exe")
VALID_PROXY_SCHEMES = ("http://", "https://", "socks5://", "socks5h://")
DEFAULT_CLASH_BLACKLIST = (
    r"剩余流量|官网|到期|套餐|重置|订阅|Traffic|Expire|DIRECT|REJECT"
)
_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,47}$")


def is_valid_proxy_url(url: str) -> bool:
    """Return True if url starts with an allowed HTTP/HTTPS/SOCKS5 proxy scheme."""
    low = (url or "").strip().lower()
    return any(low.startswith(prefix) for prefix in VALID_PROXY_SCHEMES)


@dataclass
class TargetConfig:
    id: str
    name: str
    type: str  # "direct" | "proxy" | "probe_exe"
    enabled: bool = True
    pin_to_island: bool = True
    order: int = 0
    proxy_url: str = ""
    exe_path: str = ""
    clash_bound: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: dict[str, Any], default_order: int = 0) -> "TargetConfig":
        t_type = str(raw.get("type") or "direct").strip().lower()
        if t_type not in VALID_TARGET_TYPES:
            raise ValueError(f"Unsupported target type: {t_type}")
        tid = sanitize_slug(str(raw.get("id") or f"target-{default_order}"))
        name = str(raw.get("name") or tid).strip()[:32] or tid
        return cls(
            id=tid,
            name=name,
            type=t_type,
            enabled=bool(raw.get("enabled", True)),
            pin_to_island=bool(raw.get("pin_to_island", True)),
            order=int(raw.get("order", default_order)),
            proxy_url=str(raw.get("proxy_url") or "").strip(),
            exe_path=str(raw.get("exe_path") or "").strip(),
            clash_bound=bool(raw.get("clash_bound", False)) if t_type == "proxy" else False,
        )


@dataclass
class ClashAutoSwitchConfig:
    enabled: bool = False
    policy_group: str = ""
    score_threshold: int = 40
    trigger_threshold: int = 50
    target_threshold: int = 40
    min_score_improvement: int = 5
    max_auto_switches_per_day: int = 2
    probe_policy_group: str = ""
    probe_proxy_url: str = ""
    require_residential: bool = False
    whitelist_pattern: str = ""
    blacklist_pattern: str = DEFAULT_CLASH_BLACKLIST
    max_probes_per_round: int = 5
    probe_delay_seconds: float = 3.5
    dirty_cooldown_minutes: float = 30.0
    global_cooldown_minutes: float = 10.0
    manual_grace_minutes: float = 5.0

    def __post_init__(self) -> None:
        if self.score_threshold != 40 and self.target_threshold == 40:
            self.target_threshold = self.score_threshold
        self.target_threshold = max(0, min(100, int(self.target_threshold)))
        self.trigger_threshold = max(0, min(100, int(self.trigger_threshold)))
        if self.trigger_threshold < self.target_threshold:
            self.trigger_threshold = self.target_threshold
        self.score_threshold = self.target_threshold
        self.min_score_improvement = max(0, min(100, int(self.min_score_improvement)))
        self.max_auto_switches_per_day = max(0, min(50, int(self.max_auto_switches_per_day)))
        self.probe_policy_group = str(self.probe_policy_group or "").strip()
        self.probe_proxy_url = str(self.probe_proxy_url or "").strip()

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["score_threshold"] = self.target_threshold
        return data

    @classmethod
    def from_dict(cls, raw: dict[str, Any] | None) -> "ClashAutoSwitchConfig":
        if not isinstance(raw, dict):
            return cls()
        if raw.get("target_threshold") is not None:
            target = max(0, min(100, int(raw["target_threshold"])))
        else:
            target = max(0, min(100, int(raw.get("score_threshold", 40))))

        if raw.get("trigger_threshold") is not None:
            trigger = max(0, min(100, int(raw["trigger_threshold"])))
        else:
            trigger = max(50, min(100, target + 10))
        trigger = max(trigger, target)

        return cls(
            enabled=bool(raw.get("enabled", False)),
            policy_group=str(raw.get("policy_group") or "").strip(),
            score_threshold=target,
            trigger_threshold=trigger,
            target_threshold=target,
            min_score_improvement=max(
                0, min(100, int(raw.get("min_score_improvement", 5)))
            ),
            max_auto_switches_per_day=max(
                0, min(50, int(raw.get("max_auto_switches_per_day", 2)))
            ),
            probe_policy_group=str(raw.get("probe_policy_group") or "").strip(),
            probe_proxy_url=str(raw.get("probe_proxy_url") or "").strip(),
            require_residential=bool(raw.get("require_residential", False)),
            whitelist_pattern=str(raw.get("whitelist_pattern") or "").strip(),
            blacklist_pattern=str(
                raw.get("blacklist_pattern")
                if raw.get("blacklist_pattern") is not None
                else DEFAULT_CLASH_BLACKLIST
            ).strip(),
            max_probes_per_round=max(1, min(20, int(raw.get("max_probes_per_round", 5)))),
            probe_delay_seconds=max(0.0, min(30.0, float(raw.get("probe_delay_seconds", 3.5)))),
            dirty_cooldown_minutes=max(
                0.0, min(1440.0, float(raw.get("dirty_cooldown_minutes", 30.0)))
            ),
            global_cooldown_minutes=max(
                0.0, min(1440.0, float(raw.get("global_cooldown_minutes", 10.0)))
            ),
            manual_grace_minutes=max(
                0.0, min(1440.0, float(raw.get("manual_grace_minutes", 5.0)))
            ),
        )


def validate_clash_auto_switch_payload(raw: dict[str, Any]) -> None:
    """Strictly validate user-submitted clash_auto_switch config before saving."""
    if not isinstance(raw, dict):
        raise ValueError("clash_auto_switch must be an object")

    target_raw = raw.get("target_threshold")
    if target_raw is None:
        target_raw = raw.get("score_threshold", 40)
    target = int(target_raw)
    if not (0 <= target <= 100):
        raise ValueError("target_threshold must be between 0 and 100")

    trigger_raw = raw.get("trigger_threshold")
    if trigger_raw is not None:
        trigger = int(trigger_raw)
        if not (0 <= trigger <= 100):
            raise ValueError("trigger_threshold must be between 0 and 100")
        if trigger < target:
            raise ValueError("trigger_threshold must be >= target_threshold")

    if raw.get("max_auto_switches_per_day") is not None:
        daily = int(raw["max_auto_switches_per_day"])
        if not (0 <= daily <= 50):
            raise ValueError("max_auto_switches_per_day must be between 0 and 50")

    probe_url = str(raw.get("probe_proxy_url") or "").strip()
    if probe_url and not is_valid_proxy_url(probe_url):
        raise ValueError(
            "probe_proxy_url must start with http://, https://, socks5://, or socks5h://"
        )


def sanitize_slug(value: str) -> str:
    slug = re.sub(r"[^a-z0-9_-]+", "-", value.strip().lower()).strip("-_")
    if not slug or not slug[0].isalnum():
        slug = f"t-{slug}" if slug else "target"
    return slug[:48]


def default_targets(clash_proxy: str, probe_exe_path: str) -> list[TargetConfig]:
    """Default v1-equivalent 3 targets: 灯塔 · Clash · 本机."""
    return [
        TargetConfig(
            id="lighthouse",
            name="灯塔",
            type="probe_exe",
            enabled=True,
            pin_to_island=True,
            order=0,
            exe_path=str(probe_exe_path),
            clash_bound=False,
        ),
        TargetConfig(
            id="clash",
            name="Clash",
            type="proxy",
            enabled=True,
            pin_to_island=True,
            order=1,
            proxy_url=str(clash_proxy),
            clash_bound=True,
        ),
        TargetConfig(
            id="direct",
            name="本机",
            type="direct",
            enabled=True,
            pin_to_island=True,
            order=2,
            clash_bound=False,
        ),
    ]


def normalize_targets(targets: list[TargetConfig]) -> list[TargetConfig]:
    """Ensure unique IDs and contiguous order values sorted by (order, index)."""
    seen: set[str] = set()
    ordered = sorted(enumerate(targets), key=lambda pair: (pair[1].order, pair[0]))
    result: list[TargetConfig] = []
    for new_order, (_, item) in enumerate(ordered):
        base_id = sanitize_slug(item.id)
        unique_id = base_id
        suffix = 2
        while unique_id in seen:
            unique_id = f"{base_id[:42]}-{suffix}"
            suffix += 1
        seen.add(unique_id)
        item.id = unique_id
        item.order = new_order
        if item.type != "proxy":
            item.clash_bound = False
        result.append(item)
    return result


def validate_target(target: TargetConfig) -> None:
    """Validate target fields before saving."""
    if not _SLUG_RE.match(target.id):
        raise ValueError(f"Invalid target id: {target.id}")
    if target.type not in VALID_TARGET_TYPES:
        raise ValueError(f"Unsupported target type: {target.type}")
    if target.type == "proxy" and not is_valid_proxy_url(target.proxy_url):
        raise ValueError(
            "proxy target requires proxy_url starting with http://, https://, socks5://, or socks5h://"
        )
    if target.type == "probe_exe" and not target.exe_path.strip():
        raise ValueError("probe_exe target requires exe_path")


def migrate_v1_dict_to_v2(
    raw: dict[str, Any],
    default_clash_proxy: str,
    default_probe_exe_path: str,
) -> tuple[dict[str, Any], bool]:
    """Losslessly upgrade a v1 config dict (schema_version < 2) to v2."""
    version = int(raw.get("schema_version") or 1)
    if version >= SCHEMA_VERSION and isinstance(raw.get("targets"), list):
        return dict(raw), False

    migrated = dict(raw)
    clash_proxy = str(migrated.get("clash_proxy") or default_clash_proxy).strip()
    probe_exe = str(migrated.get("probe_exe_path") or "").strip() or str(default_probe_exe_path)

    migrated["schema_version"] = SCHEMA_VERSION
    if not isinstance(migrated.get("targets"), list):
        migrated["targets"] = [t.to_dict() for t in default_targets(clash_proxy, probe_exe)]
    if not isinstance(migrated.get("clash_auto_switch"), dict):
        migrated["clash_auto_switch"] = ClashAutoSwitchConfig().to_dict()
    return migrated, True
