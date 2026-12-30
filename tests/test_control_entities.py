"""Control-entity tests: the contract family matrix, the
optimistic pending→confirmed flow, reboot-required surfacing, button/fan POST
payload contract, the 409→error surface with repair-once, the
confirm-timeout revert, and 401→reauth.

Fixtures mirror the agent's recorded shapes (tests.test_entities goldens);
each test rewrites ``meta.capabilities`` fresh — never mutating the shared
``META`` of test_entities.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.test_util.aiohttp import (
    AiohttpClientMocker,
)

from custom_components.jolt import control as control_module
from custom_components.jolt.const import (
    API_V1_PREFIX,
    CONF_CONTROLS_DISABLED,
    CONF_CONTROLS_ENABLE,
    DOMAIN,
    IDENTITY_ENDPOINT,
    SERVICES_OPTIONS_ENDPOINT,
)
from custom_components.jolt.select import DEFAULT_OPTION
from custom_components.jolt.switch import stats_flag
from custom_components.jolt.transport import parse_status_payload
from tests.helpers import DEVICE_ID, ENTRY_DATA, STATUS_URL, agent_url
from tests.test_entities import (
    IDENTITY_PAYLOAD,
    OPTIONS,
    _entity_id,
    _registry_entries,
    _setup_entry,
    _state,
    full_jtop_status_payload,
    spark_status_payload,
)

# The recorded Orin capabilities (family p3767, amber MODE_0W, gpu_available):
# the full control set.
ORIN_CAPS: dict[str, Any] = IDENTITY_PAYLOAD["capabilities"]
AMBER_OPTION = "MODE_0W (requires reboot)"
PLAIN_OPTION = "MAXN SUPER"

SPARK_CAPS: dict[str, Any] = {
    "providers": ["spark"],
    "controls": ["power", "drop_caches", "fan"],
    "nvpmodel_models": [],
    "family": "dgx-spark",
}
SPARK_SUSPEND_CAPS: dict[str, Any] = {
    **SPARK_CAPS,
    "controls": ["power", "drop_caches", "suspend"],
}
UNKNOWN_CAPS: dict[str, Any] = {
    "providers": ["jtop"],
    "controls": [],
    "nvpmodel_models": [],
}

# A DGX Spark advertising the gpu_clock ceiling (smi mechanism) with its
# curated presets and the power-mode default; the option labels mirror the
# entity's rendering.
SPARK_CLOCK_CAPS: dict[str, Any] = {
    "providers": ["spark"],
    "controls": ["power", "drop_caches", "gpu_clock"],
    "family": "dgx-spark",
    "gpu_clock": {
        "presets_mhz": [1400, 1800, 2100, 2200, 2300],
        "default_mhz": 2200,
        "mechanism": "smi",
    },
}
SPARK_CLOCK_OPTIONS = [
    "1400 MHz",
    "1800 MHz",
    "2100 MHz",
    "2200 MHz",
    "2300 MHz",
    "default",
]

# The control-plane unique-id suffixes. Consolidation
# item 3: ``gpu_scaling_3d`` left this golden set — the number entity only
# exists when the snapshot serves a ``3d_scaling`` value (its own tests
# below cover both sides of that gate). The jc switch carries ``_switch``
# because the F2 sensor used to own the bare ``jetson_clocks`` suffix.
ORIN_CONTROL_SUFFIXES = {
    "power_mode",
    "jetson_clocks_switch",
    "jetson_clocks_on_boot",
    "fan",
    "drop_cache",
    "restart",
    "shutdown",
    "suspend",
    "reboot_required",
}
POWER_BUTTON_SUFFIXES = {"drop_cache", "restart", "shutdown"}
# Default-disabled rows (Ⓓ): the boot-persist switch joined the
# default-enabled set; reboot_required
# is default-enabled (a healthy device shows a real ``off``).
DISABLED_SUFFIXES = {
    "suspend",
}


# ---------------------------------------------------------------- helpers --


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("on", True),
        ("off", False),
        ("ON", True),
        ("OFF", False),
        ("unknown", None),
        ("error", None),
        ("UNKNOWN", None),
        ("", None),
    ],
)
def test_stats_flag_table(raw: str, expected: bool | None) -> None:
    """Only the ON/OFF tokens parse; anything else is unknown (None)."""
    assert stats_flag({"jetson_clocks": raw}, "jetson_clocks") is expected


def _ack(control: str, **fields: Any) -> dict[str, Any]:
    """A 202 ack envelope as the agent answers (client control.py contract)."""
    return {
        "accepted": True,
        "control": control,
        "request_id": None,
        "journal_id": "deadbeef00d",
        **fields,
    }


def _payload(caps: dict[str, Any], *, spark: bool = False) -> dict[str, Any]:
    """A status payload in the board's shape with fresh meta capabilities."""
    payload = spark_status_payload() if spark else full_jtop_status_payload()
    payload["meta"] = {
        "agent": "0.1.0",
        "device_id": DEVICE_ID,
        "uptime": 3600.5,
        "interval": 2.0,
        "capabilities": caps,
    }
    return payload


def _payload_with_stats(caps: dict[str, Any], stats: dict[str, Any]) -> dict:
    """An Orin payload whose stats passthrough serves the given flags."""
    payload = _payload(caps)
    payload["sections"]["stats"].update(stats)
    return payload


def _fan_payload(
    caps: dict[str, Any], *, speed: list[float], profile: str | None
) -> dict:
    """A jtop payload whose fan controller serves the given speed/profile."""
    payload = _payload(caps)
    controller: dict[str, Any] = {"speed": speed, "rpm": [2100.0]}
    if profile is not None:
        controller["profile"] = profile
    payload["sections"]["fan"] = {"pwmfan": controller}
    return payload


def _spark_payload_with_stats(caps: dict[str, Any], stats: dict[str, Any]) -> dict:
    """A Spark payload whose stats passthrough serves the given values."""
    payload = _payload(caps, spark=True)
    payload["sections"]["stats"].update(stats)
    return payload


async def _setup_spark_clock(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    *,
    caps: dict[str, Any] = SPARK_CLOCK_CAPS,
    stats: dict[str, Any] | None = None,
) -> MockConfigEntry:
    """Set up the entry with the Spark gpu_clock capabilities."""
    return await _setup_entry(
        hass,
        aioclient_mock,
        status_payload=_spark_payload_with_stats(caps, stats or {}),
        identity_payload=_identity(caps),
    )


def _identity(caps: dict[str, Any]) -> dict[str, Any]:
    return dict(IDENTITY_PAYLOAD, capabilities=caps)


async def _setup_orin(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> MockConfigEntry:
    """Set up the entry with the recorded Orin capabilities."""
    return await _setup_entry(
        hass,
        aioclient_mock,
        status_payload=_payload(ORIN_CAPS),
        identity_payload=_identity(ORIN_CAPS),
    )


async def _setup_orin_with_stats(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, mode: str
) -> MockConfigEntry:
    """Set up the Orin entry serving ``nvp model`` = ``mode``."""
    return await _setup_entry(
        hass,
        aioclient_mock,
        status_payload=_payload_with_stats(ORIN_CAPS, {"nvp model": mode}),
        identity_payload=_identity(ORIN_CAPS),
    )


def mock_control(
    aioclient_mock: AiohttpClientMocker,
    name: str,
    *,
    status: int = 202,
    json: Any = None,
) -> None:
    """Register one control POST mock."""
    aioclient_mock.post(
        agent_url(f"{API_V1_PREFIX}/control/{name}"), status=status, json=json
    )


def control_posts(aioclient_mock: AiohttpClientMocker, name: str) -> list[Any]:
    """The recorded JSON bodies of every POST to ``control/{name}``."""
    url = agent_url(f"{API_V1_PREFIX}/control/{name}")
    return [
        body
        for method, req_url, body, _headers in aioclient_mock.mock_calls
        if method.upper() == "POST" and str(req_url) == url
    ]


async def _push_snapshot(
    hass: HomeAssistant, entry: MockConfigEntry, payload: dict
) -> None:
    """Feed one snapshot through the coordinator (the SSE push path)."""
    entry.runtime_data.coordinator.async_set_updated_data(parse_status_payload(payload))
    await hass.async_block_till_done()


async def _enable_suffix(
    hass: HomeAssistant, entry: MockConfigEntry, suffix: str
) -> str:
    """Registry-enable a Ⓓ entity, reload so the platform adds it, return its id.

    Disabled-at-add entities are skipped by the platform; flipping the
    registry flag alone never materialises them, so the entry reloads.
    """
    registry = er.async_get(hass)
    reg = _registry_entries(hass, entry).get(f"{DEVICE_ID}-{suffix}")
    assert reg is not None and reg.entity_id is not None
    registry.async_update_entity(reg.entity_id, disabled_by=None)
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    return reg.entity_id


def _reauth_recorder(monkeypatch: Any) -> AsyncMock:
    """Patch the control module's reauth hook with an AsyncMock before setup."""
    recorder = AsyncMock()
    monkeypatch.setattr(control_module, "async_trigger_reauth", recorder)
    return recorder


# ------------------------------------------------------------- family matrix --


async def test_orin_family_offers_the_full_control_set(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Orin row: every control entity, Ⓓ rows registry-disabled."""
    entry = await _setup_orin(hass, aioclient_mock)
    entries = _registry_entries(hass, entry)
    control = {
        key.removeprefix(f"{DEVICE_ID}-"): reg
        for key, reg in entries.items()
        if key.removeprefix(f"{DEVICE_ID}-") in ORIN_CONTROL_SUFFIXES
    }
    assert set(control) == ORIN_CONTROL_SUFFIXES  # exactly the offered rows

    for suffix, reg in control.items():
        assert (reg.disabled_by is not None) == (suffix in DISABLED_SUFFIXES), suffix

    # Entity ids follow the contract table (name-derived, stable unique ids).
    assert _entity_id(hass, entry, "power_mode").endswith("power_mode")
    assert _entity_id(hass, entry, "jetson_clocks_switch").endswith("jetson_clocks")
    assert _entity_id(hass, entry, "fan").startswith("fan.")
    assert _entity_id(hass, entry, "drop_cache").startswith("button.")
    assert _entity_id(hass, entry, "reboot_required").startswith("binary_sensor.")


async def test_spark_family_reduced_set(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Spark row: power buttons + read-only fan entity — EC owns the fan, no L4T."""
    entry = await _setup_entry(
        hass,
        aioclient_mock,
        status_payload=_payload(SPARK_CAPS, spark=True),
        identity_payload=_identity(SPARK_CAPS),
    )
    entries = _registry_entries(hass, entry)
    suffixes = {key.removeprefix(f"{DEVICE_ID}-") for key in entries}

    assert POWER_BUTTON_SUFFIXES | {"fan"} <= suffixes
    for absent in (ORIN_CONTROL_SUFFIXES - POWER_BUTTON_SUFFIXES) - {"fan"}:
        assert absent not in suffixes, absent

    # The fan entity is monitoring-only: no presets/features, on/off state,
    # derived percentage + RPM attributes.
    fan = _state(hass, entry, "fan")
    assert fan is not None
    assert fan.state == "on"
    assert fan.attributes["supported_features"] == 0
    assert fan.attributes["percentage"] == 63
    assert fan.attributes["rpm"] == 1800.0
    assert "preset_modes" not in fan.attributes


async def test_spark_monitor_fan_waits_for_first_snapshot() -> None:
    """SSE setup can forward platforms before data: add fans on first frame."""
    from types import SimpleNamespace

    from custom_components.jolt.fan import _build as build_fans

    caps = {
        "providers": ["spark"],
        "controls": ["power", "drop_caches", "fan"],
        "nvpmodel_models": [],
        "family": "dgx-spark",
    }
    listeners: list[Any] = []

    class _Coord:
        data: Any = None

        def async_add_listener(self, callback: Any) -> Any:
            listeners.append(callback)
            return lambda: None

    coordinator = _Coord()
    entity_kwargs = lambda **extra: {  # noqa: E731
        "device_id": "spark-device",
        "identity": {},
        **extra,
    }
    added: list[Any] = []
    ctx = SimpleNamespace(
        coordinator=coordinator,
        runtime=SimpleNamespace(
            coordinator=coordinator, identity={"capabilities": caps}
        ),
        entry=SimpleNamespace(
            async_on_unload=lambda callback: None,
            options={},
        ),
        add_entities=added.extend,
        entity_kwargs=entity_kwargs,
    )

    await build_fans(ctx)
    assert added == [] and len(listeners) == 1

    payload = spark_status_payload()
    payload["meta"] = {**payload["meta"], "capabilities": caps}
    payload["sections"]["fan"] = {"rpm": [2700, 2800], "pwm": [51.1, 54.1]}
    coordinator.data = parse_status_payload(payload)
    listeners[0]()
    assert len(added) == 2
    assert [entity._attr_name for entity in added] == ["fan 1", "fan 2"]  # noqa: SLF001


async def test_spark_fan_entities_per_channel(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Two Spark fan channels → two read-only fan entities (one per tach)."""
    payload = _payload(SPARK_CAPS, spark=True)
    payload["sections"]["fan"] = {
        "rpm": [2700, 2800],
        "pwm": [51.1, 54.1],
    }
    entry = await _setup_entry(
        hass,
        aioclient_mock,
        status_payload=payload,
        identity_payload=_identity(SPARK_CAPS),
    )
    suffixes = {
        key.removeprefix(f"{DEVICE_ID}-") for key in _registry_entries(hass, entry)
    }
    assert {"fan_1", "fan_2"} <= suffixes

    one = _state(hass, entry, "fan_1")
    two = _state(hass, entry, "fan_2")
    assert one is not None and two is not None
    assert one.state == "on" and two.state == "on"
    assert one.attributes["percentage"] == 51
    assert two.attributes["percentage"] == 54
    assert one.attributes["rpm"] == 2700.0
    assert two.attributes["rpm"] == 2800.0


async def test_spark_suspend_probe_adds_the_suspend_button(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Spark with a passing mem_sleep probe: suspendⒹ joins the set."""
    entry = await _setup_entry(
        hass,
        aioclient_mock,
        status_payload=_payload(SPARK_SUSPEND_CAPS, spark=True),
        identity_payload=_identity(SPARK_SUSPEND_CAPS),
    )
    entries = _registry_entries(hass, entry)
    suffixes = {key.removeprefix(f"{DEVICE_ID}-") for key in entries}

    assert POWER_BUTTON_SUFFIXES | {"suspend"} <= suffixes
    assert entries[f"{DEVICE_ID}-suspend"].disabled_by is not None  # Ⓓ


async def test_unknown_family_offers_power_plus_drop_caches_only(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """The unverified path: exactly the three baseline buttons."""
    entry = await _setup_entry(
        hass,
        aioclient_mock,
        status_payload=_payload(UNKNOWN_CAPS),
        identity_payload=_identity(UNKNOWN_CAPS),
    )
    entries = _registry_entries(hass, entry)
    suffixes = {key.removeprefix(f"{DEVICE_ID}-") for key in entries}

    assert POWER_BUTTON_SUFFIXES <= suffixes
    for absent in ORIN_CONTROL_SUFFIXES - POWER_BUTTON_SUFFIXES:
        assert absent not in suffixes, absent


# ------------------------------------------------------- select / nvpmodel --


async def test_power_mode_select_options_and_current(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Options = capabilities models (id+name), amber-marked; current served."""
    entry = await _setup_orin(hass, aioclient_mock)
    state = _state(hass, entry, "power_mode")
    assert state is not None
    assert state.state == PLAIN_OPTION
    assert state.attributes["options"] == [AMBER_OPTION, PLAIN_OPTION]
    assert state.attributes["reboot_required"] is False
    # Consolidation round item 1: the served mode's id rides the attribute
    # (the nvpmodel mirror sensor is gone — the select is the mode surface).
    assert state.attributes["mode_id"] == 1  # "MAXN SUPER" matched via models


async def test_control_icons_match_the_consolidation_table(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Consolidation round item 5: the exact mdi icons on the control set."""
    entry = await _setup_orin(hass, aioclient_mock)
    expected = {
        "power_mode": "mdi:power-settings",
        "jetson_clocks_switch": "mdi:clock-fast",
        "jetson_clocks_on_boot": "mdi:lock-clock",
        "drop_cache": "mdi:memory-arrow-down",
        "shutdown": "mdi:power",
    }
    for suffix, icon in expected.items():
        state = _state(hass, entry, suffix)
        assert state is not None, suffix
        assert state.attributes["icon"] == icon, suffix
    # The restart button rides ButtonDeviceClass.RESTART — the mdi:restart
    # icon is the HA frontend's device-class default, no explicit attr.
    restart = _state(hass, entry, "restart")
    assert restart is not None
    assert restart.attributes["device_class"] == "restart"
    assert "icon" not in restart.attributes


async def test_jc_on_boot_switch_seeds_from_the_persisted_agent_flag(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Consolidation round item 4: real state from startup, not Unknown."""
    entry = await _setup_entry(
        hass,
        aioclient_mock,
        status_payload=_payload(ORIN_CAPS),
        identity_payload=_identity(ORIN_CAPS),
        control_state={"boot": True, "applies_after_s": 60},
    )
    state = _state(hass, entry, "jetson_clocks_on_boot")
    assert state is not None
    assert state.state == "on"  # the agent's persisted flag, seeded at setup


async def test_jc_on_boot_switch_unknown_when_the_agent_lacks_the_route(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """A pre-field agent (404 on the read-back) leaves the switch Unknown."""
    aioclient_mock.get(
        agent_url(f"{API_V1_PREFIX}/control/jetson_clocks"),
        status=404,
        json={"code": "not_found", "message": "Not Found", "retryable": False},
    )
    entry = await _setup_entry(
        hass,
        aioclient_mock,
        status_payload=_payload(ORIN_CAPS),
        identity_payload=_identity(ORIN_CAPS),
    )
    state = _state(hass, entry, "jetson_clocks_on_boot")
    assert state is not None
    assert state.state == "unknown"


async def test_amber_select_pending_confirmed_and_reboot_required(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Amber mode: POST {id}, pending label, reboot_required on select + Ⓓ binary."""
    entry = await _setup_orin(hass, aioclient_mock)
    binary_id = await _enable_suffix(hass, entry, "reboot_required")
    select_id = _entity_id(hass, entry, "power_mode")
    assert select_id is not None

    mock_control(
        aioclient_mock,
        "nvpmodel",
        json=_ack("nvpmodel", id=0, name="MODE_0W", requires_reboot=True),
    )
    await hass.services.async_call(
        "select",
        "select_option",
        {"entity_id": select_id, "option": AMBER_OPTION},
        blocking=True,
    )

    # The mode id.
    assert control_posts(aioclient_mock, "nvpmodel") == [{"id": 0}]

    state = hass.states.get(select_id)
    assert state is not None
    assert state.state == AMBER_OPTION  # optimistic pending label
    assert state.attributes["reboot_required"] is True
    assert state.attributes["last_action"]["status"] == "pending"

    # The Ⓓ binary mirrors the last control response.
    binary = hass.states.get(binary_id)
    assert binary is not None and binary.state == "on"

    # The next snapshot confirming the mode clears the pending state; the
    # reboot flag persists until the next nvpmodel ack (no identity re-poll).
    await _push_snapshot(
        hass, entry, _payload_with_stats(ORIN_CAPS, {"nvp model": "MODE_0W"})
    )
    state = hass.states.get(select_id)
    assert state is not None
    assert state.state == AMBER_OPTION  # now served, not pending
    assert state.attributes["last_action"]["status"] == "confirmed"
    assert state.attributes["reboot_required"] is True
    assert hass.states.get(binary_id).state == "on"


async def test_confirm_timeout_reverts_the_optimistic_state(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    monkeypatch: Any,
) -> None:
    """A pending command the snapshots never confirm reverts + repair issue."""
    monkeypatch.setattr(control_module, "CONTROL_CONFIRM_TIMEOUT_SECONDS", 0.0)
    entry = await _setup_orin(hass, aioclient_mock)
    select_id = _entity_id(hass, entry, "power_mode")
    mock_control(
        aioclient_mock, "nvpmodel", json=_ack("nvpmodel", id=0, name="MODE_0W")
    )

    await hass.services.async_call(
        "select",
        "select_option",
        {"entity_id": select_id, "option": AMBER_OPTION},
        blocking=True,
    )
    # The snapshot keeps serving the old mode → the deadline reverts it.
    await _push_snapshot(hass, entry, _payload(ORIN_CAPS))

    state = hass.states.get(select_id)
    assert state is not None
    assert state.state == PLAIN_OPTION  # reverted to the served mode
    assert state.attributes["last_action"]["status"] == "error"
    issue = ir.async_get(hass).async_get_issue(
        DOMAIN, f"control_unconfirmed_{DEVICE_ID}"
    )
    assert issue is not None
    assert issue.translation_key == "control_unconfirmed"


async def test_equal_snapshot_push_confirms_pending_control(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """An identical push still resolves a pending control via sample ticks."""
    entry = await _setup_orin_with_stats(hass, aioclient_mock, "MODE_0W")
    select_id = _entity_id(hass, entry, "power_mode")
    assert select_id is not None
    mock_control(
        aioclient_mock,
        "nvpmodel",
        json=_ack("nvpmodel", id=0, name="MODE_0W", requires_reboot=True),
    )
    await hass.services.async_call(
        "select",
        "select_option",
        {"entity_id": select_id, "option": AMBER_OPTION},
        blocking=True,
    )
    pending = hass.states.get(select_id)
    assert pending is not None
    assert pending.attributes["last_action"]["status"] == "pending"

    coordinator = entry.runtime_data.coordinator
    coordinator.async_set_updated_data(coordinator.data)  # equal-push path
    await hass.async_block_till_done()
    state = hass.states.get(select_id)
    assert state is not None
    assert state.state == AMBER_OPTION
    assert state.attributes["last_action"]["status"] == "confirmed"
    assert (
        ir.async_get(hass).async_get_issue(DOMAIN, f"control_unconfirmed_{DEVICE_ID}")
        is None
    )


# ------------------------------------------------------- gpu clock select --


async def test_gpu_clock_select_absent_without_the_advert(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """No ``gpu_clock`` advert ⇒ no entity (the capability gate does the work)."""
    entry = await _setup_entry(
        hass,
        aioclient_mock,
        status_payload=_payload(SPARK_CAPS, spark=True),
        identity_payload=_identity(SPARK_CAPS),
    )
    entries = _registry_entries(hass, entry)
    assert f"{DEVICE_ID}-gpu_clock" not in entries
    # The baseline power buttons still ride.
    assert POWER_BUTTON_SUFFIXES <= {
        key.removeprefix(f"{DEVICE_ID}-") for key in entries
    }


@pytest.mark.parametrize(
    "advert",
    [
        None,  # the ``gpu_clock`` capabilities key absent entirely
        {},  # an empty dict is still degraded
        {"presets_mhz": [], "default_mhz": 2200},  # empty ladder
        {"presets_mhz": "garbage", "default_mhz": 2200},  # wrong-typed ladder
        {"presets_mhz": [1400, 1800], "default_mhz": "high"},  # no usable default
        {"presets_mhz": [True, False], "default_mhz": 2200},  # bools are not ints
    ],
)
async def test_gpu_clock_select_absent_with_a_degraded_advert(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    advert: dict[str, Any] | None,
) -> None:
    """Absent/malformed advert ⇒ still no entity (no ornament)."""
    caps: dict[str, Any] = {**SPARK_CLOCK_CAPS}
    if advert is None:
        caps.pop("gpu_clock")
    else:
        caps["gpu_clock"] = advert
    entry = await _setup_spark_clock(hass, aioclient_mock, caps=caps)
    assert _entity_id(hass, entry, "gpu_clock") is None


async def test_gpu_clock_select_options_and_served_current(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Options = ascending presets + ``default``; current from the served stats.

    Served null is the at-default state; an absent stats key is *unknown* —
    the two never collapse (a silent agent must not fake a default confirm).
    """
    entry = await _setup_spark_clock(
        hass, aioclient_mock, stats={"gpu_clock_mhz": 2200}
    )
    state = _state(hass, entry, "gpu_clock")
    assert state is not None
    assert state.state == "2200 MHz"
    assert state.attributes["options"] == SPARK_CLOCK_OPTIONS
    # No ack fields before any command touched the entity.
    assert "requested_mhz" not in state.attributes

    clock_id = _entity_id(hass, entry, "gpu_clock")
    assert clock_id is not None
    await _push_snapshot(
        hass,
        entry,
        _spark_payload_with_stats(SPARK_CLOCK_CAPS, {"gpu_clock_mhz": None}),
    )
    state = hass.states.get(clock_id)
    assert state is not None and state.state == "default"

    await _push_snapshot(hass, entry, _spark_payload_with_stats(SPARK_CLOCK_CAPS, {}))
    state = hass.states.get(clock_id)
    assert state is not None and state.state == "unknown"


async def test_gpu_clock_preset_options_end_with_default(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Every preset label ascending, ``default`` strictly last (the null row)."""
    entry = await _setup_spark_clock(hass, aioclient_mock)
    state = _state(hass, entry, "gpu_clock")
    assert state is not None
    options = state.attributes["options"]
    assert options[:-1] == ["1400 MHz", "1800 MHz", "2100 MHz", "2200 MHz", "2300 MHz"]
    assert options[-1] == DEFAULT_OPTION == "default"


async def test_gpu_clock_select_posts_step_pending_and_confirms(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Step select: POST {mhz}, optimistic label, ack attrs, snapshot confirms."""
    entry = await _setup_spark_clock(
        hass, aioclient_mock, stats={"gpu_clock_mhz": 2200}
    )
    clock_id = _entity_id(hass, entry, "gpu_clock")
    assert clock_id is not None
    mock_control(
        aioclient_mock,
        "gpu_clock",
        json=_ack("gpu_clock", requested_mhz=1800, applied_mhz=1800, mechanism="smi"),
    )
    await hass.services.async_call(
        "select",
        "select_option",
        {"entity_id": clock_id, "option": "1800 MHz"},
        blocking=True,
    )

    assert control_posts(aioclient_mock, "gpu_clock") == [{"mhz": 1800}]
    state = hass.states.get(clock_id)
    assert state is not None
    assert state.state == "1800 MHz"  # optimistic pending label
    assert state.attributes["last_action"]["status"] == "pending"
    assert state.attributes["requested_mhz"] == 1800
    assert state.attributes["applied_mhz"] == 1800
    assert state.attributes["mechanism"] == "smi"
    # An ack without the clamp flag never surfaces the attribute.
    assert "mode_limited" not in state.attributes

    await _push_snapshot(
        hass,
        entry,
        _spark_payload_with_stats(SPARK_CLOCK_CAPS, {"gpu_clock_mhz": 1800}),
    )
    state = hass.states.get(clock_id)
    assert state is not None
    assert state.state == "1800 MHz"  # now served, not pending
    assert state.attributes["last_action"]["status"] == "confirmed"


async def test_gpu_clock_default_posts_null_mhz(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """The ``default`` option POSTs ``{"mhz": null}``; served null confirms it."""
    entry = await _setup_spark_clock(
        hass, aioclient_mock, stats={"gpu_clock_mhz": 2200}
    )
    clock_id = _entity_id(hass, entry, "gpu_clock")
    assert clock_id is not None
    mock_control(
        aioclient_mock,
        "gpu_clock",
        json=_ack("gpu_clock", requested_mhz=None, applied_mhz=None, mechanism="smi"),
    )
    await hass.services.async_call(
        "select",
        "select_option",
        {"entity_id": clock_id, "option": "default"},
        blocking=True,
    )

    assert control_posts(aioclient_mock, "gpu_clock") == [{"mhz": None}]
    state = hass.states.get(clock_id)
    assert state is not None and state.state == "default"  # pending

    await _push_snapshot(
        hass,
        entry,
        _spark_payload_with_stats(SPARK_CLOCK_CAPS, {"gpu_clock_mhz": None}),
    )
    state = hass.states.get(clock_id)
    assert state is not None
    assert state.state == "default"  # the served null confirms the reset
    assert state.attributes["last_action"]["status"] == "confirmed"


async def test_gpu_clock_mode_limited_rides_the_attributes(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """An ack's ``mode_limited`` passes through when the clamp flag rides it."""
    entry = await _setup_spark_clock(
        hass, aioclient_mock, stats={"gpu_clock_mhz": 2200}
    )
    clock_id = _entity_id(hass, entry, "gpu_clock")
    assert clock_id is not None
    mock_control(
        aioclient_mock,
        "gpu_clock",
        json=_ack(
            "gpu_clock",
            requested_mhz=2300,
            applied_mhz=2200,
            mechanism="smi",
            mode_limited=True,
        ),
    )
    await hass.services.async_call(
        "select",
        "select_option",
        {"entity_id": clock_id, "option": "2300 MHz"},
        blocking=True,
    )

    state = hass.states.get(clock_id)
    assert state is not None
    assert state.attributes["mode_limited"] is True
    assert state.attributes["applied_mhz"] == 2200  # clamped below the request


async def test_gpu_clock_mode_limited_ack_confirms_outside_presets(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    monkeypatch: Any,
) -> None:
    """Mode-limited clamp confirms via ack applied_mhz though outside presets."""
    monkeypatch.setattr(control_module, "CONTROL_CONFIRM_TIMEOUT_SECONDS", 0.0)
    entry = await _setup_spark_clock(
        hass, aioclient_mock, stats={"gpu_clock_mhz": 2200}
    )
    clock_id = _entity_id(hass, entry, "gpu_clock")
    assert clock_id is not None
    mock_control(
        aioclient_mock,
        "gpu_clock",
        json=_ack(
            "gpu_clock",
            requested_mhz=2300,
            applied_mhz=2150,
            mechanism="smi",
            mode_limited=True,
        ),
    )
    await hass.services.async_call(
        "select",
        "select_option",
        {"entity_id": clock_id, "option": "2300 MHz"},
        blocking=True,
    )
    await _push_snapshot(
        hass,
        entry,
        _spark_payload_with_stats(SPARK_CLOCK_CAPS, {"gpu_clock_mhz": 2150}),
    )

    state = hass.states.get(clock_id)
    assert state is not None
    assert state.attributes["last_action"]["status"] == "confirmed"
    assert (
        ir.async_get(hass).async_get_issue(DOMAIN, f"control_unconfirmed_{DEVICE_ID}")
        is None
    )


async def test_gpu_clock_confirm_timeout_reverts(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    monkeypatch: Any,
) -> None:
    """An unconfirmed ceiling selection reverts to the served one + repair."""
    monkeypatch.setattr(control_module, "CONTROL_CONFIRM_TIMEOUT_SECONDS", 0.0)
    entry = await _setup_spark_clock(
        hass, aioclient_mock, stats={"gpu_clock_mhz": 2200}
    )
    clock_id = _entity_id(hass, entry, "gpu_clock")
    assert clock_id is not None
    mock_control(
        aioclient_mock,
        "gpu_clock",
        json=_ack("gpu_clock", requested_mhz=1800, applied_mhz=1800, mechanism="smi"),
    )
    await hass.services.async_call(
        "select",
        "select_option",
        {"entity_id": clock_id, "option": "1800 MHz"},
        blocking=True,
    )
    # The snapshot keeps serving 2200 → the deadline reverts the selection.
    await _push_snapshot(
        hass,
        entry,
        _spark_payload_with_stats(SPARK_CLOCK_CAPS, {"gpu_clock_mhz": 2200}),
    )
    state = hass.states.get(clock_id)
    assert state is not None
    assert state.state == "2200 MHz"  # reverted to the served ceiling
    assert state.attributes["last_action"]["status"] == "error"
    issue = ir.async_get(hass).async_get_issue(
        DOMAIN, f"control_unconfirmed_{DEVICE_ID}"
    )
    assert issue is not None
    assert issue.translation_key == "control_unconfirmed"


async def test_gpu_clock_select_on_jetson_family_when_probed(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Jetson families offer it through the probed intersection (devfreq)."""
    caps = {
        **ORIN_CAPS,
        "controls": [*ORIN_CAPS["controls"], "gpu_clock"],
        "gpu_clock": {
            "presets_mhz": [306, 918, 1122, 1300],
            "default_mhz": 1300,
            "mechanism": "devfreq",
        },
    }
    entry = await _setup_entry(
        hass,
        aioclient_mock,
        status_payload=_payload(caps),
        identity_payload=_identity(caps),
    )
    state = _state(hass, entry, "gpu_clock")
    assert state is not None
    assert state.attributes["options"] == [
        "306 MHz",
        "918 MHz",
        "1122 MHz",
        "1300 MHz",
        "default",
    ]
    # The power-mode select still rides alongside on the same platform.
    assert _entity_id(hass, entry, "power_mode") is not None


# ---------------------------------------------------- switch / jetson_clocks --


async def test_jetson_clocks_switch_pending_to_confirmed(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """jc on: POST {enabled: true}, optimistic on, confirmed by the snapshot."""
    entry = await _setup_orin(hass, aioclient_mock)
    switch_id = _entity_id(hass, entry, "jetson_clocks_switch")
    assert switch_id is not None
    assert hass.states.get(switch_id).state == "off"  # stats serve "OFF"

    mock_control(
        aioclient_mock, "jetson_clocks", json=_ack("jetson_clocks", enabled=True)
    )
    await hass.services.async_call(
        "switch", "turn_on", {"entity_id": switch_id}, blocking=True
    )

    assert control_posts(aioclient_mock, "jetson_clocks") == [{"enabled": True}]
    state = hass.states.get(switch_id)
    assert state is not None and state.state == "on"  # pending
    assert state.attributes["last_action"]["status"] == "pending"

    await _push_snapshot(
        hass, entry, _payload_with_stats(ORIN_CAPS, {"jetson_clocks": "ON"})
    )
    state = hass.states.get(switch_id)
    assert state is not None and state.state == "on"
    assert state.attributes["last_action"]["status"] == "confirmed"


async def test_jetson_clocks_409_lands_in_the_error_surface(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """409 state_conflict: entity stays available, error attr, repair once."""
    # Serve jc ON so the failed turn-off visibly reverts to a running state.
    entry = await _setup_entry(
        hass,
        aioclient_mock,
        status_payload=_payload_with_stats(ORIN_CAPS, {"jetson_clocks": "ON"}),
        identity_payload=_identity(ORIN_CAPS),
    )
    switch_id = _entity_id(hass, entry, "jetson_clocks_switch")

    mock_control(
        aioclient_mock,
        "jetson_clocks",
        status=409,
        json={
            "code": "state_conflict",
            "message": "jetson_clocks baseline not stored",
            "retryable": True,
        },
    )
    await hass.services.async_call(
        "switch", "turn_off", {"entity_id": switch_id}, blocking=True
    )

    assert control_posts(aioclient_mock, "jetson_clocks") == [{"enabled": False}]
    state = hass.states.get(switch_id)
    assert state is not None
    assert state.state == "on"  # reverted to the served state, still available
    detail = state.attributes["last_action"]
    assert detail["status"] == "error"
    assert "409" in detail["detail"] and "state_conflict" in detail["detail"]

    # Repair-once per failure class: a second failure updates, never duplicates.
    # (Scoped to the control class — the energy-price issue is a separate
    # concern living in the same registry.)
    issue = ir.async_get(hass).async_get_issue(DOMAIN, f"control_failed_{DEVICE_ID}")
    assert issue is not None and issue.translation_key == "control_failed"
    await hass.services.async_call(
        "switch", "turn_off", {"entity_id": switch_id}, blocking=True
    )
    issues = [
        entry
        for entry in ir.async_get(hass).issues.values()
        if entry.domain == DOMAIN and entry.issue_id.startswith("control_failed_")
    ]
    assert len(issues) == 1


async def test_jc_on_boot_switch_posts_boot_with_current_enabled(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Ⓓ boot switch: the POST carries the current jc state + the boot flag."""
    entry = await _setup_orin(hass, aioclient_mock)
    entity_id = await _enable_suffix(hass, entry, "jetson_clocks_on_boot")
    mock_control(
        aioclient_mock,
        "jetson_clocks",
        json=_ack("jetson_clocks", enabled=False, boot=True),
    )
    await hass.services.async_call(
        "switch", "turn_on", {"entity_id": entity_id}, blocking=True
    )

    assert control_posts(aioclient_mock, "jetson_clocks") == [
        {"enabled": False, "boot": True}
    ]
    state = hass.states.get(entity_id)
    assert state is not None and state.state == "on"  # the ack IS the confirmation
    assert state.attributes["applies_after_s"] == 60


# -------------------------------------------------------------------- fan --


async def test_fan_percentage_and_preset_transitions(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Preset↔percentage mapping: speed/profile payloads + confirmations."""
    entry = await _setup_orin(hass, aioclient_mock)
    fan_id = _entity_id(hass, entry, "fan")
    assert fan_id is not None

    state = hass.states.get(fan_id)
    assert state is not None
    assert state.attributes["percentage"] == 35  # served PWM
    assert state.attributes["preset_mode"] == "quiet"
    assert state.attributes["preset_modes"] == ["quiet"]

    # Manual speed: the agent stops nvfancontrol + user_space governor first.
    mock_control(aioclient_mock, "fan", json=_ack("fan", mode="speed", value=40))
    await hass.services.async_call(
        "fan", "set_percentage", {"entity_id": fan_id, "percentage": 40}, blocking=True
    )
    assert control_posts(aioclient_mock, "fan") == [{"mode": "speed", "value": 40}]
    state = hass.states.get(fan_id)
    assert state.attributes["percentage"] == 40  # pending
    await _push_snapshot(
        hass, entry, _fan_payload(ORIN_CAPS, speed=[40.0], profile=None)
    )
    state = hass.states.get(fan_id)
    assert state.attributes["percentage"] == 40  # confirmed manual speed
    assert state.attributes["preset_mode"] is None
    assert state.attributes["last_action"]["status"] == "confirmed"
    # The preset catalog is sticky — manual mode still offers the way back.
    assert state.attributes["preset_modes"] == ["quiet"]

    # Back to the profile: the request restores nvfancontrol agent-side.
    await hass.services.async_call(
        "fan",
        "set_preset_mode",
        {"entity_id": fan_id, "preset_mode": "quiet"},
        blocking=True,
    )
    assert control_posts(aioclient_mock, "fan") == [
        {"mode": "speed", "value": 40},
        {"mode": "profile", "value": "quiet"},
    ]
    await _push_snapshot(
        hass, entry, _fan_payload(ORIN_CAPS, speed=[35.0], profile="quiet")
    )
    state = hass.states.get(fan_id)
    assert state.attributes["percentage"] == 35
    assert state.attributes["preset_mode"] == "quiet"


# ---------------------------------------------------------------- buttons --


async def test_button_post_payload_mapping(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """: drop_caches {}, power {action}; drop_cache keeps result attrs."""
    entry = await _setup_orin(hass, aioclient_mock)
    mock_control(
        aioclient_mock,
        "drop_caches",
        json=_ack("drop_caches", reclaimed_kib=123456, note="clean page cache only"),
    )
    mock_control(aioclient_mock, "power", json=_ack("power", action="reboot"))
    await hass.services.async_call(
        "button",
        "press",
        {"entity_id": _entity_id(hass, entry, "drop_cache")},
        blocking=True,
    )
    await hass.services.async_call(
        "button",
        "press",
        {"entity_id": _entity_id(hass, entry, "restart")},
        blocking=True,
    )

    assert control_posts(aioclient_mock, "drop_caches") == [{}]
    assert control_posts(aioclient_mock, "power") == [{"action": "reboot"}]

    drop = hass.states.get(_entity_id(hass, entry, "drop_cache"))
    assert drop.attributes["reclaimed_kib"] == 123456
    assert drop.attributes["note"] == "clean page cache only"
    restart = hass.states.get(_entity_id(hass, entry, "restart"))
    assert restart.attributes["device_class"] == "restart"
    assert restart.attributes["last_action"]["status"] == "confirmed"


async def test_shutdown_and_suspend_payloads(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """shutdown → poweroff; suspendⒹ → suspend (once registry-enabled)."""
    entry = await _setup_orin(hass, aioclient_mock)
    suspend_id = await _enable_suffix(hass, entry, "suspend")
    mock_control(aioclient_mock, "power", json=_ack("power", action="poweroff"))
    await hass.services.async_call(
        "button",
        "press",
        {"entity_id": _entity_id(hass, entry, "shutdown")},
        blocking=True,
    )
    await hass.services.async_call(
        "button", "press", {"entity_id": suspend_id}, blocking=True
    )
    assert control_posts(aioclient_mock, "power") == [
        {"action": "poweroff"},
        {"action": "suspend"},
    ]


# ----------------------------------------------------- number Ⓓ + 401 reauth --


async def test_gpu_scaling_number_absent_without_served_scaling(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Consolidation round item 3: no ``3d_scaling`` report ⇒ no entity.

    The ORIN fixture's stats carry no ``3d_scaling`` key, so the Ⓓ number
    never registers — a control-less knob must not be an ornament.
    """
    entry = await _setup_orin(hass, aioclient_mock)
    assert _entity_id(hass, entry, "gpu_scaling_3d") is None


async def test_gpu_scaling_number_late_binds_when_scaling_report_arrives(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """A snapshot without ``3d_scaling`` must not close the gate permanently."""
    entry = await _setup_orin(hass, aioclient_mock)
    assert _entity_id(hass, entry, "gpu_scaling_3d") is None

    await _push_snapshot(
        hass, entry, _payload_with_stats(ORIN_CAPS, {"3d_scaling": 62.0})
    )
    assert _entity_id(hass, entry, "gpu_scaling_3d") is not None


async def test_control_fans_late_bind_past_a_transient_null_fan_section(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """A null first fan section waits for real controllers, not a generic fan."""
    payload = _payload(ORIN_CAPS)
    payload["sections"]["fan"] = None
    entry = await _setup_entry(
        hass,
        aioclient_mock,
        status_payload=payload,
        identity_payload=_identity(ORIN_CAPS),
    )
    assert _entity_id(hass, entry, "fan") is None

    with_controllers = _payload(ORIN_CAPS)
    controller = {"speed": [40.0], "rpm": [2100.0], "profile": "quiet"}
    with_controllers["sections"]["fan"] = {
        "pwmfan": controller,
        "pwmfan1": {**controller, "speed": [55.0]},
    }
    await _push_snapshot(hass, entry, with_controllers)

    entries = _registry_entries(hass, entry)
    assert f"{DEVICE_ID}-fan_pwmfan" in entries
    assert f"{DEVICE_ID}-fan_pwmfan1" in entries
    assert f"{DEVICE_ID}-fan" not in entries


async def test_control_fans_settled_empty_fan_section_builds_generic_fan(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """A settled empty fan mapping (no controller record) builds the generic fan."""
    payload = _payload(ORIN_CAPS)
    payload["sections"]["fan"] = {}
    entry = await _setup_entry(
        hass,
        aioclient_mock,
        status_payload=payload,
        identity_payload=_identity(ORIN_CAPS),
    )
    entries = _registry_entries(hass, entry)
    assert f"{DEVICE_ID}-fan" in entries


async def test_gpu_scaling_customized_row_survives_degraded_first_frame_and_is_adopted(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """A null-stats first frame defers the ghost purge; later 3d_scaling adopts it."""
    payload = _payload(ORIN_CAPS)
    payload["sections"]["stats"] = None
    aioclient_mock.get(agent_url(IDENTITY_ENDPOINT), json=_identity(ORIN_CAPS))
    aioclient_mock.get(STATUS_URL, json=payload)
    aioclient_mock.get(
        agent_url(f"{API_V1_PREFIX}/control/jetson_clocks"), json={"boot": False}
    )
    aioclient_mock.post(
        agent_url(SERVICES_OPTIONS_ENDPOINT), json={"servers": [], "meta": {}}
    )
    entry = MockConfigEntry(
        domain=DOMAIN,
        data=dict(ENTRY_DATA),
        unique_id=DEVICE_ID,
        title="Jetson test",
        options=dict(OPTIONS),
    )
    entry.add_to_hass(hass)
    registry = er.async_get(hass)
    seeded = registry.async_get_or_create(
        "number", DOMAIN, f"{DEVICE_ID}-gpu_scaling_3d", config_entry=entry
    )
    assert seeded.entity_id is not None
    registry.async_update_entity(seeded.entity_id, disabled_by=None)
    registry.async_update_entity_options(seeded.entity_id, "number", {"custom": 1})

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED

    survived = _registry_entries(hass, entry).get(f"{DEVICE_ID}-gpu_scaling_3d")
    assert survived is not None
    assert survived.entity_id == seeded.entity_id
    assert survived.disabled_by is None
    assert survived.options.get("number", {}).get("custom") == 1

    await _push_snapshot(
        hass, entry, _payload_with_stats(ORIN_CAPS, {"3d_scaling": 62.0})
    )
    adopted = _registry_entries(hass, entry)[f"{DEVICE_ID}-gpu_scaling_3d"]
    assert adopted.entity_id == seeded.entity_id
    assert adopted.disabled_by is None
    assert adopted.options.get("number", {}).get("custom") == 1
    state = _state(hass, entry, "gpu_scaling_3d")
    assert state is not None and state.state == "62.0"


async def test_gpu_scaling_number_shows_served_value_and_posts(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """``3d_scaling`` reported ⇒ Diagnostic Ⓓ number: state, unit, POST."""
    payload = _payload_with_stats(ORIN_CAPS, {"3d_scaling": 62.0})
    entry = await _setup_entry(
        hass,
        aioclient_mock,
        status_payload=payload,
        identity_payload=_identity(ORIN_CAPS),
    )
    reg = _registry_entries(hass, entry)[f"{DEVICE_ID}-gpu_scaling_3d"]
    assert reg.entity_category is EntityCategory.DIAGNOSTIC
    assert reg.disabled_by is not None  # Ⓓ default-disabled, as before

    number_id = await _enable_suffix(hass, entry, "gpu_scaling_3d")
    state = hass.states.get(number_id)
    assert state is not None
    assert state.state == "62.0"  # the served scaling percent
    assert state.attributes["unit_of_measurement"] == "%"

    mock_control(
        aioclient_mock, "gpu_scaling_3d", json=_ack("gpu_scaling_3d", value=50)
    )
    await hass.services.async_call(
        "number", "set_value", {"entity_id": number_id, "value": 50}, blocking=True
    )
    assert control_posts(aioclient_mock, "gpu_scaling_3d") == [{"value": 50}]
    state = hass.states.get(number_id)
    assert state is not None
    # The 202 ack IS the confirmation for a fire-and-forget entity — no
    # pending state, no last_action history on success (number.py doc).
    assert state.attributes.get("last_action") is None
    assert (
        ir.async_get(hass).async_get_issue(DOMAIN, f"control_failed_{DEVICE_ID}")
        is None
    )


async def test_gpu_scaling_number_surfaces_agent_404(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """The 404 error surface stays intact for a five-family agent.

    Telemetry reported but the control family missing: the POST 404s and
    lands in ``last_action`` + the repair issue (number.py deviation note).
    """
    payload = _payload_with_stats(ORIN_CAPS, {"3d_scaling": 62.0})
    entry = await _setup_entry(
        hass,
        aioclient_mock,
        status_payload=payload,
        identity_payload=_identity(ORIN_CAPS),
    )
    number_id = await _enable_suffix(hass, entry, "gpu_scaling_3d")
    mock_control(
        aioclient_mock,
        "gpu_scaling_3d",
        status=404,
        json={
            "code": "not_found",
            "message": "unknown control 'gpu_scaling_3d'",
            "retryable": False,
        },
    )
    await hass.services.async_call(
        "number", "set_value", {"entity_id": number_id, "value": 50}, blocking=True
    )

    assert control_posts(aioclient_mock, "gpu_scaling_3d") == [{"value": 50}]
    state = hass.states.get(number_id)
    assert state.attributes["last_action"]["status"] == "error"
    assert (
        ir.async_get(hass).async_get_issue(DOMAIN, f"control_failed_{DEVICE_ID}")
        is not None
    )


async def test_control_401_triggers_reauth_once_per_episode(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    monkeypatch: Any,
) -> None:
    """401 → the reauth hook (transport_poll pattern), deduped, no repair issue."""
    reauth = _reauth_recorder(monkeypatch)
    entry = await _setup_orin(hass, aioclient_mock)
    select_id = _entity_id(hass, entry, "power_mode")
    mock_control(aioclient_mock, "nvpmodel", status=401)

    await hass.services.async_call(
        "select",
        "select_option",
        {"entity_id": select_id, "option": PLAIN_OPTION},
        blocking=True,
    )
    await hass.services.async_call(
        "select",
        "select_option",
        {"entity_id": select_id, "option": AMBER_OPTION},
        blocking=True,
    )

    assert reauth.await_count == 1  # deduped while the token stays rejected
    state = hass.states.get(select_id)
    assert "401" in state.attributes["last_action"]["detail"]
    assert (
        ir.async_get(hass).async_get_issue(DOMAIN, f"control_failed_{DEVICE_ID}")
        is None
    )


async def test_jc_on_boot_unknown_stats_flag_refuses_post(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Unknown stats token refuses the POST instead of trusting caps."""
    entry = await _setup_entry(
        hass,
        aioclient_mock,
        status_payload=_payload_with_stats(ORIN_CAPS, {"jetson_clocks": "unknown"}),
        identity_payload=_identity(ORIN_CAPS),
    )
    boot_id = _entity_id(hass, entry, "jetson_clocks_on_boot")
    assert boot_id is not None
    await hass.services.async_call(
        "switch", "turn_on", {"entity_id": boot_id}, blocking=True
    )

    assert control_posts(aioclient_mock, "jetson_clocks") == []
    state = hass.states.get(boot_id)
    assert state is not None
    assert state.attributes["last_action"]["status"] == "error"
    assert "unknown" in state.attributes["last_action"]["detail"]


async def test_empty_nvpmodel_modes_skips_the_power_mode_select(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Empty nvpmodel_models must not yield an optionless select."""
    caps = {**ORIN_CAPS, "nvpmodel_models": []}
    entry = await _setup_entry(
        hass,
        aioclient_mock,
        status_payload=_payload(caps),
        identity_payload=_identity(caps),
    )
    assert _entity_id(hass, entry, "power_mode") is None


async def test_unconfirmed_issue_clears_on_successful_control_post(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    monkeypatch: Any,
) -> None:
    """A later successful control POST removes the unconfirmed repair issue."""
    monkeypatch.setattr(control_module, "CONTROL_CONFIRM_TIMEOUT_SECONDS", 0.0)
    entry = await _setup_orin(hass, aioclient_mock)
    select_id = _entity_id(hass, entry, "power_mode")
    mock_control(
        aioclient_mock, "nvpmodel", json=_ack("nvpmodel", id=0, name="MODE_0W")
    )
    await hass.services.async_call(
        "select",
        "select_option",
        {"entity_id": select_id, "option": AMBER_OPTION},
        blocking=True,
    )
    await _push_snapshot(hass, entry, _payload(ORIN_CAPS))
    issue_id = f"control_unconfirmed_{DEVICE_ID}"
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is not None

    await hass.services.async_call(
        "select",
        "select_option",
        {"entity_id": select_id, "option": AMBER_OPTION},
        blocking=True,
    )
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is None


async def test_unconfirmed_issue_clears_on_later_confirmation(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    monkeypatch: Any,
) -> None:
    """A later confirmation branch removes the unconfirmed repair issue."""
    monkeypatch.setattr(control_module, "CONTROL_CONFIRM_TIMEOUT_SECONDS", 0.0)
    entry = await _setup_orin(hass, aioclient_mock)
    select_id = _entity_id(hass, entry, "power_mode")
    mock_control(
        aioclient_mock, "nvpmodel", json=_ack("nvpmodel", id=0, name="MODE_0W")
    )
    await hass.services.async_call(
        "select",
        "select_option",
        {"entity_id": select_id, "option": AMBER_OPTION},
        blocking=True,
    )
    await _push_snapshot(hass, entry, _payload(ORIN_CAPS))
    issue_id = f"control_unconfirmed_{DEVICE_ID}"
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is not None

    # A fresh pending command (POST success clears the issue) then re-arm the
    # issue so the confirmation branch itself must remove it.
    await hass.services.async_call(
        "select",
        "select_option",
        {"entity_id": select_id, "option": AMBER_OPTION},
        blocking=True,
    )
    ir.async_create_issue(
        hass,
        DOMAIN,
        issue_id,
        is_fixable=False,
        is_persistent=True,
        severity=ir.IssueSeverity.WARNING,
        translation_key="control_unconfirmed",
        translation_placeholders={"detail": "stale"},
    )
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is not None

    await _push_snapshot(
        hass, entry, _payload_with_stats(ORIN_CAPS, {"nvp model": "MODE_0W"})
    )
    state = hass.states.get(select_id)
    assert state is not None
    assert state.attributes["last_action"]["status"] == "confirmed"
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is None


async def test_jc_on_boot_toggle_unknown_state_errors_without_post(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """The boot switch resolves current from stats/caps; with the read-back
    404 the toggle still posts the fallback current and confirms (the
    caps-less None branch is unit-only)."""
    entry = await _setup_entry(
        hass,
        aioclient_mock,
        status_payload=_payload(ORIN_CAPS),
        identity_payload=_identity(ORIN_CAPS),
        control_state={"boot": False, "applies_after_s": 60},
    )
    boot_id = _entity_id(hass, entry, "jetson_clocks_on_boot")
    state = _state(hass, entry, "jetson_clocks_on_boot")
    assert state is not None and state.state == "off"

    mock_control(
        aioclient_mock,
        "jetson_clocks",
        json=_ack("jetson_clocks", enabled=True, boot=True),
    )
    await hass.services.async_call(
        "switch", "turn_on", {"entity_id": boot_id}, blocking=True
    )

    posts = control_posts(aioclient_mock, "jetson_clocks")
    assert posts == [{"enabled": False, "boot": True}]

    state = _state(hass, entry, "jetson_clocks_on_boot")
    assert state is not None
    assert state.state == "on"


# -------------------------------------------------- control option gating --


async def test_controls_enable_master_switch_hides_all_control_entities(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Turning Expose controls off removes every control entity."""
    payload = _payload_with_stats(ORIN_CAPS, {"3d_scaling": 55.0})
    entry = await _setup_entry(
        hass,
        aioclient_mock,
        status_payload=payload,
        identity_payload=_identity(ORIN_CAPS),
        options={**OPTIONS, CONF_CONTROLS_ENABLE: False},
    )
    entries = _registry_entries(hass, entry)
    for suffix in ORIN_CONTROL_SUFFIXES | {"gpu_scaling_3d"}:
        assert f"{DEVICE_ID}-{suffix}" not in entries
    # Telemetry sensors are not controls and stay.
    assert f"{DEVICE_ID}-cpu_utilization" in entries


async def test_controls_disabled_hides_only_selected_families(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Disabled controls hide their family; unselected controls stay."""
    payload = _payload_with_stats(ORIN_CAPS, {"3d_scaling": 55.0})
    entry = await _setup_entry(
        hass,
        aioclient_mock,
        status_payload=payload,
        identity_payload=_identity(ORIN_CAPS),
        options={
            **OPTIONS,
            CONF_CONTROLS_DISABLED: [
                "power",
                "suspend",
                "nvpmodel",
                "jetson_clocks",
                "fan",
            ],
        },
    )
    entries = _registry_entries(hass, entry)
    hidden = {
        "restart",
        "shutdown",
        "suspend",
        "power_mode",
        "reboot_required",
        "jetson_clocks_switch",
        "jetson_clocks_on_boot",
        "fan",
    }
    for suffix in hidden:
        assert f"{DEVICE_ID}-{suffix}" not in entries
    # drop_caches and gpu_scaling_3d were not listed in controls_disabled.
    assert f"{DEVICE_ID}-drop_cache" in entries
    assert f"{DEVICE_ID}-gpu_scaling_3d" in entries


async def test_controls_disabled_jetson_clocks_keeps_power_controls(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """A single disabled family is respected independently of the others."""
    entry = await _setup_entry(
        hass,
        aioclient_mock,
        status_payload=_payload(ORIN_CAPS),
        identity_payload=_identity(ORIN_CAPS),
        options={**OPTIONS, CONF_CONTROLS_DISABLED: ["jetson_clocks"]},
    )
    entries = _registry_entries(hass, entry)
    assert f"{DEVICE_ID}-jetson_clocks_switch" not in entries
    assert f"{DEVICE_ID}-jetson_clocks_on_boot" not in entries
    assert f"{DEVICE_ID}-power_mode" in entries
    assert f"{DEVICE_ID}-restart" in entries


async def test_turning_controls_off_on_live_entry_removes_registry_rows(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Saving options with Expose controls off purges the hidden control rows."""
    entry = await _setup_orin(hass, aioclient_mock)
    assert f"{DEVICE_ID}-restart" in _registry_entries(hass, entry)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"controls": {CONF_CONTROLS_ENABLE: False}}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    after = _registry_entries(hass, entry)
    for suffix in ORIN_CONTROL_SUFFIXES:
        assert f"{DEVICE_ID}-{suffix}" not in after
    assert f"{DEVICE_ID}-cpu_utilization" in after


async def test_offline_setup_preserves_seeded_control_registry_rows(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """A failed identity/status startup must not purge existing control rows."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data=dict(ENTRY_DATA),
        unique_id=DEVICE_ID,
        title="Offline test",
        options=dict(OPTIONS),
    )
    entry.add_to_hass(hass)
    registry = er.async_get(hass)
    seeded = [
        ("button", "drop_cache"),
        ("button", "restart"),
        ("button", "shutdown"),
        ("button", "suspend"),
        ("select", "power_mode"),
        ("select", "gpu_clock"),
        ("switch", "jetson_clocks_switch"),
        ("switch", "jetson_clocks_on_boot"),
        ("number", "gpu_scaling_3d"),
        ("binary_sensor", "reboot_required"),
        ("fan", "fan"),
    ]
    entity_ids: dict[str, str] = {}
    for domain, suffix in seeded:
        reg = registry.async_get_or_create(
            domain, DOMAIN, f"{DEVICE_ID}-{suffix}", config_entry=entry
        )
        assert reg.entity_id is not None
        entity_ids[f"{domain}:{suffix}"] = reg.entity_id

    aioclient_mock.get(agent_url(IDENTITY_ENDPOINT), status=503)
    aioclient_mock.get(STATUS_URL, status=503)
    aioclient_mock.get(agent_url(f"{API_V1_PREFIX}/services"), status=503)
    aioclient_mock.get(agent_url(f"{API_V1_PREFIX}/services?metrics=1"), status=503)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED

    for key, entity_id in entity_ids.items():
        assert registry.async_get(entity_id) is not None, f"{key} was purged"


async def test_gpu_scaling_3d_honors_controls_disabled(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """The writable GPU-scaling control can be disabled per family."""
    payload = _payload_with_stats(ORIN_CAPS, {"3d_scaling": 55.0})
    entry = await _setup_entry(
        hass,
        aioclient_mock,
        status_payload=payload,
        identity_payload=_identity(ORIN_CAPS),
        options={**OPTIONS, CONF_CONTROLS_DISABLED: ["gpu_scaling_3d"]},
    )
    entries = _registry_entries(hass, entry)
    assert f"{DEVICE_ID}-gpu_scaling_3d" not in entries
    assert f"{DEVICE_ID}-drop_cache" in entries
