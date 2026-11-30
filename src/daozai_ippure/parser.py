"""IPPure JSON payload parsing, IP masking, and risk tier helpers."""

from __future__ import annotations

import ipaddress
import json
from dataclasses import dataclass
from typing import Any


class NonJsonResponseError(ValueError):
    """Raised when IPPure returns HTML, a challenge page, or invalid JSON."""


@dataclass(frozen=True)
class IPPureReading:
    ip: str
    location: str
    asn: str
    as_org: str
    fraud_score: int
    is_residential: bool | None
    is_broadcast: bool | None


def risk_tier(fraud_score: int | None) -> str:
    """Map fraudScore to green (0-30), yellow (31-60), red (61+), or offline."""
    if fraud_score is None:
        return "offline"
    if fraud_score <= 30:
        return "green"
    if fraud_score <= 60:
        return "yellow"
    return "red"


def mask_ip_address(ip: str, enabled: bool = True) -> str:
    """Mask the middle segments of an IPv4 or IPv6 address when enabled."""
    raw = (ip or "").strip()
    if not raw or not enabled:
        return raw

    try:
        parsed = ipaddress.ip_address(raw)
    except ValueError:
        parts = raw.split(".")
        if len(parts) == 4:
            return f"{parts[0]}.*.*.{parts[3]}"
        return raw

    if isinstance(parsed, ipaddress.IPv4Address):
        octets = str(parsed).split(".")
        return f"{octets[0]}.*.*.{octets[3]}"

    # IPv6: preserve first and last hextets, mask middle two placeholders
    groups = parsed.exploded.split(":")
    first = groups[0].lstrip("0") or "0"
    last = groups[-1].lstrip("0") or "0"
    return f"{first}:*:*:{last}"


def _format_location(data: dict[str, Any]) -> str:
    country_code = str(data.get("countryCode") or "").strip()
    country = str(data.get("country") or "").strip()
    region = str(data.get("region") or data.get("regionName") or "").strip()
    city = str(data.get("city") or "").strip()

    head = country_code or country
    parts: list[str] = []
    for item in (head, city if city else region):
        if item and item not in parts:
            parts.append(item)
    if not parts and region:
        parts.append(region)
    return " · ".join(parts) if parts else "未知地区"


def _parse_optional_bool(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        low = value.strip().lower()
        if low == "true":
            return True
        if low == "false":
            return False
    return None


def parse_ippure_payload(raw_text: str) -> IPPureReading:
    """Parse https://my.ippure.com/v1/info JSON body into IPPureReading."""
    text = (raw_text or "").strip()
    if not text or not text.startswith("{"):
        raise NonJsonResponseError("Response is not a JSON object")

    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise NonJsonResponseError(f"Invalid JSON: {exc}") from exc

    if not isinstance(data, dict):
        raise NonJsonResponseError("JSON payload is not an object")

    ip = str(data.get("ip") or "").strip()
    if not ip:
        raise NonJsonResponseError("Missing required 'ip' field")

    raw_score = data.get("fraudScore")
    if raw_score is None or isinstance(raw_score, bool):
        raise NonJsonResponseError("Missing or invalid 'fraudScore' field")
    try:
        score = int(round(float(raw_score)))
    except (TypeError, ValueError) as exc:
        raise NonJsonResponseError("Invalid numeric 'fraudScore'") from exc
    score = max(0, min(100, score))

    asn_val = data.get("asn")
    if asn_val is None or str(asn_val).strip() == "":
        asn_str = ""
    else:
        s = str(asn_val).strip()
        asn_str = s if s.upper().startswith("AS") else f"AS{s}"

    as_org = str(data.get("asOrganization") or data.get("org") or "").strip()

    return IPPureReading(
        ip=ip,
        location=_format_location(data),
        asn=asn_str,
        as_org=as_org,
        fraud_score=score,
        is_residential=_parse_optional_bool(data.get("isResidential")),
        is_broadcast=_parse_optional_bool(data.get("isBroadcast")),
    )
