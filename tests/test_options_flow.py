"""Options-flow tests(): schema defaults + clamps per the
table, the collapsed Advanced section, roundtrip persistence with the entry
reload picking up a mode switch, and cluster actions through the cluster paths."""

from __future__ import annotations

import logging
from datetime import timedelta
from types import SimpleNamespace
from typing import Any

import probatio as vol
import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.test_util.aiohttp import (
    AiohttpClientMocker,
)

from custom_components.jolt import config_flow
from custom_components.jolt.cluster import ClusterCandidate
from custom_components.jolt.config_flow import (
    build_options_schema,
    flatten_sections,
    sanitize_options,
)
from custom_components.jolt.const import (
    CONF_AUTO_UPDATE,
    CONF_CLUSTER_FORCE_SOLO,
    CONF_CLUSTER_GROUP,
    CONF_CONTROLS_DISABLED,
    CONF_CONTROLS_ENABLE,
    CONF_COST_TRACKING_ENABLED,
    CONF_EXTERNAL_ENERGY_ENTITY,
    CONF_FX_ENTITY,
    CONF_FX_RATE,
    CONF_INTERVAL,
    CONF_LITELLM_ADMIN_KEY,
    CONF_LITELLM_HOST,
    CONF_LITELLM_PORT,
    CONF_LITELLM_SOURCE,
    CONF_LOG_LEVEL,
    CONF_MAINTENANCE_WINDOW,
    CONF_METRICS_INTERVAL,
    CONF_MODE,
    CONF_SERVICES_EXTRA_PORTS,
    CONF_SERVICES_SCAN_ENABLED,
    CONF_SERVICES_SCAN_INTERVAL,
    CONF_STREAM_INTERVAL,
    CONF_TELEMETRY_SECTIONS,
    CONF_TIMEOUT_CONNECT,
    CONF_TIMEOUT_RESPONSE,
    CONF_UPDATE_CHANNEL,
    CONF_UPDATE_CHECK_INTERVAL,
    CONF_UPDATE_MANIFEST_URL,
    DEFAULT_LITELLM_SOURCE,
    DEFAULT_MANIFEST_URL,
    DEFAULT_METRICS_INTERVAL,
    DEFAULT_MODE,
    DEFAULT_STREAM_INTERVAL_SECONDS,
    DEFAULT_TELEMETRY_SECTIONS,
    DEFAULT_UPDATE_CHECK_INTERVAL_SECONDS,
    DOMAIN,
    LITELLM_SOURCE_DEVICE,
    LITELLM_SOURCE_GLOBAL,
    MAX_METRICS_INTERVAL,
    MODE_POLL,
    RETIRED_OPTION_KEYS,
    UPDATE_CHANNEL_STABLE,
)
from custom_components.jolt.litellm_settings import LitellmSettings
from tests.helpers import (
    DEVICE_ID,
    ENTRY_DATA,
    STATUS_URL,
    mock_agent,
    valid_status_payload,
)


def _sections(schema: vol.Schema) -> dict[str, Any]:
    """The six section wrappers keyed by their virtual schema key."""
    return {str(marker.schema): value for marker, value in schema.schema.items()}


def _defaults(schema: vol.Schema) -> dict[str, Any]:
    """Marker defaults, factory-called (voluptuous wraps every default)."""
    out: dict[str, Any] = {}
    for marker in schema.schema:
        if marker.default is not vol.UNDEFINED:
            out[str(marker.schema)] = marker.default()
    return out


async def _open_options(hass: HomeAssistant, entry: MockConfigEntry) -> dict[str, Any]:
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "init"
    return result


# ------------------------------------------------- schema: defaults/collapse --


async def test_options_defaults_match_the_table_and_advanced_collapses(
    hass: HomeAssistant,
) -> None:
    """Every field defaults to the documented table; Advanced ships collapsed."""
    entry = MockConfigEntry(domain=DOMAIN, data=ENTRY_DATA, unique_id=DEVICE_ID)
    entry.add_to_hass(hass)

    result = await _open_options(hass, entry)
    sections = _sections(result["data_schema"])
    assert set(sections) == {
        "telemetry",
        "controls",
        "services",
        "updates",
        "cluster",
        "advanced",
    }
    # The collapsible mechanism: only Advanced collapses by default.
    assert sections["advanced"].options["collapsed"] is True
    for name in ("telemetry", "controls", "services", "updates", "cluster"):
        assert sections[name].options["collapsed"] is False

    assert _defaults(sections["telemetry"].schema) == {
        CONF_TELEMETRY_SECTIONS: list(DEFAULT_TELEMETRY_SECTIONS)
    }
    assert _defaults(sections["controls"].schema) == {CONF_CONTROLS_ENABLE: True}
    assert _defaults(sections["services"].schema) == {
        CONF_SERVICES_SCAN_ENABLED: True,
        CONF_SERVICES_SCAN_INTERVAL: 60.0,
        # extra scan ports, litellm key, cost tracking.
        # metrics cadence, litellm port, FX pair — the price
        # options are GONE (the Energy panel is the source of truth).
        # the litellm connection group carries the source
        # selector + the global host (form-only, routed to the store).
        CONF_METRICS_INTERVAL: DEFAULT_METRICS_INTERVAL,
        CONF_SERVICES_EXTRA_PORTS: "",
        CONF_LITELLM_SOURCE: DEFAULT_LITELLM_SOURCE,
        CONF_LITELLM_HOST: "",
        CONF_LITELLM_PORT: None,
        CONF_LITELLM_ADMIN_KEY: "",
        CONF_COST_TRACKING_ENABLED: True,
        CONF_FX_ENTITY: None,
        CONF_FX_RATE: None,
        CONF_EXTERNAL_ENERGY_ENTITY: None,
    }
    assert _defaults(sections["updates"].schema) == {
        CONF_UPDATE_CHANNEL: UPDATE_CHANNEL_STABLE,
        CONF_UPDATE_CHECK_INTERVAL: DEFAULT_UPDATE_CHECK_INTERVAL_SECONDS,
        CONF_UPDATE_MANIFEST_URL: DEFAULT_MANIFEST_URL,
    }
    assert _defaults(sections["cluster"].schema) == {CONF_CLUSTER_GROUP: ""}
    assert _defaults(sections["advanced"].schema) == {
        CONF_MODE: DEFAULT_MODE,
        CONF_INTERVAL: 5.0,
        CONF_STREAM_INTERVAL: DEFAULT_STREAM_INTERVAL_SECONDS,
        CONF_TIMEOUT_CONNECT: 5.0,
        CONF_TIMEOUT_RESPONSE: 10.0,
        CONF_LOG_LEVEL: "info",
        CONF_CONTROLS_DISABLED: [],
        CONF_AUTO_UPDATE: False,
        CONF_MAINTENANCE_WINDOW: "",
        CONF_CLUSTER_FORCE_SOLO: False,
    }


async def test_options_form_prefills_current_and_clamps_stale(
    hass: HomeAssistant,
) -> None:
    """The prefill is the CURRENT option; stale values clamp, never error."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data=ENTRY_DATA,
        unique_id=DEVICE_ID,
        options={
            CONF_MODE: MODE_POLL,
            CONF_STREAM_INTERVAL: 4.0,
            CONF_SERVICES_SCAN_INTERVAL: 120.0,
            CONF_METRICS_INTERVAL: 30.0,
            # the port/key prefill comes from the RESOLVED
            # effective row — this entry chose "This device".
            CONF_LITELLM_SOURCE: LITELLM_SOURCE_DEVICE,
            CONF_LITELLM_PORT: 4000,
            CONF_TELEMETRY_SECTIONS: ["cpu"],
            CONF_CLUSTER_GROUP: "grp-9",
        },
    )
    entry.add_to_hass(hass)

    result = await _open_options(hass, entry)
    sections = _sections(result["data_schema"])
    advanced = _defaults(sections["advanced"].schema)
    assert advanced[CONF_MODE] == MODE_POLL
    assert advanced[CONF_STREAM_INTERVAL] == 4.0
    services = _defaults(sections["services"].schema)
    assert services[CONF_SERVICES_SCAN_INTERVAL] == 120.0
    assert services[CONF_METRICS_INTERVAL] == 30.0
    assert services[CONF_LITELLM_SOURCE] == LITELLM_SOURCE_DEVICE
    assert services[CONF_LITELLM_PORT] == 4000
    assert _defaults(sections["telemetry"].schema)[CONF_TELEMETRY_SECTIONS] == ["cpu"]
    assert _defaults(sections["cluster"].schema)[CONF_CLUSTER_GROUP] == "grp-9"

    # Stale garbage clamps into the documented defaults/bounds.
    stale = MockConfigEntry(
        domain=DOMAIN,
        data=ENTRY_DATA,
        unique_id="stale-id",
        options={
            CONF_MODE: "turbo",
            CONF_STREAM_INTERVAL: 999.0,
            CONF_SERVICES_SCAN_INTERVAL: 5.0,
            CONF_METRICS_INTERVAL: 120.0,
            CONF_LITELLM_SOURCE: LITELLM_SOURCE_DEVICE,
            CONF_LITELLM_PORT: 999999,
            CONF_TELEMETRY_SECTIONS: "not-a-list",
        },
    )
    stale.add_to_hass(hass)
    result = await _open_options(hass, stale)
    sections = _sections(result["data_schema"])
    assert _defaults(sections["advanced"].schema)[CONF_MODE] == DEFAULT_MODE
    assert _defaults(sections["advanced"].schema)[CONF_STREAM_INTERVAL] == 60.0
    stale_services = _defaults(sections["services"].schema)
    assert stale_services[CONF_SERVICES_SCAN_INTERVAL] == 30.0
    assert stale_services[CONF_METRICS_INTERVAL] == MAX_METRICS_INTERVAL
    assert stale_services[CONF_LITELLM_PORT] is None
    assert _defaults(sections["telemetry"].schema)[CONF_TELEMETRY_SECTIONS] == list(
        DEFAULT_TELEMETRY_SECTIONS
    )


async def test_options_global_prefill_shows_the_shared_store(
    hass: HomeAssistant,
) -> None:
    """a GLOBAL entry preffills from the shared store (the values
    it will actually use), not from its own (ignored) device fields."""
    settings = LitellmSettings.get(hass)
    await settings.async_load()
    await settings.async_update(host="192.168.0.50", port=4000, key="master")
    entry = MockConfigEntry(
        domain=DOMAIN,
        data=ENTRY_DATA,
        unique_id=DEVICE_ID,
        options={
            # Stored device fields ride untouched but stay INACTIVE.
            CONF_LITELLM_PORT: 8080,
            CONF_LITELLM_ADMIN_KEY: "device-key",
        },
    )
    entry.add_to_hass(hass)

    result = await _open_options(hass, entry)
    services = _defaults(_sections(result["data_schema"])["services"].schema)
    assert services[CONF_LITELLM_SOURCE] == LITELLM_SOURCE_GLOBAL
    assert services[CONF_LITELLM_HOST] == "192.168.0.50"
    assert services[CONF_LITELLM_PORT] == 4000  # the STORE's, not 8080
    assert services[CONF_LITELLM_ADMIN_KEY] == "master"


# ------------------------------------------------------------ schema: clamps --


def _serialize_schema(schema: Any) -> list[dict[str, Any]]:
    """The frontend-contract serialization, version-tolerant.

    HA 2026.12 moved to probatio and dropped the voluptuous-serialize
    dependency; the 2025.1 floor still serializes through it. The two
    emit the same field dicts for our schema.
    """
    import probatio
    from homeassistant.helpers.config_validation import custom_serializer

    return probatio.to_field_list(schema, custom_serializer=custom_serializer)


def test_options_schema_serializes_section_defaults() -> None:
    """Frontend contract: the SERIALIZED expandable fields carry
    the defaults dict — the 2025.1 frontend seeds initial form data from
    top-level field defaults only, and without the marker default every
    nested select/multi-select rendered empty."""
    serialized = {
        field["name"]: field for field in _serialize_schema(build_options_schema({}))
    }
    assert serialized["advanced"]["type"] == "expandable"
    assert serialized["advanced"]["default"][CONF_MODE] == DEFAULT_MODE
    assert serialized["telemetry"]["default"][CONF_TELEMETRY_SECTIONS] == list(
        DEFAULT_TELEMETRY_SECTIONS
    )
    assert serialized["controls"]["default"][CONF_CONTROLS_ENABLE] is True


async def test_options_section_markers_seed_nested_defaults(
    hass: HomeAssistant,
) -> None:
    """every section marker carries its fields' defaults — the
    rendered form opens populated on a FRESH entry (options={})."""
    entry = MockConfigEntry(domain=DOMAIN, data=ENTRY_DATA, unique_id=DEVICE_ID)
    entry.add_to_hass(hass)

    result = await _open_options(hass, entry)
    assert _defaults(result["data_schema"]) == {
        "telemetry": {CONF_TELEMETRY_SECTIONS: list(DEFAULT_TELEMETRY_SECTIONS)},
        "controls": {CONF_CONTROLS_ENABLE: True},
        "services": {
            CONF_SERVICES_SCAN_ENABLED: True,
            CONF_SERVICES_SCAN_INTERVAL: 60.0,
            CONF_METRICS_INTERVAL: DEFAULT_METRICS_INTERVAL,
            CONF_SERVICES_EXTRA_PORTS: "",
            CONF_LITELLM_SOURCE: DEFAULT_LITELLM_SOURCE,
            CONF_LITELLM_HOST: "",
            CONF_LITELLM_PORT: None,
            CONF_LITELLM_ADMIN_KEY: "",
            CONF_COST_TRACKING_ENABLED: True,
            CONF_FX_ENTITY: None,
            CONF_FX_RATE: None,
            CONF_EXTERNAL_ENERGY_ENTITY: None,
        },
        "updates": {
            CONF_UPDATE_CHANNEL: UPDATE_CHANNEL_STABLE,
            CONF_UPDATE_CHECK_INTERVAL: DEFAULT_UPDATE_CHECK_INTERVAL_SECONDS,
            CONF_UPDATE_MANIFEST_URL: DEFAULT_MANIFEST_URL,
        },
        "cluster": {CONF_CLUSTER_GROUP: ""},
        "advanced": {
            CONF_MODE: DEFAULT_MODE,
            CONF_INTERVAL: 5.0,
            CONF_STREAM_INTERVAL: DEFAULT_STREAM_INTERVAL_SECONDS,
            CONF_TIMEOUT_CONNECT: 5.0,
            CONF_TIMEOUT_RESPONSE: 10.0,
            CONF_LOG_LEVEL: "info",
            CONF_CONTROLS_DISABLED: [],
            CONF_AUTO_UPDATE: False,
            CONF_MAINTENANCE_WINDOW: "",
            CONF_CLUSTER_FORCE_SOLO: False,
        },
    }


async def test_options_section_markers_reflect_stored_values(
    hass: HomeAssistant,
) -> None:
    """On an EXISTING entry the seeds are the CURRENT values — the transport
    mode renders the stored choice, the cluster group the stored uuid."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data=ENTRY_DATA,
        unique_id=DEVICE_ID,
        options={
            CONF_MODE: MODE_POLL,
            CONF_TELEMETRY_SECTIONS: ["cpu", "gpu"],
            CONF_CLUSTER_GROUP: "grp-9",
        },
    )
    entry.add_to_hass(hass)

    result = await _open_options(hass, entry)
    seeded = _defaults(result["data_schema"])
    assert seeded["advanced"][CONF_MODE] == MODE_POLL
    assert seeded["telemetry"][CONF_TELEMETRY_SECTIONS] == ["cpu", "gpu"]
    assert seeded["cluster"][CONF_CLUSTER_GROUP] == "grp-9"


def test_options_schema_clamps_per_table() -> None:
    """Bounds are the contract tables — enforced by schema."""
    sections = _sections(build_options_schema({}))
    advanced = sections["advanced"].schema
    services = sections["services"].schema
    telemetry = sections["telemetry"].schema

    for bad in (61.0, 0.9):  # stream interval 1–60 s
        with pytest.raises(vol.Invalid):
            advanced({CONF_STREAM_INTERVAL: bad})
    for bad in (1.0, 3601.0):  # poll floor 2 s, UI ceiling 3600 s
        with pytest.raises(vol.Invalid):
            advanced({CONF_INTERVAL: bad})
    for bad in (0.5, 61.0):  # request timeouts 1–60 s
        with pytest.raises(vol.Invalid):
            advanced({CONF_TIMEOUT_CONNECT: bad})
        with pytest.raises(vol.Invalid):
            advanced({CONF_TIMEOUT_RESPONSE: bad})
    with pytest.raises(vol.Invalid):
        advanced({CONF_MODE: "turbo"})
    with pytest.raises(vol.Invalid):
        advanced({CONF_LOG_LEVEL: "verbose"})
    with pytest.raises(vol.Invalid):
        advanced({CONF_CONTROLS_DISABLED: ["nope"]})
    for bad in (10.0, 601.0):  # services scan 30–600 s
        with pytest.raises(vol.Invalid):
            services({CONF_SERVICES_SCAN_INTERVAL: bad})
    with pytest.raises(vol.Invalid):
        telemetry({CONF_TELEMETRY_SECTIONS: ["cpu", "bogus"]})
    assert (
        services({CONF_EXTERNAL_ENERGY_ENTITY: "sensor.wall_meter"})[
            CONF_EXTERNAL_ENERGY_ENTITY
        ]
        == "sensor.wall_meter"
    )
    assert (
        services({CONF_EXTERNAL_ENERGY_ENTITY: None})[CONF_EXTERNAL_ENERGY_ENTITY]
        is None
    )

    # In-range values pass through, numbers coerced to float.
    assert advanced({CONF_STREAM_INTERVAL: 2.5})[CONF_STREAM_INTERVAL] == 2.5
    assert advanced({CONF_STREAM_INTERVAL: 1.0})[CONF_STREAM_INTERVAL] == 1.0
    assert (
        services({CONF_SERVICES_SCAN_INTERVAL: 90})[CONF_SERVICES_SCAN_INTERVAL] == 90.0
    )


# ------------------------------------------------------------- save semantics --


def test_flatten_sections_accepts_flat_and_nested() -> None:
    """The frontend section shape is uncertain — both flatten identically."""
    nested = {
        "telemetry": {CONF_TELEMETRY_SECTIONS: ["cpu"]},
        "advanced": {CONF_MODE: MODE_POLL},
        "other": 1,
    }
    assert flatten_sections(nested) == {
        CONF_TELEMETRY_SECTIONS: ["cpu"],
        CONF_MODE: MODE_POLL,
        "other": 1,
    }
    flat = {CONF_MODE: MODE_POLL}
    assert flatten_sections(flat) == flat


def test_sanitize_options_merges_filters_and_drops_actions() -> None:
    """Merge protects unmanaged keys; actions never persist; empties default;
    the retired price keys drop silently (migration)."""
    current = {
        CONF_CLUSTER_GROUP: "grp-1",
        "unmanaged_key": "keep-me",
        RETIRED_OPTION_KEYS[0]: 3.6,
        RETIRED_OPTION_KEYS[1]: "sensor.tariff",
    }
    submitted = {
        CONF_TELEMETRY_SECTIONS: ["cpu", "bogus"],
        CONF_CONTROLS_DISABLED: ["fan", "nope"],
        "cluster_confirm": "peer-id",
        CONF_CLUSTER_FORCE_SOLO: True,
        CONF_FX_ENTITY: None,  # an emptied EntitySelector arrives as None
        CONF_EXTERNAL_ENERGY_ENTITY: None,
    }

    out = sanitize_options(current, submitted)

    assert out[CONF_TELEMETRY_SECTIONS] == ["cpu"]
    assert out[CONF_CONTROLS_DISABLED] == ["fan"]
    assert "cluster_confirm" not in out
    assert CONF_CLUSTER_FORCE_SOLO not in out
    # Keys the form does not manage survive the merge.
    assert out[CONF_CLUSTER_GROUP] == "grp-1"
    assert out["unmanaged_key"] == "keep-me"
    # The retired price options are dropped on the next save — silently.
    for retired in RETIRED_OPTION_KEYS:
        assert retired not in out
    # The FX entity normalizes like the other EntitySelector fields.
    assert out[CONF_FX_ENTITY] == ""
    assert out[CONF_EXTERNAL_ENERGY_ENTITY] == ""
    # the global host is form-only (routes to the store) and the
    # source selector normalizes to a known choice.
    assert CONF_LITELLM_HOST not in out
    assert out[CONF_LITELLM_SOURCE] == DEFAULT_LITELLM_SOURCE

    empty = sanitize_options({}, {CONF_TELEMETRY_SECTIONS: []})
    assert empty[CONF_TELEMETRY_SECTIONS] == list(DEFAULT_TELEMETRY_SECTIONS)


# ------------------------------------------------- litellm routing --


async def test_options_global_mode_writes_the_shared_store(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """A GLOBAL save writes host/port/key to the shared store; the entry's
    stored device overrides ride through untouched; the host key never
    persists in options."""
    mock_agent(aioclient_mock)
    aioclient_mock.get(STATUS_URL, json=valid_status_payload())
    entry = MockConfigEntry(
        domain=DOMAIN,
        data=ENTRY_DATA,
        unique_id=DEVICE_ID,
        options={CONF_LITELLM_PORT: 8080, CONF_LITELLM_ADMIN_KEY: "device-key"},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    settings = LitellmSettings.get(hass)
    # The setup's migration seeded the empty store from the entry's own
    # values (no silent behavior change under the default global).
    assert settings.data == {"port": 8080, "key": "device-key"}

    result = await _open_options(hass, entry)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            "services": {
                CONF_LITELLM_SOURCE: LITELLM_SOURCE_GLOBAL,
                CONF_LITELLM_HOST: "192.168.0.50",
                CONF_LITELLM_PORT: 4000,
                CONF_LITELLM_ADMIN_KEY: "master-key",
            }
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()

    # The store carries the edited global row; the entry keeps its device
    # overrides untouched; the form-only host never persists in options.
    assert settings.data["host"] == "192.168.0.50"
    assert settings.data["port"] == 4000
    assert settings.data["key"] == "master-key"
    assert entry.options[CONF_LITELLM_SOURCE] == LITELLM_SOURCE_GLOBAL
    assert entry.options[CONF_LITELLM_PORT] == 8080  # untouched override
    assert entry.options[CONF_LITELLM_ADMIN_KEY] == "device-key"
    assert CONF_LITELLM_HOST not in entry.options


async def test_options_device_mode_writes_entry_options(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """A DEVICE save writes the port/key to the ENTRY options and leaves the
    store untouched (the host field still routes to the store)."""
    mock_agent(aioclient_mock)
    aioclient_mock.get(STATUS_URL, json=valid_status_payload())
    entry = MockConfigEntry(
        domain=DOMAIN,
        data=ENTRY_DATA,
        unique_id=DEVICE_ID,
        options={CONF_LITELLM_SOURCE: LITELLM_SOURCE_DEVICE},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    result = await _open_options(hass, entry)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            "services": {
                CONF_LITELLM_SOURCE: LITELLM_SOURCE_DEVICE,
                CONF_LITELLM_HOST: "",
                CONF_LITELLM_PORT: 4001,
                CONF_LITELLM_ADMIN_KEY: "device-key-2",
            }
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()

    assert entry.options[CONF_LITELLM_PORT] == 4001
    assert entry.options[CONF_LITELLM_ADMIN_KEY] == "device-key-2"
    assert entry.options[CONF_LITELLM_SOURCE] == LITELLM_SOURCE_DEVICE
    settings = LitellmSettings.get(hass)
    await settings.async_load()
    assert "port" not in settings.data  # the store stayed untouched


# ------------------------------------------------------------------ roundtrip --


async def test_options_roundtrip_persists_and_mode_switch_reloads(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Save persists options; the house listener reloads; the new mode is
    picked up by the coordinator (sse 2.0 s stream → poll 3.0 s)."""
    mock_agent(aioclient_mock)
    aioclient_mock.get(STATUS_URL, json=valid_status_payload())
    entry = MockConfigEntry(domain=DOMAIN, data=ENTRY_DATA, unique_id=DEVICE_ID)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    runtime_before = entry.runtime_data
    # Default mode is sse: the stream interval drives the cadence.
    assert runtime_before.coordinator.update_interval == timedelta(seconds=2.0)

    result = await _open_options(hass, entry)
    # The framework validates the submission against the form schema, so
    # section fields travel nested under their section keys.
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            "advanced": {
                CONF_MODE: MODE_POLL,
                CONF_INTERVAL: 3.0,
                CONF_STREAM_INTERVAL: 2.5,
            }
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    assert entry.options[CONF_MODE] == MODE_POLL
    assert entry.options[CONF_INTERVAL] == 3.0
    assert entry.options[CONF_STREAM_INTERVAL] == 2.5
    runtime_after = entry.runtime_data
    assert runtime_after is not runtime_before  # a full reload happened
    # The reloaded coordinator runs the poll transport cadence.
    assert runtime_after.coordinator.update_interval == timedelta(seconds=3.0)


# -------------------------------------------------------------- cluster paths --


async def test_options_roundtrip_drops_retired_price_keys(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Migration: the retired price options are dropped silently
    on the next options save — the Energy panel is the single source of
    truth; everything else round-trips through the merge."""
    mock_agent(aioclient_mock)
    aioclient_mock.get(STATUS_URL, json=valid_status_payload())
    entry = MockConfigEntry(
        domain=DOMAIN,
        data=ENTRY_DATA,
        unique_id=DEVICE_ID,
        options={
            RETIRED_OPTION_KEYS[0]: 3.6,
            RETIRED_OPTION_KEYS[1]: "sensor.tariff",
            CONF_METRICS_INTERVAL: 15.0,
            CONF_CLUSTER_GROUP: "grp-1",
        },
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED

    result = await _open_options(hass, entry)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {"services": {CONF_METRICS_INTERVAL: 20.0}},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    for retired in RETIRED_OPTION_KEYS:
        assert retired not in entry.options
    assert entry.options[CONF_METRICS_INTERVAL] == 20.0
    # The merge still protects keys the form does not manage.
    assert entry.options[CONF_CLUSTER_GROUP] == "grp-1"


def _stub_hub(monkeypatch: pytest.MonkeyPatch, candidates: dict[str, Any]) -> None:
    class _StubHub:
        def candidates_for(self, entry_id: str) -> tuple[Any, ...]:
            return candidates.get(entry_id, ())

    monkeypatch.setattr(
        config_flow, "ClusterHub", SimpleNamespace(get=lambda _hass: _StubHub())
    )


async def test_options_cluster_confirm_pairs_entries(
    hass: HomeAssistant, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Confirming a candidate writes the shared uuid on BOTH entries."""
    entry_a = MockConfigEntry(
        domain=DOMAIN, data=ENTRY_DATA, unique_id=DEVICE_ID, title="A"
    )
    entry_b = MockConfigEntry(
        domain=DOMAIN,
        data={**ENTRY_DATA, "host": "10.0.0.2"},
        unique_id="other-id",
        title="B",
    )
    entry_a.add_to_hass(hass)
    entry_b.add_to_hass(hass)
    _stub_hub(
        monkeypatch,
        {
            entry_a.entry_id: (
                ClusterCandidate(entry_id=entry_b.entry_id, title="B", host="10.0.0.2"),
            )
        },
    )

    result = await _open_options(hass, entry_a)
    # The prompt appears while a mutual-peer candidate exists…
    cluster = _sections(result["data_schema"])["cluster"].schema
    assert "cluster_confirm" in {str(m.schema) for m in cluster.schema}

    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"cluster": {"cluster_confirm": entry_b.entry_id}}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY

    group = entry_a.options[CONF_CLUSTER_GROUP]
    assert group
    assert entry_b.options[CONF_CLUSTER_GROUP] == group
    # The virtual prompt key never persists.
    assert "cluster_confirm" not in entry_a.options


async def test_options_force_solo_disbands(hass: HomeAssistant) -> None:
    """Force-solo runs the disband: group gone, flag never persisted."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data=ENTRY_DATA,
        unique_id=DEVICE_ID,
        options={CONF_CLUSTER_GROUP: "grp-1", CONF_MODE: MODE_POLL},
    )
    entry.add_to_hass(hass)

    result = await _open_options(hass, entry)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"advanced": {CONF_CLUSTER_FORCE_SOLO: True}}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY

    assert CONF_CLUSTER_GROUP not in entry.options
    assert CONF_CLUSTER_FORCE_SOLO not in entry.options
    # Unrelated options survive.
    assert entry.options.get(CONF_MODE) == MODE_POLL


async def test_options_save_huge_port_does_not_raise(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """A huge stored/form port degrades safely in the save path."""
    mock_agent(aioclient_mock)
    aioclient_mock.get(STATUS_URL, json=valid_status_payload())
    entry = MockConfigEntry(
        domain=DOMAIN,
        data=ENTRY_DATA,
        unique_id=DEVICE_ID,
        options={CONF_LITELLM_PORT: 8080, CONF_LITELLM_ADMIN_KEY: "device-key"},
    )
    entry.add_to_hass(hass)
    result = await _open_options(hass, entry)
    flow = hass.config_entries.options._progress[result["flow_id"]]  # type: ignore[attr-defined]
    new_result = await flow._async_save(
        {
            CONF_LITELLM_SOURCE: LITELLM_SOURCE_GLOBAL,
            CONF_LITELLM_PORT: 10**400,
        }
    )
    assert new_result["type"] is FlowResultType.CREATE_ENTRY
    settings = LitellmSettings.get(hass)
    await settings.async_load()
    assert settings.data.get("port") is None  # untouched (huge port ignored)
    assert new_result["data"][CONF_LITELLM_PORT] == 8080  # override rides through


async def test_options_timeout_and_log_level_apply_on_reload(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Configured timeouts and log level reach the live runtime after save."""
    from custom_components.jolt import api as api_module

    captured: list[Any] = []
    real_create = api_module.async_create_clientsession

    def _capture(hass: HomeAssistant, *args: Any, **kwargs: Any) -> Any:
        if "timeout" in kwargs:
            captured.append(kwargs["timeout"])
        return real_create(hass, *args, **kwargs)

    monkeypatch.setattr(api_module, "async_create_clientsession", _capture)
    mock_agent(aioclient_mock)
    aioclient_mock.get(STATUS_URL, json=valid_status_payload())
    entry = MockConfigEntry(domain=DOMAIN, data=ENTRY_DATA, unique_id=DEVICE_ID)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED

    logger = logging.getLogger("custom_components.jolt")
    previous_level = logger.level
    try:
        result = await _open_options(hass, entry)
        result = await hass.config_entries.options.async_configure(
            result["flow_id"],
            {
                "advanced": {
                    CONF_TIMEOUT_CONNECT: 12.0,
                    CONF_TIMEOUT_RESPONSE: 25.0,
                    CONF_LOG_LEVEL: "debug",
                }
            },
        )
        assert result["type"] is FlowResultType.CREATE_ENTRY
        await hass.async_block_till_done()

        assert entry.state is ConfigEntryState.LOADED
        timeout = captured[-1]
        assert timeout.connect == 12.0
        assert timeout.total == 25.0
        assert logger.level == logging.DEBUG
    finally:
        logger.setLevel(previous_level)
