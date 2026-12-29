"""Tests for the sysfs/hwmon health collectors (fake trees, no /sys)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from jolt_agent.providers import sysfs_health


def _seed_tree(root: Path) -> tuple[Path, Path]:
    """soctherm + pwmfan hwmon, an ina3221, one hot thermal zone."""
    sysdir = root / "sys"
    soctherm = sysdir / "class" / "hwmon" / "hwmon0"
    soctherm.mkdir(parents=True, exist_ok=True)
    (soctherm / "name").write_text("soctherm_oc\n")
    (soctherm / "oc1_event_cnt").write_text("0\n")
    (soctherm / "oc3_event_cnt").write_text("5693534\n")
    (soctherm / "oc1_throt_en").write_text("0\n")
    (soctherm / "oc3_throt_en").write_text("1\n")

    pwmfan = sysdir / "class" / "hwmon" / "hwmon1"
    pwmfan.mkdir(parents=True, exist_ok=True)
    (pwmfan / "name").write_text("pwmfan\n")
    (pwmfan / "pwm1").write_text("123\n")
    (pwmfan / "pwm1_enable").write_text("1\n")

    ina = sysdir / "class" / "hwmon" / "hwmon2"
    ina.mkdir(parents=True, exist_ok=True)
    (ina / "name").write_text("ina3221\n")
    (ina / "curr1_input").write_text("240000\n")
    (ina / "curr1_max").write_text("8190000\n")

    zone = sysdir / "devices" / "virtual" / "thermal" / "thermal_zone0"
    zone.mkdir(parents=True, exist_ok=True)
    (zone / "type").write_text("CPU-therm\n")
    (zone / "temp").write_text("95000\n")  # 95 C — above the 90 C trip
    (zone / "trip_point_0_temp").write_text("90000\n")
    (zone / "trip_point_0_type").write_text("critical\n")
    return soctherm, ina


def test_collect_full_tree(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _seed_tree(tmp_path)
    monkeypatch.setattr(sysfs_health, "SYSFS", str(tmp_path / "sys"))

    payload = sysfs_health.collect()
    assert payload["oc"]["counters"] == {"oc1": 0, "oc3": 5693534}
    assert payload["oc"]["throttle_enabled"] == {"oc1": False, "oc3": True}

    hot = next(z for z in payload["trip_zones"] if z["zone"] == "CPU-therm")
    assert hot["temp_c"] == 95.0
    assert hot["trip_c"] == 90.0
    assert hot["above"] is True
    assert payload["throttle_active"] is True

    fan = next(f for f in payload["fans"] if f["hwmon"] == "pwmfan")
    assert fan["duty_pct"] == pytest.approx(48.24, abs=0.01)
    assert fan["mode_raw"] == 1

    rail = next(r for r in payload["rails_ma"] if r["channel"] == "1")
    assert rail["current_ma"] == 240000
    assert rail["max_ma"] == 8190000
    json.dumps(payload)


def test_collect_empty_tree_is_none(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "sys").mkdir()
    monkeypatch.setattr(sysfs_health, "SYSFS", str(tmp_path / "sys"))
    # the codec probe is NVML/jtop-derived, not sysfs — neutralize it so the
    # assertion stays about the tree alone on hosts where jetson_stats exists
    monkeypatch.setattr(sysfs_health, "_collect_codec", lambda: None)
    assert sysfs_health.collect() is None


def test_collect_partial_tree_omits_empty_blocks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # pwmfan only — no soctherm, no ina, no thermal zones.
    pwmfan = tmp_path / "sys" / "class" / "hwmon" / "hwmon0"
    pwmfan.mkdir(parents=True)
    (pwmfan / "name").write_text("pwmfan\n")
    (pwmfan / "pwm1").write_text("200\n")
    monkeypatch.setattr(sysfs_health, "SYSFS", str(tmp_path / "sys"))

    payload = sysfs_health.collect()
    assert "oc" not in payload
    assert "trip_zones" not in payload
    assert "throttle_active" not in payload
    assert "rails_ma" not in payload
    assert payload["fans"][0]["duty_pct"] == pytest.approx(78.43, abs=0.01)


def test_collect_trip_zones_drops_offline_sentinels(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Negative / zero sysfs thermal reads are offline sentinels, not temps."""
    zone_dir = tmp_path / "sys" / "devices" / "virtual" / "thermal"
    for name, temp in (("neg", "-256000"), ("zero", "0")):
        zone = zone_dir / f"thermal_zone_{name}"
        zone.mkdir(parents=True)
        (zone / "type").write_text(f"{name}-therm\n")
        (zone / "temp").write_text(f"{temp}\n")
        (zone / "trip_point_0_temp").write_text("90000\n")
        (zone / "trip_point_0_type").write_text("critical\n")
    live = zone_dir / "thermal_zone_live"
    live.mkdir(parents=True)
    (live / "type").write_text("CPU-therm\n")
    (live / "temp").write_text("95000\n")
    (live / "trip_point_0_temp").write_text("90000\n")
    (live / "trip_point_0_type").write_text("critical\n")
    monkeypatch.setattr(sysfs_health, "SYSFS", str(tmp_path / "sys"))
    monkeypatch.setattr(sysfs_health, "_collect_codec", lambda: None)

    payload = sysfs_health.collect()
    zones = payload["trip_zones"]
    assert [zone["zone"] for zone in zones] == ["CPU-therm"]
    assert zones[0]["temp_c"] == 95.0


def test_collect_caches_until_clear_seam(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Repeated frames within the TTL reuse one sysfs pass; clear_cache()
    (and a SYSFS root change) forces a fresh read."""
    _seed_tree(tmp_path)
    monkeypatch.setattr(sysfs_health, "SYSFS", str(tmp_path / "sys"))
    monkeypatch.setattr(sysfs_health, "_collect_codec", lambda: None)
    sysfs_health.clear_cache()

    first = sysfs_health.collect(max_age=5.0)
    assert first is not None
    pwm = tmp_path / "sys" / "class" / "hwmon" / "hwmon1" / "pwm1"
    pwm.write_text("200\n")

    cached = sysfs_health.collect(max_age=5.0)
    assert cached is first  # same cached payload object
    assert cached["fans"][0]["duty_pct"] == first["fans"][0]["duty_pct"]

    sysfs_health.clear_cache()
    fresh = sysfs_health.collect(max_age=5.0)
    assert fresh is not None and fresh is not first
    assert fresh["fans"][0]["duty_pct"] != first["fans"][0]["duty_pct"]


def test_collect_ttl_bypass_and_sysfs_root_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root_a = tmp_path / "a"
    _seed_tree(root_a)
    monkeypatch.setattr(sysfs_health, "SYSFS", str(root_a / "sys"))
    monkeypatch.setattr(sysfs_health, "_collect_codec", lambda: None)
    sysfs_health.clear_cache()

    first = sysfs_health.collect(max_age=5.0)
    assert first is not None
    pwm_a = root_a / "sys" / "class" / "hwmon" / "hwmon1" / "pwm1"
    pwm_a.write_text("200\n")
    bypass = sysfs_health.collect(max_age=0.0)
    assert bypass is not None and bypass is not first
    assert bypass["fans"][0]["duty_pct"] != first["fans"][0]["duty_pct"]

    root_b = tmp_path / "b"
    _seed_tree(root_b)
    (root_b / "sys" / "class" / "hwmon" / "hwmon1" / "pwm1").write_text("50\n")
    monkeypatch.setattr(sysfs_health, "SYSFS", str(root_b / "sys"))
    second = sysfs_health.collect(max_age=5.0)
    assert second is not None and second is not first
    assert second["fans"][0]["duty_pct"] != first["fans"][0]["duty_pct"]
