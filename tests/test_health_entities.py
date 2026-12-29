"""Health-section entities: OC counters, codec utilization, throttle binary.

The agent's ``health`` section is capability-shaped (present only when the
board has the hwmon/thermal/NVML pieces), so every assertion here is
presence-driven: entities exist exactly while the section does.
"""

from __future__ import annotations

from typing import Any

from homeassistant.core import HomeAssistant
from pytest_homeassistant.test_util.aiohttp import (
    AiohttpClientMocker,
)

from custom_components.jolt.transport import parse_status_payload
from tests.test_entities import (
    DEVICE_ID,
    _enable_detail_sensors,
    _registry_entries,
    _setup_entry,
    _state,
    full_jtop_status_payload,
)

HEALTH: dict[str, Any] = {
    "oc": {
        "hwmon": "hwmon4",
        "counters": {"oc1": 0, "oc3": 5693534},
        "throttle_enabled": {"oc1": False, "oc3": True},
    },
    "trip_zones": [
        {
            "zone": "cpu",
            "temp_c": 48.5,
            "trip_c": 90.0,
            "trip_type": "hot",
            "above": False,
        }
    ],
    "throttle_active": False,
    "fans": [{"hwmon": "pwmfan", "id": "pwm1", "duty_pct": 42.75, "mode_raw": 1}],
    "rails_ma": [{"hwmon": "ina3221", "channel": "1", "current_ma": 240}],
    "codec": {"encoder": {"pct": 12.5, "window_us": 1000}, "decoder": {"pct": 3.0}},
}


def _payload_with_health(**health_overrides: Any) -> dict[str, Any]:
    payload = full_jtop_status_payload()
    health = {**HEALTH, **health_overrides}
    payload["sections"] = {**payload["sections"], "health": health}
    return payload


async def _setup_with_health(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker):
    return await _setup_entry(
        hass, aioclient_mock, status_payload=_payload_with_health()
    )


async def test_oc_counter_and_codec_sensors_created(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    entry = await _setup_with_health(hass, aioclient_mock)
    await _enable_detail_sensors(
        hass, entry, "codec_encoder_utilization", "codec_decoder_utilization"
    )

    oc3 = _state(hass, entry, "oc_oc3_events")
    assert oc3 is not None
    assert float(oc3.state) == 5693534.0
    assert oc3.attributes["throttle_enabled"] is True

    oc1 = _state(hass, entry, "oc_oc1_events")
    assert oc1 is not None
    assert float(oc1.state) == 0.0
    assert oc1.attributes["throttle_enabled"] is False

    encoder = _state(hass, entry, "codec_encoder_utilization")
    assert encoder is not None
    assert float(encoder.state) == 12.5
    assert encoder.attributes["unit_of_measurement"] == "%"
    assert encoder.attributes["sample_period_us"] == 1000

    decoder = _state(hass, entry, "codec_decoder_utilization")
    assert decoder is not None
    assert float(decoder.state) == 3.0


async def test_no_health_section_no_entities(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """The default fixture payload carries no health — none may register."""
    entry = await _setup_entry(hass, aioclient_mock)
    registry = _registry_entries(hass, entry)
    health_ids = {k: v for k, v in registry.items() if "-oc_" in k or "codec_" in k}
    assert health_ids == {}
    assert f"{DEVICE_ID}-throttle_active" not in registry


async def test_throttle_binary_follows_the_section(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    entry = await _setup_with_health(hass, aioclient_mock)
    reg = _registry_entries(hass, entry).get(f"{DEVICE_ID}-throttle_active")
    assert reg is not None
    binary = _state(hass, entry, "throttle_active")
    assert binary is not None
    assert binary.state == "off"  # fixture throttle_active False

    # Flip the flag on a push — no reload.
    coordinator = entry.runtime_data.coordinator
    snapshot = parse_status_payload(_payload_with_health(throttle_active=True))
    coordinator.async_set_updated_data(snapshot)
    await hass.async_block_till_done()
    binary = _state(hass, entry, "throttle_active")
    assert binary is not None
    assert binary.state == "on"

    # Section gone → entity removed from the registry, not frozen.
    snapshot = parse_status_payload(full_jtop_status_payload())
    coordinator.async_set_updated_data(snapshot)
    await hass.async_block_till_done()
    assert f"{DEVICE_ID}-throttle_active" not in _registry_entries(hass, entry)


async def test_health_sensors_disappear_with_the_section(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    entry = await _setup_with_health(hass, aioclient_mock)
    assert _state(hass, entry, "oc_oc3_events") is not None

    coordinator = entry.runtime_data.coordinator
    snapshot = parse_status_payload(full_jtop_status_payload())
    coordinator.async_set_updated_data(snapshot)
    await hass.async_block_till_done()

    registry = _registry_entries(hass, entry)
    assert f"{DEVICE_ID}-oc_oc3_events" not in registry
    assert f"{DEVICE_ID}-codec_encoder_utilization" not in registry
    # Unrelated entities survive.
    assert _state(hass, entry, "cpu_utilization") is not None


async def test_oc_sensor_without_throttle_map_omits_attribute(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    entry = await _setup_entry(
        hass,
        aioclient_mock,
        status_payload=_payload_with_health(oc={"counters": {"oc2": 7}}),
    )
    oc2 = _state(hass, entry, "oc_oc2_events")
    assert oc2 is not None
    assert float(oc2.state) == 7.0
    assert "throttle_enabled" not in oc2.attributes
