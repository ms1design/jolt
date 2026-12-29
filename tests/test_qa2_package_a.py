"""Package A — the nine acceptance items (0–8).

Each test pins one acceptance criterion; the harness is the
established mocked-agent pattern of ``tests/test_control_entities.py``
(same helpers, imported — no new fixture infrastructure).

- item 0: a successful control POST clears the ``control_failed`` repair
  issue (a stale 503 from a dead mechanism must not outlive the fix).
- item 1: cpu utilization rows carry the suggested display precision.
- item 2: the cpu governor sensor is a DIAGNOSTIC row.
- item 3: reboot_required is default-enabled (a healthy device shows a
  real ``off``) and legacy integration-disabled entries are healed.
- item 4: agent_connected is a DIAGNOSTIC row (link health).
- items 7/8: the fan preset catalog comes from the served profile list,
  and turn-off never writes 0% — it reverts to the device default.
"""

from __future__ import annotations

from homeassistant.components.fan import FanEntityFeature
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from pytest_homeassistant.test_util.aiohttp import (
    AiohttpClientMocker,
)

from custom_components.jolt.const import DOMAIN
from tests.test_control_entities import (
    DEVICE_ID,
    ORIN_CAPS,
    _ack,
    _fan_payload,
    _push_snapshot,
    _setup_orin,
    control_posts,
    mock_control,
)
from tests.test_entities import _enable_detail_sensors, _entity_id, _registry_entries

# ------------------------------------------------------- item 0: issue clear --


async def test_control_success_clears_the_control_failed_issue(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """failure raises the repair issue, success deletes it.

    The issue key is device-scoped and shared across controls, so any
    later successful POST is the proof that clears it (the mocked
    mocker serves the first registered match — two controls, two URLs).
    """
    entry = await _setup_orin(hass, aioclient_mock)
    switch_id = _entity_id(hass, entry, "jetson_clocks_switch")
    assert switch_id is not None

    mock_control(
        aioclient_mock,
        "jetson_clocks",
        status=503,
        json={
            "code": "unavailable",
            "message": "sudo: a password is required",
            "retryable": True,
        },
    )
    await hass.services.async_call(
        "switch", "turn_on", {"entity_id": switch_id}, blocking=True
    )
    issue = ir.async_get(hass).async_get_issue(DOMAIN, f"control_failed_{DEVICE_ID}")
    assert issue is not None
    assert issue.translation_key == "control_failed"

    # The mechanism comes back: a successful POST clears the issue.
    mock_control(aioclient_mock, "drop_caches", json=_ack("drop_caches"))
    await hass.services.async_call(
        "button",
        "press",
        {"entity_id": _entity_id(hass, entry, "drop_cache")},
        blocking=True,
    )
    assert (
        ir.async_get(hass).async_get_issue(DOMAIN, f"control_failed_{DEVICE_ID}")
        is None
    )


# -------------------------------------------- items 1/2/4: sensor attributes --


async def test_cpu_rows_carry_display_precision(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """the precision suggestion lands in the registry options."""
    entry = await _setup_orin(hass, aioclient_mock)
    await _enable_detail_sensors(hass, entry, "cpu_core_0_utilization")
    entries = _registry_entries(hass, entry)
    for suffix in ("cpu_utilization", "cpu_core_0_utilization"):
        reg = entries[f"{DEVICE_ID}-{suffix}"]
        assert reg.entity_id is not None
        options = reg.options.get("sensor", {})
        assert options.get("suggested_display_precision") == 1, suffix


async def test_governor_and_agent_connected_are_diagnostic(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """The governor + link-health rows join the diagnostic set."""
    entry = await _setup_orin(hass, aioclient_mock)
    registry = er.async_get(hass)
    entries = _registry_entries(hass, entry)
    for suffix in ("cpu_governor", "agent_connected"):
        reg = entries[f"{DEVICE_ID}-{suffix}"]
        assert reg.entity_id is not None
        entity = registry.async_get(reg.entity_id)
        assert entity is not None
        assert entity.entity_category is EntityCategory.DIAGNOSTIC, suffix


# ------------------------------------------------- item 3: reboot_required --


async def test_reboot_required_is_default_enabled(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """a healthy device shows a real ``off`` row, not a hidden one.

    Consolidation round item 2: the row is DIAGNOSTIC — and stays ENABLED
    (category ≠ visibility).
    """
    entry = await _setup_orin(hass, aioclient_mock)
    reg = _registry_entries(hass, entry)[f"{DEVICE_ID}-reboot_required"]
    assert reg.disabled_by is None
    assert reg.entity_id is not None
    entity = er.async_get(hass).async_get(reg.entity_id)
    assert entity is not None
    assert entity.entity_category is EntityCategory.DIAGNOSTIC
    state = hass.states.get(reg.entity_id)
    assert state is not None
    assert state.state == "off"  # the flag always has a real value


async def test_legacy_disabled_reboot_required_is_healed(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """registries created while it was default-disabled heal.

    HA never re-evaluates ``enabled_default`` on an existing entry, so the
    setup-time migration flips integration-disabled ``-reboot_required``
    rows back on (user-disabled rows stay untouched).
    """
    entry = await _setup_orin(hass, aioclient_mock)
    registry = er.async_get(hass)
    legacy = _registry_entries(hass, entry)[f"{DEVICE_ID}-reboot_required"]
    assert legacy.entity_id is not None
    registry.async_update_entity(
        legacy.entity_id, disabled_by=er.RegistryEntryDisabler.INTEGRATION
    )

    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()

    healed = registry.async_get(legacy.entity_id)
    assert healed is not None and healed.disabled_by is None


# ------------------------------------------------------- items 7/8: the fan --


async def test_fan_preset_modes_come_from_the_served_catalog(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """the agent-served profile list becomes the preset catalog."""
    entry = await _setup_orin(hass, aioclient_mock)
    fan_id = _entity_id(hass, entry, "fan")
    assert fan_id is not None
    payload = _fan_payload(ORIN_CAPS, speed=[35.0], profile="balanced")
    payload["sections"]["fan"]["pwmfan"]["profiles"] = [
        "cool",
        "balanced",
        "max",
        "manual",
    ]
    await _push_snapshot(hass, entry, payload)
    state = hass.states.get(fan_id)
    assert state is not None
    # the served catalog first; the sticky accumulation (``quiet`` from the
    # setup payload's fan section) still rides along
    assert state.attributes["preset_modes"] == [
        "balanced",
        "cool",
        "manual",
        "max",
        "quiet",
    ]
    assert state.attributes["preset_mode"] == "balanced"


async def test_fan_turn_off_reverts_to_default_never_zero(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """off/on route to ``{"mode": "default"}`` — no 0% write."""
    entry = await _setup_orin(hass, aioclient_mock)
    fan_id = _entity_id(hass, entry, "fan")
    assert fan_id is not None
    state = hass.states.get(fan_id)
    assert state is not None
    features = state.attributes["supported_features"]
    assert features & FanEntityFeature.TURN_OFF
    assert features & FanEntityFeature.TURN_ON

    mock_control(aioclient_mock, "fan", json=_ack("fan", mode="default"))
    await hass.services.async_call(
        "fan", "turn_off", {"entity_id": fan_id}, blocking=True
    )
    assert control_posts(aioclient_mock, "fan") == [{"mode": "default"}]

    # A 0 percentage must never reach the wire as a speed write.
    await hass.services.async_call(
        "fan", "set_percentage", {"entity_id": fan_id, "percentage": 0}, blocking=True
    )
    assert control_posts(aioclient_mock, "fan") == [
        {"mode": "default"},
        {"mode": "default"},
    ]

    # Bare turn_on resumes the device default too (never a blind 100%).
    await hass.services.async_call(
        "fan", "turn_on", {"entity_id": fan_id}, blocking=True
    )
    assert control_posts(aioclient_mock, "fan") == [
        {"mode": "default"},
        {"mode": "default"},
        {"mode": "default"},
    ]


async def test_fan_turn_on_with_arguments_keeps_dedicated_flows(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """turn_on(preset/percentage) routes through the setters."""
    entry = await _setup_orin(hass, aioclient_mock)
    fan_id = _entity_id(hass, entry, "fan")
    assert fan_id is not None
    mock_control(aioclient_mock, "fan", json=_ack("fan", mode="profile", value="quiet"))
    await hass.services.async_call(
        "fan",
        "turn_on",
        {"entity_id": fan_id, "preset_mode": "quiet"},
        blocking=True,
    )
    mock_control(aioclient_mock, "fan", json=_ack("fan", mode="speed", value=55))
    await hass.services.async_call(
        "fan",
        "turn_on",
        {"entity_id": fan_id, "percentage": 55},
        blocking=True,
    )
    assert control_posts(aioclient_mock, "fan") == [
        {"mode": "profile", "value": "quiet"},
        {"mode": "speed", "value": 55},
    ]
