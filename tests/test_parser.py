"""Unit tests for IPPure payload parsing, IP masking, risk tiers, and config loading."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from daozai_ippure.config import load_config
from daozai_ippure.parser import (
    NonJsonResponseError,
    mask_ip_address,
    parse_ippure_payload,
    risk_tier,
)


def test_parse_ippure_payload_valid():
    raw = json.dumps(
        {
            "ip": "203.0.113.45",
            "countryCode": "JP",
            "country": "Japan",
            "region": "Tokyo",
            "city": "Tokyo",
            "asn": 2516,
            "asOrganization": "KDDI CORPORATION",
            "fraudScore": 8,
            "isResidential": True,
            "isBroadcast": False,
        }
    )
    reading = parse_ippure_payload(raw)
    assert reading.ip == "203.0.113.45"
    assert reading.location == "JP · Tokyo"
    assert reading.asn == "AS2516"
    assert reading.as_org == "KDDI CORPORATION"
    assert reading.fraud_score == 8
    assert reading.is_residential is True
    assert reading.is_broadcast is False


def test_parse_ippure_payload_rejects_html_and_non_json():
    with pytest.raises(NonJsonResponseError):
        parse_ippure_payload("<html><body>Cloudflare Challenge</body></html>")
    with pytest.raises(NonJsonResponseError):
        parse_ippure_payload("not json at all")
    with pytest.raises(NonJsonResponseError):
        parse_ippure_payload('{"ip": "192.0.2.4"}')


def test_mask_ipv4_and_ipv6_toggle():
    assert mask_ip_address("192.0.2.4", enabled=True) == "192.*.*.4"
    assert mask_ip_address("192.0.2.4", enabled=False) == "192.0.2.4"
    assert mask_ip_address("2001:db8:85a3::8a2e:370:7334", enabled=True) == "2001:*:*:7334"
    assert (
        mask_ip_address("2001:db8:85a3::8a2e:370:7334", enabled=False)
        == "2001:db8:85a3::8a2e:370:7334"
    )
    assert mask_ip_address("2001:db8::1", enabled=True) == "2001:*:*:1"


@pytest.mark.parametrize(
    ("score", "expected"),
    [
        (None, "offline"),
        (0, "green"),
        (30, "green"),
        (31, "yellow"),
        (60, "yellow"),
        (61, "red"),
        (100, "red"),
    ],
)
def test_risk_tier_boundaries(score, expected):
    assert risk_tier(score) == expected


def test_load_config_json_and_env_override(tmp_path: Path):
    cfg_file = tmp_path / "config.json"
    cfg_file.write_text(
        json.dumps(
            {
                "port": 18888,
                "clash_proxy": "http://127.0.0.1:7890",
                "clash_secret": "file-secret",
                "mask_ip": False,
                "fallback_interval_sec": 240,
            }
        ),
        encoding="utf-8",
    )
    cfg = load_config(
        config_path=cfg_file,
        env={
            "DAOZAI_IPPURE_PORT": "19999",
            "DAOZAI_IPPURE_MASK_IP": "true",
        },
    )
    assert cfg.port == 19999
    assert cfg.clash_proxy == "http://127.0.0.1:7890"
    assert cfg.clash_secret == "file-secret"
    assert cfg.mask_ip is True
    assert cfg.fallback_interval_sec == 240.0
    summary = cfg.safe_summary()
    assert summary["clash_secret_configured"] is True
    assert "file-secret" not in json.dumps(summary)
