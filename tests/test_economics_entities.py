"""Entity-matrix tests for the token economics.

Full entry setups over the mocked agent HTTP: the device-scope sensors
(energy / joules-per-token / cost / savings / spend), the per-server
tokens-per-second sensor, the litellm pricing poll (detected record OR the
``litellm_port`` option), the FAST metrics feed, the Energy-panel price
resolution (the single source of truth now), the display-currency units +
FX attrs, the repair-issue lifecycle, the keyless degradation, the
cost-tracking toggle, the restore of the cumulative totals and the
options push.

Everything is driven by runtime data: model names, ports, prices and
counters all come from the mocked payloads / panel prefs — nothing is
hardcoded in the integration that these tests could have missed.
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone
from typing import Any

import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.components.energy.data import async_get_manager
from homeassistant.core import HomeAssistant, State
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.restore_state import StoredState
from homeassistant.helpers.restore_state import async_get as async_get_restore_state
from homeassistant.util import dt as dt_util
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.test_util.aiohttp import (
    AiohttpClientMocker,
    AiohttpClientMockResponse,
)

from custom_components.jolt import (
    _feed_snapshot,
    _fetch_services,
    get_runtime_data,
)
from custom_components.jolt.api import JetsonApi
from custom_components.jolt.const import (
    CONF_COST_TRACKING_ENABLED,
    CONF_DEVICE_ID,
    CONF_EXTERNAL_ENERGY_ENTITY,
    CONF_FX_RATE,
    CONF_INTERVAL,
    CONF_LITELLM_ADMIN_KEY,
    CONF_LITELLM_PORT,
    CONF_METRICS_INTERVAL,
    CONF_SERVICES_EXTRA_PORTS,
    CONF_SERVICES_SCAN_ENABLED,
    CONF_SERVICES_SCAN_INTERVAL,
    CONF_STREAM_INTERVAL,
    CONF_UPDATE_CHECK_INTERVAL,
    DOMAIN,
    ISSUE_ENERGY_PRICE,
    SERVICES_OPTIONS_ENDPOINT,
)
from custom_components.jolt.economics import TokenEconomics
from custom_components.jolt.sensors_economy import _EconomicsRestoreData
from tests.helpers import (
    DEVICE_ID,
    ENTRY_DATA,
    HOST,
    PORT,
    STATUS_URL,
    TOKEN,
    agent_url,
    valid_status_payload,
)
from tests.test_entities import (
    IDENTITY_PAYLOAD,
    _registry_entries,
    _setup_entry,
    _state,
)
from tests.test_services_ha import mock_services, services_payload

MODEL = "Qwen/Test-35B"
ADMIN_KEY = "test-admin-key"
PRICE_URL = f"http://{HOST}:8000/v1/model/info"
OPTIONS_URL = agent_url(SERVICES_OPTIONS_ENDPOINT)

BASE_OPTIONS: dict[str, Any] = {
    "mode": "poll",
    "interval": 60,
}


# ---------------------------------------------------------------- helpers --


def _fresh_stamp() -> str:
    """A microsecond-precision UTC stamp — consecutive test samples must
    differ (the engine's identical-sample skip keys on the stamp)."""
    return datetime.now(timezone.utc).isoformat()


def _stamp_at(seconds: int) -> str:
    """A deterministic UTC stamp for scripted rate windows."""
    return datetime.fromtimestamp(seconds, tz=timezone.utc).isoformat()


def status_with_power(total_w: float = 90.0, ip: str = HOST) -> dict[str, Any]:
    """A status payload carrying the power total + the board IP."""
    payload = valid_status_payload()
    payload["sections"]["power"] = {"total_w": total_w, "rails": {"VDD_IN": total_w}}
    payload["sections"]["board"] = {"model": "Orin", "ip": ip}
    return payload


def vllm_record(
    prompt: float = 1000.0,
    completion: float = 400.0,
    port: int = 6001,
    cached: float = 0.0,
    *,
    sampled_at: str | None = None,
) -> dict[str, Any]:
    """A vLLM server record with the agent's metrics block (fresh stamp).

    ``cached`` rides the per-model rows (the prompt subset the
    engine hit in its prefix cache — vLLM semantics)."""
    return {
        "kind": "vllm",
        "port": port,
        "version": "0.6.4",
        "auth_required": False,
        "models": [{"id": MODEL}],
        "api": "openai",
        "metrics": {
            "prompt_tokens": prompt,
            "completion_tokens": completion,
            "tokens_total": prompt + completion,
            "per_model": {
                MODEL: {
                    "prompt": prompt,
                    "completion": completion,
                    "total": prompt + completion,
                    "cached": cached,
                }
            },
            "sampled_at": sampled_at if sampled_at is not None else _fresh_stamp(),
        },
    }


def tensorfold_record(
    prompt: float = 1000.0,
    completion: float = 200.0,
    port: int = 8888,
    *,
    sampled_at: str | None = None,
    live: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """A Tensorfold server record with live telemetry (optional)."""
    stamp = sampled_at if sampled_at is not None else _fresh_stamp()
    metrics_block: dict[str, Any] = {
        "prompt_tokens": prompt,
        "completion_tokens": completion,
        "tokens_total": prompt + completion,
        "per_model": {
            MODEL: {
                "prompt": prompt,
                "completion": completion,
                "total": prompt + completion,
                "cached": 0.0,
            }
        },
        "sampled_at": stamp,
    }
    if live is not None:
        metrics_block["live"] = dict(live)
    return {
        "kind": "tensorfold",
        "port": port,
        "version": "1.4.2",
        "auth_required": False,
        "models": [{"id": MODEL}],
        "api": "openai",
        "metrics": metrics_block,
    }


def litellm_record(port: int = 8000) -> dict[str, Any]:
    return {
        "kind": "litellm",
        "port": port,
        "version": None,
        "auth_required": False,
        "models": [{"id": MODEL}],
        "api": "openai",
    }


def model_info_payload(
    api_base: str,
    cache_read: float | None = None,
    cache_creation: float | None = None,
) -> dict[str, Any]:
    info: dict[str, Any] = {
        "input_cost_per_token": 1e-6,
        "output_cost_per_token": 2e-6,
    }
    if cache_read is not None:
        info["cache_read_input_token_cost"] = cache_read
    if cache_creation is not None:
        info["cache_creation_input_token_cost"] = cache_creation
    return {
        "data": [
            {
                "model_name": MODEL,
                "litellm_params": {"api_base": api_base},
                "model_info": info,
            }
        ]
    }


async def _setup(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    holder: dict[str, Any],
    *,
    options: dict[str, Any] | None = None,
    status: dict[str, Any] | None = None,
) -> Any:
    mock_services(aioclient_mock, holder)
    # The options push ALWAYS runs at setup — a default 200 mock
    # keeps entry setup alive (first-registered match wins, so a test's
    # own capture mock registered BEFORE this call still takes over).
    aioclient_mock.post(OPTIONS_URL, json={"servers": [], "meta": {}})
    merged = dict(BASE_OPTIONS)
    merged.update(options or {})
    return await _setup_entry(
        hass,
        aioclient_mock,
        status_payload=status or status_with_power(),
        identity_payload=IDENTITY_PAYLOAD,
        options=merged,
    )


async def _feed(hass: HomeAssistant, entry: Any) -> None:
    """Drive ONE metrics-feed iteration (the fast poller's body).

    The production feed is a background loop; the test drives its exact
    pieces (GET + parse + engine + the BOTH-coordinator nudge)
    deterministically.
    """
    runtime = get_runtime_data(entry)
    api = JetsonApi(session=runtime.session, host=HOST, port=PORT, token=TOKEN)
    payload = await _fetch_services(api)

    def _notify() -> None:
        runtime.coordinator.async_update_listeners()
        services = runtime.services
        if services is not None:
            services.async_update_listeners()

    _feed_snapshot(payload, runtime.economics, _notify)
    await hass.async_block_till_done()


async def _panel_price(
    hass: HomeAssistant,
    entry: Any,
    *,
    number: float | None = None,
    entity: str | None = None,
    unified: bool = False,
    device_id: str = DEVICE_ID,
) -> None:
    """Wire the device's energy entity into the Energy panel prefs (the
    Energy → device flow: device consumption + a grid source price) and
    run one telemetry tick so the engine picks the row up."""
    manager = await async_get_manager(hass)
    registry = er.async_get(hass)
    entity_id = registry.async_get_entity_id("sensor", DOMAIN, f"{device_id}-energy")
    assert entity_id is not None
    leg: dict[str, Any] = {"stat_energy_from": "sensor.grid_in", "stat_cost": None}
    if number is not None:
        leg["number_energy_price"] = number
    if entity is not None:
        leg["entity_energy_price"] = entity
    if unified:
        grid: dict[str, Any] = {
            "type": "grid",
            "stat_energy_from": "sensor.grid_in",
            "stat_cost": None,
            "number_energy_price": number,
            "entity_energy_price": entity,
        }
    else:
        grid = {
            "type": "grid",
            "flow_from": [leg],
            "flow_to": [],
            "cost_adjustment_day": 0.0,
        }
    await manager.async_update(
        {
            "energy_sources": [grid],
            "device_consumption": [{"stat_consumption": entity_id, "name": None}],
        }
    )
    await get_runtime_data(entry).coordinator.async_refresh()
    await hass.async_block_till_done()


async def _two_ticks(hass: HomeAssistant, entry: Any, holder: dict[str, Any]) -> None:
    """Two services refreshes + two feed iterations: sample 1, then a grown
    counter pair (the rates come from the FAST feed)."""
    services = get_runtime_data(entry).services
    assert services is not None
    await _feed(hass, entry)
    await services.async_refresh()
    await hass.async_block_till_done()
    holder["payload"] = services_payload(vllm_record(1150.0, 470.0), litellm_record())
    await _feed(hass, entry)
    await services.async_refresh()
    await hass.async_block_till_done()


async def _charge(hass: HomeAssistant, entry: Any, *, seconds: float = 0.05) -> None:
    """One telemetry tick with a guaranteed-positive interval:
    the coordinator refresh charges the spend accumulator for the watts
    riding — the energy side the window marginal pairs against."""
    await asyncio.sleep(seconds)
    await get_runtime_data(entry).coordinator.async_refresh()
    await hass.async_block_till_done()


def _float(state: State | None) -> float | None:
    if state is None or state.state in ("unknown", "unavailable"):
        return None
    return float(state.state)


# ------------------------------------------------------------- device scope --


async def test_energy_and_joules_sensors_contract(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    holder: dict[str, Any] = {"payload": services_payload(vllm_record())}
    entry = await _setup(hass, aioclient_mock, holder)

    energy = _state(hass, entry, "energy")
    assert energy is not None
    assert energy.attributes["unit_of_measurement"] == "kWh"
    assert energy.attributes["state_class"] == "total_increasing"
    assert energy.attributes["icon"] == "mdi:lightning-bolt"
    assert _float(energy) == pytest.approx(0.0, abs=0.01)

    joules = _state(hass, entry, "joules_per_token")
    assert joules is not None
    assert joules.attributes["icon"] == "mdi:flash"
    # No tokens yet: None (unknown), never a fake number.
    assert joules.state == "unknown"

    registry = _registry_entries(hass, entry)
    assert f"{DEVICE_ID}-joules_per_token" in registry
    reg = registry[f"{DEVICE_ID}-energy"]
    assert reg.entity_id is not None and reg.entity_id.endswith("_energy")


async def test_joules_appear_with_token_flow(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    holder: dict[str, Any] = {"payload": services_payload(vllm_record())}
    entry = await _setup(hass, aioclient_mock, holder)
    await _two_ticks(hass, entry, holder)

    joules = _state(hass, entry, "joules_per_token")
    assert joules is not None and joules.state != "unknown"
    tps = _float(_state(hass, entry, "llm_vllm_6001_tokens_per_second"))
    assert tps is not None and tps > 0.0
    # J/token = W / tok/s with the mocked 90 W.
    assert _float(joules) == pytest.approx(90.0 / tps, rel=0.05)


async def test_restore_rehydrates_cumulative_totals(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """The cumulative totals survive a restart via the restore-state store."""
    holder: dict[str, Any] = {"payload": services_payload()}
    entry = await _setup(hass, aioclient_mock, holder)
    registry = _registry_entries(hass, entry)
    reg = registry[f"{DEVICE_ID}-energy"]
    assert reg.entity_id is not None

    # Inject the previous run's state under the entity's real id and re-run
    # the restore path the setup uses.
    from custom_components.jolt import _restore_economics

    restore = async_get_restore_state(hass)
    # HA 2026.12 keys registered-entity states by entity registry id.
    restore_states = restore.last_states_by_entity_registry_id
    assert reg.id is not None
    restore_states[reg.id] = StoredState(
        State(reg.entity_id, "5.0"), None, dt_util.utcnow(), reg.id
    )
    # the savings entity's restored ATTRIBUTES carry the
    # per-model accrued ledger — exact for valid entries, garbage rows
    # skipped; a NEGATIVE entry restores (signed ledger).
    savings_reg = registry[f"{DEVICE_ID}-token_savings_total"]
    assert savings_reg.entity_id is not None
    assert savings_reg.id is not None
    negative = -0.00046516416650651
    restore_states[savings_reg.id] = StoredState(
        State(
            savings_reg.entity_id,
            "-0.5",
            {
                "per_model": {
                    MODEL: {"saved_total": negative, "tokens": 916_000_000.0},
                    "junk": {"saved_total": "nope"},
                    "weird": 5,
                }
            },
        ),
        None,
        dt_util.utcnow(),
        savings_reg.id,
    )
    economics = TokenEconomics()
    await _restore_economics(hass, entry, economics)
    assert economics.energy_kwh == pytest.approx(5.0)
    # The ledger map restored exactly (junk row + non-dict row skipped).
    assert economics.model_saved == {MODEL: negative}
    # The old blob shape (no ``per_model`` key) restores an empty map —
    # the ledger then accrues forward (back-compat, no migration).
    restore_states[savings_reg.id] = StoredState(
        State(savings_reg.entity_id, "1.0"), None, dt_util.utcnow(), savings_reg.id
    )
    fresh = TokenEconomics()
    await _restore_economics(hass, entry, fresh)
    assert dict(fresh.model_saved) == {}

    # Previous-version extra-data blob (savings/model_saved only, no new
    # model_local/model_cloud maps) preserves every old total and degrades
    # forward with empty maps.
    restore_states[savings_reg.id] = StoredState(
        State(savings_reg.entity_id, "0.75", {}),
        _EconomicsRestoreData(
            {
                "savings_total": 0.75,
                "model_saved": {MODEL: -0.25},
            }
        ),
        dt_util.utcnow(),
        savings_reg.id,
    )
    legacy_extra = TokenEconomics()
    legacy_extra.configure(
        price_per_kwh=1.0, price_source="static", cost_tracking=True, currency="USD"
    )
    await _restore_economics(hass, entry, legacy_extra)
    assert legacy_extra.savings_total == pytest.approx(0.75)
    assert dict(legacy_extra.model_saved) == {MODEL: -0.25}
    assert dict(legacy_extra.model_local) == {}
    assert dict(legacy_extra.model_cloud) == {}


async def test_restore_huge_int_model_maps_degrade_safely(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Oversized stored ints in model_saved/local/cloud skip instead of raising."""
    holder: dict[str, Any] = {"payload": services_payload()}
    entry = await _setup(hass, aioclient_mock, holder)
    registry = _registry_entries(hass, entry)
    savings_reg = registry[f"{DEVICE_ID}-token_savings_total"]
    assert savings_reg.entity_id is not None
    assert savings_reg.id is not None
    from custom_components.jolt import _restore_economics

    restore_states = async_get_restore_state(hass).last_states_by_entity_registry_id
    huge = 10**400
    restore_states[savings_reg.id] = StoredState(
        State(savings_reg.entity_id, "0.5", {}),
        _EconomicsRestoreData(
            {
                "savings_total": 0.5,
                "model_saved": {MODEL: 0.25, "huge": huge},
                "model_local": {MODEL: 0.4, "huge": huge, "neg": -0.2},
                "model_cloud": {MODEL: -0.1, "huge": -huge},
            }
        ),
        dt_util.utcnow(),
        savings_reg.id,
    )
    economics = TokenEconomics()
    await _restore_economics(hass, entry, economics)
    assert dict(economics.model_saved) == {MODEL: 0.25}
    assert dict(economics.model_local) == {MODEL: 0.4, "neg": -0.2}
    assert dict(economics.model_cloud) == {MODEL: -0.1}


# ------------------------------------------------------------- litellm side --


async def _accrue_cumulative_totals(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    holder: dict[str, Any],
    entry: Any,
) -> TokenEconomics:
    """Drive pricing + baseline → window → charge → closing feed accrual."""
    await _two_ticks(hass, entry, holder)  # litellm present → pricing + FX bind
    await _panel_price(hass, entry, number=3.6)
    holder["payload"] = services_payload(vllm_record(1300.0, 530.0), litellm_record())
    await _feed(hass, entry)  # baseline tick + pending 210
    await _charge(hass, entry)
    holder["payload"] = services_payload(vllm_record(1400.0, 580.0), litellm_record())
    await _feed(hass, entry)  # closes the window (+150 → 360 paired)
    await hass.async_block_till_done()
    economics = get_runtime_data(entry).economics
    assert isinstance(economics, TokenEconomics)
    return economics


async def test_cumulative_totals_survive_restart(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """RestoreEntity persistence: energy/spend/savings/per-model ledger
    survive an entry reload (the HA restart equivalent)."""
    aioclient_mock.get(PRICE_URL, json=model_info_payload(f"http://{HOST}:6001/v1"))
    holder: dict[str, Any] = {"payload": services_payload(vllm_record())}
    entry = await _setup(
        hass,
        aioclient_mock,
        holder,
        options={CONF_LITELLM_ADMIN_KEY: ADMIN_KEY, CONF_FX_RATE: 1.0},
    )
    economics = await _accrue_cumulative_totals(hass, aioclient_mock, holder, entry)
    snapshot = economics.persisted_state()
    assert snapshot["energy_kwh"] > 0.0
    assert snapshot["inference_kwh"] + snapshot["idle_kwh"] == pytest.approx(
        snapshot["energy_kwh"]
    )
    assert snapshot["spend_total"] is not None and snapshot["spend_total"] > 0.0
    assert snapshot["savings_total"] is not None
    assert MODEL in snapshot["model_saved"]

    registry = _registry_entries(hass, entry)
    restore_data = async_get_restore_state(hass)
    by_entity: dict[str, Any] = {}
    for record in restore_data.async_get_stored_states():
        by_entity[record.state.entity_id] = record
    for suffix in ("energy", "token_spend_total", "token_savings_total"):
        entity_id = registry[f"{DEVICE_ID}-{suffix}"].entity_id
        assert entity_id is not None
        assert entity_id in restore_data.entities
        assert entity_id in by_entity  # RestoreEntity dump includes it
    savings_id = registry[f"{DEVICE_ID}-token_savings_total"].entity_id
    assert savings_id is not None
    savings_record = by_entity[savings_id]
    assert savings_record.extra_data is not None
    extra = savings_record.extra_data.as_dict()
    assert extra["model_saved"][MODEL] == pytest.approx(snapshot["model_saved"][MODEL])
    assert extra["savings_total"] == pytest.approx(snapshot["savings_total"])

    # Reload = HA restart: unload dumps the RestoreEntity records, setup
    # rehydrates the engine before the first tick.
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    restored = get_runtime_data(entry).economics
    assert isinstance(restored, TokenEconomics)
    assert restored.restored_from_storage
    assert restored.energy_kwh == pytest.approx(snapshot["energy_kwh"], rel=0.05)
    payload = restored.persisted_state()
    assert payload["inference_kwh"] + payload["idle_kwh"] == pytest.approx(
        payload["energy_kwh"]
    )
    assert payload["inference_kwh"] == pytest.approx(
        snapshot["inference_kwh"], rel=0.05
    )
    assert payload["idle_kwh"] == pytest.approx(snapshot["idle_kwh"], rel=0.05)
    assert payload["spend_total"] == pytest.approx(snapshot["spend_total"], rel=0.05)
    assert payload["savings_total"] == pytest.approx(
        snapshot["savings_total"], rel=0.05
    )
    assert payload["model_saved"][MODEL] == pytest.approx(
        snapshot["model_saved"][MODEL], rel=0.05
    )
    assert _float(_state(hass, entry, "energy")) == pytest.approx(
        round(snapshot["energy_kwh"], 4), abs=0.0001
    )
    assert _float(_state(hass, entry, "token_spend_total")) == pytest.approx(
        round(snapshot["spend_total"], 4), abs=0.0001
    )
    assert _float(_state(hass, entry, "token_savings_total")) == pytest.approx(
        round(snapshot["savings_total"], 4), abs=0.0001
    )


async def test_cumulative_totals_survive_toggle_off_restart(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Cost tracking off at shutdown must not reset restored totals."""
    aioclient_mock.get(PRICE_URL, json=model_info_payload(f"http://{HOST}:6001/v1"))
    holder: dict[str, Any] = {"payload": services_payload(vllm_record())}
    entry = await _setup(
        hass,
        aioclient_mock,
        holder,
        options={CONF_LITELLM_ADMIN_KEY: ADMIN_KEY, CONF_FX_RATE: 1.0},
    )
    economics = await _accrue_cumulative_totals(hass, aioclient_mock, holder, entry)
    snapshot = economics.persisted_state()
    assert snapshot["spend_total"] is not None and snapshot["spend_total"] > 0.0
    assert snapshot["savings_total"] is not None
    assert MODEL in snapshot["model_saved"]

    # Shutdown/reload with the toggle OFF: states render unknown, but the
    # raw totals round-trip through extra restore data.
    hass.config_entries.async_update_entry(
        entry,
        options={**entry.options, CONF_COST_TRACKING_ENABLED: False},
    )
    await hass.async_block_till_done()
    off_engine = get_runtime_data(entry).economics
    assert isinstance(off_engine, TokenEconomics)
    assert off_engine.restored_from_storage
    off_payload = off_engine.persisted_state()
    assert off_payload["spend_total"] == pytest.approx(snapshot["spend_total"])
    assert off_payload["savings_total"] == pytest.approx(snapshot["savings_total"])
    assert off_payload["model_saved"][MODEL] == pytest.approx(
        snapshot["model_saved"][MODEL]
    )
    for suffix in ("token_spend_total", "token_savings_total"):
        state = _state(hass, entry, suffix)
        assert state is not None and state.state == "unknown"

    # Toggle back ON with another reload: the restored totals reappear.
    hass.config_entries.async_update_entry(
        entry,
        options={**entry.options, CONF_COST_TRACKING_ENABLED: True},
    )
    await hass.async_block_till_done()
    on_engine = get_runtime_data(entry).economics
    assert isinstance(on_engine, TokenEconomics)
    on_payload = on_engine.persisted_state()
    assert on_payload["spend_total"] == pytest.approx(snapshot["spend_total"])
    assert on_payload["savings_total"] == pytest.approx(snapshot["savings_total"])
    assert _float(_state(hass, entry, "token_spend_total")) == pytest.approx(
        round(snapshot["spend_total"], 4), abs=0.0001
    )
    assert _float(_state(hass, entry, "token_savings_total")) == pytest.approx(
        round(snapshot["savings_total"], 4), abs=0.0001
    )


async def test_cumulative_unknown_vs_zero_states(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Unresolved pricing renders unknown; resolved price renders real 0.0."""
    holder: dict[str, Any] = {"payload": services_payload()}
    entry = await _setup(hass, aioclient_mock, holder)
    for suffix in ("token_spend_total", "token_savings_total"):
        state = _state(hass, entry, suffix)
        assert state is not None and state.state == "unknown", suffix

    await _panel_price(hass, entry, number=3.6)
    spend = _state(hass, entry, "token_spend_total")
    assert spend is not None and _float(spend) == pytest.approx(0.0)
    # No cloud side/FX yet: savings stays honestly unknown, not 0.0.
    savings = _state(hass, entry, "token_savings_total")
    assert savings is not None and savings.state == "unknown"


async def test_cloud_attributes_gated_when_cost_tracking_off(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(PRICE_URL, json=model_info_payload(f"http://{HOST}:6001/v1"))
    holder: dict[str, Any] = {"payload": services_payload(vllm_record())}
    entry = await _setup(
        hass,
        aioclient_mock,
        holder,
        options={
            CONF_LITELLM_ADMIN_KEY: ADMIN_KEY,
            CONF_FX_RATE: 1.0,
            CONF_COST_TRACKING_ENABLED: False,
        },
    )
    await _two_ticks(hass, entry, holder)
    cloud = _state(hass, entry, "token_cost_cloud")
    assert cloud is not None and cloud.state == "unknown"
    assert "per_model" not in cloud.attributes
    assert "fx_rate" not in cloud.attributes
    economics = get_runtime_data(entry).economics
    assert isinstance(economics, TokenEconomics)
    assert economics.cloud_per_model == {}


async def test_litellm_pricing_drives_cloud_and_savings(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(PRICE_URL, json=model_info_payload(f"http://{HOST}:6001/v1"))
    holder: dict[str, Any] = {"payload": services_payload(vllm_record())}
    entry = await _setup(
        hass,
        aioclient_mock,
        holder,
        options={CONF_LITELLM_ADMIN_KEY: ADMIN_KEY, CONF_FX_RATE: 1.0},
    )
    await _panel_price(hass, entry, number=3.6)
    services = get_runtime_data(entry).services
    assert services is not None
    # Sequence: baseline, the grown window, a telemetry CHARGE,
    # then the closing feed — the window marginal pairs the charged spend
    # with the 220 served tokens.
    await _feed(hass, entry)
    await services.async_refresh()
    await hass.async_block_till_done()
    holder["payload"] = services_payload(vllm_record(1150.0, 470.0), litellm_record())
    await _feed(hass, entry)
    await _charge(hass, entry)
    holder["payload"] = services_payload(vllm_record(1150.0, 470.0), litellm_record())
    await _feed(hass, entry)
    # The pricing poll rides the services coordinator: one refresh binds
    # the litellm rows (the pairing itself is feed-driven).
    await services.async_refresh()
    await hass.async_block_till_done()

    cloud = _state(hass, entry, "token_cost_cloud")
    assert cloud is not None and cloud.state != "unknown"
    # display-currency units + the FX row in the attrs.
    assert cloud.attributes["unit_of_measurement"] == "EUR/1M tokens"
    assert cloud.attributes["fx_rate"] == pytest.approx(1.0)
    assert cloud.attributes["fx_source"] == "manual"
    per_model = cloud.attributes["per_model"]
    assert per_model[MODEL]["local"] is True
    assert per_model[MODEL]["usd_per_mtok_in"] == pytest.approx(1.0)
    assert per_model[MODEL]["usd_per_mtok_out"] == pytest.approx(2.0)
    # Blend weighted by the ACTUAL cumulative ratio 1150/470 (FX 1.0: the
    # display value equals the USD blend).
    blend = (1150.0 * 1.0 + 470.0 * 2.0) / (1150.0 + 470.0)
    assert _float(cloud) == pytest.approx(blend, rel=0.01)

    # The local state is the WINDOWED marginal: charged spend
    # over the paired 220 tokens — numeric once a pairing closed, and the
    # attrs carry the audit trail (window + basis; the lifetime companion
    # equals the single window).
    local_state = _state(hass, entry, "token_cost_local")
    local_cost = _float(local_state)
    assert local_cost is not None and local_cost > 0.0
    savings = _float(_state(hass, entry, "token_savings_rate"))
    assert savings is not None
    assert local_state is not None
    assert local_state.attributes["window_tokens"] == pytest.approx(220.0)
    # Published state is quantized to its display precision; audit attrs keep
    # the raw marginal.
    assert local_state.attributes["local_window"] == pytest.approx(
        local_cost, abs=0.001
    )
    assert local_state.attributes["local_lifetime"] == pytest.approx(
        local_cost, abs=0.001
    )
    # The parity identity: cloud (all classes) − local (all classes).
    assert savings == pytest.approx(blend - local_cost, rel=0.05)
    # The per-server sensor carries the model's blended price + the
    # engine-aggregate label.
    tps_state = _state(hass, entry, "llm_vllm_6001_tokens_per_second")
    assert tps_state is not None
    assert tps_state.attributes["engine_aggregate"] is True
    assert tps_state.attributes["models"][MODEL]["usd_per_mtok"] == pytest.approx(
        blend, rel=0.01
    )
    # Savings accrues ON THE PAIRED WINDOW (the basis rides the attrs).
    savings_state = _state(hass, entry, "token_savings_total")
    assert savings_state is not None
    assert savings_state.attributes["unit_of_measurement"] == "EUR"
    savings_total = _float(savings_state)
    assert savings_total is not None and savings_total >= 0.0


async def test_litellm_port_option_drives_pricing(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """The ``litellm_port`` option overrides the detected record's port for
    the pricing probe (item 2)."""
    override_url = f"http://{HOST}:4000/v1/model/info"
    hits: list[str] = []

    async def _record_price(
        method: str, url: Any, data: Any
    ) -> AiohttpClientMockResponse:
        hits.append(str(url))
        return AiohttpClientMockResponse(
            method="get",
            url=url,
            status=200,
            json=model_info_payload(f"http://{HOST}:6001/v1"),
        )

    aioclient_mock.get(PRICE_URL, side_effect=_record_price)
    aioclient_mock.get(override_url, side_effect=_record_price)
    holder: dict[str, Any] = {
        "payload": services_payload(litellm_record(8000), vllm_record())
    }
    entry = await _setup(
        hass,
        aioclient_mock,
        holder,
        options={
            CONF_LITELLM_ADMIN_KEY: ADMIN_KEY,
            CONF_FX_RATE: 1.0,
            CONF_LITELLM_PORT: 4000,
        },
    )
    await _panel_price(hass, entry, number=3.6)
    await _two_ticks(hass, entry, holder)

    cloud = _state(hass, entry, "token_cost_cloud")
    assert cloud is not None and cloud.state != "unknown"
    # The pricing fetches hit the OVERRIDE port only.
    assert hits, "the pricing poll never ran"
    assert set(hits) == {override_url}


async def test_litellm_remote_host_is_attrs_only(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """A deployment on ANOTHER host never counts toward this device."""
    aioclient_mock.get(
        PRICE_URL, json=model_info_payload("http://192.168.99.99:6001/v1")
    )
    holder: dict[str, Any] = {"payload": services_payload(vllm_record())}
    entry = await _setup(
        hass,
        aioclient_mock,
        holder,
        options={CONF_LITELLM_ADMIN_KEY: ADMIN_KEY},
    )
    await _two_ticks(hass, entry, holder)

    cloud = _state(hass, entry, "token_cost_cloud")
    assert cloud is not None and cloud.state == "unknown"
    assert cloud.attributes["per_model"][MODEL]["local"] is False
    assert cloud.attributes["per_model"][MODEL]["usd_per_mtok"] is None
    savings = _state(hass, entry, "token_savings_rate")
    assert savings is not None and savings.state == "unknown"


async def test_keyless_degradation(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """No admin key => cloud/savings None (never unavailable-spam), the
    energy side keeps working off the Energy panel's price."""
    holder: dict[str, Any] = {"payload": services_payload(vllm_record())}
    entry = await _setup(hass, aioclient_mock, holder)
    await _panel_price(hass, entry, number=3.6)
    services = get_runtime_data(entry).services
    assert services is not None
    # baseline → window → charge → closing feed (the local side
    # is energy-derived; it pairs without any litellm key).
    await _feed(hass, entry)
    await services.async_refresh()
    await hass.async_block_till_done()
    holder["payload"] = services_payload(vllm_record(1150.0, 470.0))
    await _feed(hass, entry)
    await _charge(hass, entry)
    holder["payload"] = services_payload(vllm_record(1150.0, 470.0))
    await _feed(hass, entry)

    cloud = _state(hass, entry, "token_cost_cloud")
    assert cloud is not None and cloud.state == "unknown"
    assert cloud.attributes["per_model"] == {}
    savings = _state(hass, entry, "token_savings_rate")
    assert savings is not None and savings.state == "unknown"
    # The local side is panel-price-driven, not key-driven: the window
    # paired and the state is numeric.
    local_cost = _state(hass, entry, "token_cost_local")
    assert local_cost is not None and local_cost.state != "unknown"
    assert local_cost.attributes["price_source"] == "static"
    assert local_cost.attributes["price_per_kwh"] == pytest.approx(3.6)
    assert local_cost.attributes["currency"] == "EUR"  # hass.config.currency in tests
    assert local_cost.attributes["unit_of_measurement"] == "EUR/1M tokens"
    assert local_cost.attributes["window_tokens"] == pytest.approx(220.0)


async def test_panel_entity_price_wins(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """The panel's price ENTITY mode: its state is the price, its unit
    carries the currency (PLN/kWh → PLN)."""
    hass.states.async_set("sensor.tariff", "0.72", {"unit_of_measurement": "PLN/kWh"})
    holder: dict[str, Any] = {"payload": services_payload()}
    entry = await _setup(hass, aioclient_mock, holder)
    await _panel_price(hass, entry, entity="sensor.tariff")

    economics = get_runtime_data(entry).economics
    assert isinstance(economics, TokenEconomics)
    assert economics.price_per_kwh == pytest.approx(0.72)
    assert economics.price_source == "entity"
    assert economics.currency == "PLN"
    local_cost = _state(hass, entry, "token_cost_local")
    assert local_cost is not None
    assert local_cost.attributes["unit_of_measurement"] == "PLN/1M tokens"


async def test_repair_issue_lifecycle(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Cost tracking on + no panel price => the repair issue is raised;
    configuring the panel clears it."""
    holder: dict[str, Any] = {"payload": services_payload()}
    await _setup(hass, aioclient_mock, holder)

    issue_id = f"{ISSUE_ENERGY_PRICE}_{DEVICE_ID}"
    registry = ir.async_get(hass)
    assert registry.async_get_issue(DOMAIN, issue_id) is not None

    entry = next(e for e in hass.config_entries.async_entries("jolt"))
    await _panel_price(hass, entry, number=3.6)
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is None


async def test_repair_issue_absent_when_tracking_off(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """The toggle off makes the panel price irrelevant — no issue."""
    holder: dict[str, Any] = {"payload": services_payload()}
    await _setup(
        hass,
        aioclient_mock,
        holder,
        options={CONF_COST_TRACKING_ENABLED: False},
    )
    issue_id = f"{ISSUE_ENERGY_PRICE}_{DEVICE_ID}"
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is None


async def test_unified_grid_price_populates_derived_sensors(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """HA 2026.12 unified flat grid prefs resolve the price and every
    derived money sensor becomes numeric (and the repair issue clears)."""
    aioclient_mock.get(PRICE_URL, json=model_info_payload(f"http://{HOST}:6001/v1"))
    holder: dict[str, Any] = {"payload": services_payload(vllm_record())}
    entry = await _setup(
        hass,
        aioclient_mock,
        holder,
        options={CONF_LITELLM_ADMIN_KEY: ADMIN_KEY, CONF_FX_RATE: 1.0},
    )
    await _panel_price(hass, entry, number=3.6, unified=True)
    services = get_runtime_data(entry).services
    assert services is not None
    await _feed(hass, entry)
    await services.async_refresh()
    await hass.async_block_till_done()
    holder["payload"] = services_payload(vllm_record(1150.0, 470.0), litellm_record())
    await _feed(hass, entry)
    await _charge(hass, entry)
    holder["payload"] = services_payload(vllm_record(1150.0, 470.0), litellm_record())
    await _feed(hass, entry)
    await services.async_refresh()
    await hass.async_block_till_done()

    for suffix in ("token_cost_local", "token_cost_cloud", "token_savings_rate"):
        assert _float(_state(hass, entry, suffix)) is not None, suffix
    issue_id = f"{ISSUE_ENERGY_PRICE}_{DEVICE_ID}"
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is None


async def test_repair_issue_isolated_per_config_entry(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Each entry owns its per-device issue id: entry A resolving must not
    delete entry B's unresolved issue or leave B permanently suppressed."""
    holder: dict[str, Any] = {"payload": services_payload()}
    entry_a = await _setup(hass, aioclient_mock, holder)

    device_b = "9e8d7c6b5a4f3e2d"
    entry_b = MockConfigEntry(
        domain=DOMAIN,
        data={**ENTRY_DATA, CONF_DEVICE_ID: device_b},
        unique_id=device_b,
        title="Jetson test B",
        options=dict(BASE_OPTIONS),
    )
    entry_b.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry_b.entry_id)
    await hass.async_block_till_done()

    issue_a = f"{ISSUE_ENERGY_PRICE}_{DEVICE_ID}"
    issue_b = f"{ISSUE_ENERGY_PRICE}_{device_b}"
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue_a) is not None
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue_b) is not None

    # Entry A resolves; entry B remains unresolved and its issue survives.
    await _panel_price(hass, entry_a, number=3.6)
    await get_runtime_data(entry_b).coordinator.async_refresh()
    await hass.async_block_till_done()
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue_a) is None
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue_b) is not None

    # Resolving B clears B's issue without resurrecting A's.
    await _panel_price(hass, entry_b, number=3.6, device_id=device_b)
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue_b) is None
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue_a) is None


async def test_cost_tracking_toggle_gates_money(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(PRICE_URL, json=model_info_payload(f"http://{HOST}:6001/v1"))
    holder: dict[str, Any] = {"payload": services_payload(vllm_record())}
    entry = await _setup(
        hass,
        aioclient_mock,
        holder,
        options={
            CONF_LITELLM_ADMIN_KEY: ADMIN_KEY,
            CONF_COST_TRACKING_ENABLED: False,
        },
    )
    await _two_ticks(hass, entry, holder)

    for suffix in (
        "token_cost_local",
        "token_cost_cloud",
        "token_savings_rate",
        "token_savings_total",
        "token_spend_total",
    ):
        state = _state(hass, entry, suffix)
        assert state is not None, suffix
        assert state.state == "unknown", suffix
    # The non-cost sensors keep working.
    energy = _state(hass, entry, "energy")
    assert energy is not None and energy.state != "unknown"
    tps = _state(hass, entry, "llm_vllm_6001_tokens_per_second")
    assert tps is not None and tps.state != "unknown"


# --------------------------------------------------------------- per-server --


async def test_tokens_per_second_sensor_lifecycle(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """None until two samples, then the rate + per-model attrs; the services
    sensors (models / loaded model / binary) are untouched."""
    holder: dict[str, Any] = {"payload": services_payload(vllm_record())}
    entry = await _setup(hass, aioclient_mock, holder)

    tps_suffix = "llm_vllm_6001_tokens_per_second"
    reg = _registry_entries(hass, entry)[f"{DEVICE_ID}-{tps_suffix}"]
    assert reg.entity_id is not None
    # The frozen contract's entity-id shape.
    assert reg.entity_id.endswith("llm_vllm_6001_tokens_per_second")
    # First sample: no rate yet -> unknown.
    assert _state(hass, entry, tps_suffix).state == "unknown"

    await _two_ticks(hass, entry, holder)
    state = _state(hass, entry, tps_suffix)
    assert state is not None and state.state != "unknown"
    assert _float(state) is not None and _float(state) > 0.0
    assert state.attributes["unit_of_measurement"] == "tok/s"
    assert state.attributes["icon"] == "mdi:counter"
    attrs = state.attributes
    assert attrs["prompt_tps"] > 0.0
    assert attrs["completion_tps"] > 0.0
    model_row = attrs["models"][MODEL]
    assert model_row["tok_s"] > 0.0
    assert (model_row["prompt"], model_row["completion"]) == (1150.0, 470.0)

    # UNCHANGED contract rows still exist beside it. the vllm
    # loaded_model row is GONE (no load/unload source — the gate).
    registry = _registry_entries(hass, entry)
    for suffix in ("llm_vllm_6001", "llm_vllm_6001_models"):
        assert f"{DEVICE_ID}-{suffix}" in registry
    assert f"{DEVICE_ID}-llm_vllm_6001_loaded_model" not in registry


async def test_tokens_per_second_reset_guard(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """An engine restart (counters fall) drops the rate until re-established."""
    holder: dict[str, Any] = {"payload": services_payload(vllm_record())}
    entry = await _setup(hass, aioclient_mock, holder)
    await _two_ticks(hass, entry, holder)
    suffix = "llm_vllm_6001_tokens_per_second"
    assert _state(hass, entry, suffix).state != "unknown"

    # Restarted engine: tiny counters — the interval is discarded.
    holder["payload"] = services_payload(vllm_record(5.0, 2.0))
    await _feed(hass, entry)
    assert _state(hass, entry, suffix).state == "unknown"

    # Next clean pair: the rate comes back.
    holder["payload"] = services_payload(vllm_record(15.0, 7.0))
    await _feed(hass, entry)
    assert _state(hass, entry, suffix).state != "unknown"


# ------------------------------------------- T37 split rates + totals --

_SPLIT_ENGINE_TAILS = (
    "tokens_per_second",
    "prefill_tokens_per_second",
    "decode_tokens_per_second",
    "prefill_tokens_total",
    "decode_tokens_total",
)


async def test_t37_split_rate_and_total_entities_matrix(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Engine-only phase-rate + lifetime-total rows; litellm gets none."""
    holder: dict[str, Any] = {
        "payload": services_payload(
            vllm_record(), tensorfold_record(), litellm_record(8000)
        )
    }
    entry = await _setup(hass, aioclient_mock, holder)
    registry = _registry_entries(hass, entry)

    for kind, port in (("vllm", 6001), ("tensorfold", 8888)):
        for tail in _SPLIT_ENGINE_TAILS:
            unique_id = f"{DEVICE_ID}-llm_{kind}_{port}_{tail}"
            assert unique_id in registry, unique_id
            reg = registry[unique_id]
            assert reg.entity_id is not None
            assert reg.entity_id.endswith(f"llm_{kind}_{port}_{tail}")
    for tail in _SPLIT_ENGINE_TAILS:
        assert f"{DEVICE_ID}-llm_litellm_8000_{tail}" not in registry, tail
    # The litellm metadata surface stays untouched.
    assert f"{DEVICE_ID}-llm_litellm_8000_models" in registry


async def test_t37_split_rates_totals_first_sample_then_growth(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Totals show first-sample lifetime counters; rates match phase legs."""
    holder: dict[str, Any] = {
        "payload": services_payload(
            vllm_record(1000.0, 400.0, sampled_at=_stamp_at(1000))
        )
    }
    entry = await _setup(hass, aioclient_mock, holder)
    await _feed(hass, entry)

    prefill_total = _state(hass, entry, "llm_vllm_6001_prefill_tokens_total")
    decode_total = _state(hass, entry, "llm_vllm_6001_decode_tokens_total")
    assert prefill_total is not None and prefill_total.state != "unknown"
    assert decode_total is not None and decode_total.state != "unknown"
    assert _float(prefill_total) == pytest.approx(1000.0)
    assert _float(decode_total) == pytest.approx(400.0)
    for total in (prefill_total, decode_total):
        assert total.attributes["unit_of_measurement"] == "tokens"
        assert total.attributes["state_class"] == "total_increasing"
        assert total.attributes["icon"] == "mdi:counter"
    # First sample: every rate (including the combined one) still unknown.
    for tail in (
        "tokens_per_second",
        "prefill_tokens_per_second",
        "decode_tokens_per_second",
    ):
        state = _state(hass, entry, f"llm_vllm_6001_{tail}")
        assert state is not None and state.state == "unknown", tail

    holder["payload"] = services_payload(
        vllm_record(1150.0, 470.0, sampled_at=_stamp_at(1010))
    )
    await _feed(hass, entry)

    prefill = _state(hass, entry, "llm_vllm_6001_prefill_tokens_per_second")
    decode = _state(hass, entry, "llm_vllm_6001_decode_tokens_per_second")
    combined = _state(hass, entry, "llm_vllm_6001_tokens_per_second")
    assert prefill is not None and _float(prefill) == pytest.approx(15.0)
    assert decode is not None and _float(decode) == pytest.approx(7.0)
    assert combined is not None and _float(combined) == pytest.approx(22.0)
    assert combined.attributes["prompt_tps"] == pytest.approx(15.0)
    assert combined.attributes["completion_tps"] == pytest.approx(7.0)
    for state, name in (
        (prefill, "llm vllm 6001 prefill tokens per second"),
        (decode, "llm vllm 6001 decode tokens per second"),
    ):
        assert state.attributes["unit_of_measurement"] == "tok/s"
        assert state.attributes["state_class"] == "measurement"
        assert state.attributes["icon"] == "mdi:counter"
        assert state.attributes["friendly_name"].endswith(name)
    # Lifetime totals grew with the counters.
    assert _float(
        _state(hass, entry, "llm_vllm_6001_prefill_tokens_total")
    ) == pytest.approx(1150.0)
    assert _float(
        _state(hass, entry, "llm_vllm_6001_decode_tokens_total")
    ) == pytest.approx(470.0)


async def test_t37_split_totals_reset_absent_and_stale_behavior(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Reset/absent samples drop to unknown; stale/duplicate samples hold."""
    holder: dict[str, Any] = {
        "payload": services_payload(
            vllm_record(1000.0, 400.0, sampled_at=_stamp_at(1000))
        )
    }
    entry = await _setup(hass, aioclient_mock, holder)
    await _feed(hass, entry)
    holder["payload"] = services_payload(
        vllm_record(1150.0, 470.0, sampled_at=_stamp_at(1010))
    )
    await _feed(hass, entry)
    assert _float(
        _state(hass, entry, "llm_vllm_6001_prefill_tokens_total")
    ) == pytest.approx(1150.0)

    # Out-of-order older stamp: ignored — totals never regress.
    holder["payload"] = services_payload(
        vllm_record(900.0, 300.0, sampled_at=_stamp_at(1005))
    )
    await _feed(hass, entry)
    assert _float(
        _state(hass, entry, "llm_vllm_6001_prefill_tokens_total")
    ) == pytest.approx(1150.0)
    assert _float(
        _state(hass, entry, "llm_vllm_6001_decode_tokens_total")
    ) == pytest.approx(470.0)
    # Duplicate stamp: skipped whole — totals keep the last accepted values.
    holder["payload"] = services_payload(
        vllm_record(999.0, 999.0, sampled_at=_stamp_at(1010))
    )
    await _feed(hass, entry)
    assert _float(
        _state(hass, entry, "llm_vllm_6001_prefill_tokens_total")
    ) == pytest.approx(1150.0)

    # Reset guard (counters fall): rates and totals drop to unknown.
    holder["payload"] = services_payload(
        vllm_record(5.0, 2.0, sampled_at=_stamp_at(1020))
    )
    await _feed(hass, entry)
    for suffix in (
        "llm_vllm_6001_prefill_tokens_per_second",
        "llm_vllm_6001_decode_tokens_per_second",
        "llm_vllm_6001_prefill_tokens_total",
        "llm_vllm_6001_decode_tokens_total",
    ):
        state = _state(hass, entry, suffix)
        assert state is not None and state.state == "unknown", suffix

    # Next clean sample re-establishes rates and totals.
    holder["payload"] = services_payload(
        vllm_record(15.0, 7.0, sampled_at=_stamp_at(1030))
    )
    await _feed(hass, entry)
    assert _float(
        _state(hass, entry, "llm_vllm_6001_prefill_tokens_per_second")
    ) == pytest.approx(1.0)
    assert _float(
        _state(hass, entry, "llm_vllm_6001_decode_tokens_per_second")
    ) == pytest.approx(0.5)
    assert _float(
        _state(hass, entry, "llm_vllm_6001_prefill_tokens_total")
    ) == pytest.approx(15.0)
    assert _float(_state(hass, entry, "llm_vllm_6001_decode_tokens_total")) == (
        pytest.approx(7.0)
    )

    # Metrics block absent: totals and rates drop back to unknown.
    bare = vllm_record()
    bare.pop("metrics")
    holder["payload"] = services_payload(bare)
    await _feed(hass, entry)
    for suffix in (
        "llm_vllm_6001_tokens_per_second",
        "llm_vllm_6001_prefill_tokens_total",
        "llm_vllm_6001_decode_tokens_total",
    ):
        state = _state(hass, entry, suffix)
        assert state is not None and state.state == "unknown", suffix


async def test_t37_tensorfold_live_split_rates_on_first_sample(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Tensorfold live prefill/decode rates resolve on the first sample."""
    stamp = _stamp_at(2000)
    live = {
        "decode_tps": 40.0,
        "prefill_tps": 10.0,
        "requests_running": 1.0,
        "requests_waiting": 0.0,
        "generation_tokens_running": 12.0,
        "sampled_at": stamp,
        "source": "health",
    }
    holder: dict[str, Any] = {
        "payload": services_payload(
            tensorfold_record(sampled_at=stamp, live=live), litellm_record(8000)
        )
    }
    entry = await _setup(hass, aioclient_mock, holder)
    await _feed(hass, entry)

    assert _float(
        _state(hass, entry, "llm_tensorfold_8888_prefill_tokens_per_second")
    ) == pytest.approx(10.0)
    assert _float(
        _state(hass, entry, "llm_tensorfold_8888_decode_tokens_per_second")
    ) == pytest.approx(40.0)
    assert _float(_state(hass, entry, "llm_tensorfold_8888_tokens_per_second")) == (
        pytest.approx(50.0)
    )
    assert _float(_state(hass, entry, "llm_tensorfold_8888_prefill_tokens_total")) == (
        pytest.approx(1000.0)
    )
    assert _float(_state(hass, entry, "llm_tensorfold_8888_decode_tokens_total")) == (
        pytest.approx(200.0)
    )


# ------------------------------------------------------------ options push --


async def test_round11_options_pushed_to_agent(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """The services block rides the agent's options route: scrape cadence +
    litellm pair + extra ports (presence-is-the-intent shape)."""
    sent: dict[str, Any] = {}

    async def _capture(method: str, url: Any, data: Any) -> AiohttpClientMockResponse:
        sent["method"] = method
        sent["url"] = str(url)
        sent["data"] = data
        return AiohttpClientMockResponse(
            method="post", url=url, status=200, json={"servers": [], "meta": {}}
        )

    aioclient_mock.post(OPTIONS_URL, side_effect=_capture)
    holder: dict[str, Any] = {"payload": services_payload()}
    await _setup(
        hass,
        aioclient_mock,
        holder,
        options={
            CONF_SERVICES_EXTRA_PORTS: "6001, 7000, junk",
            CONF_METRICS_INTERVAL: 15,
            CONF_LITELLM_ADMIN_KEY: ADMIN_KEY,
            CONF_LITELLM_PORT: 4000,
        },
    )

    assert sent["url"] == OPTIONS_URL
    body = sent["data"]
    if isinstance(body, (str, bytes)):
        body = json.loads(body)
    assert body == {
        "services": {
            "interval": 60.0,
            "metrics_interval": 15.0,
            "litellm_key": ADMIN_KEY,
            "litellm_port": 4000,
            "extra_ports": [6001, 7000],
        }
    }


async def test_round11_options_push_defaults(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """With nothing configured the push still happens (the cadence is
    always meaningful) and carries the CLEARING shapes: empty key, null
    port, empty extra list."""
    sent: dict[str, Any] = {}

    async def _capture(method: str, url: Any, data: Any) -> AiohttpClientMockResponse:
        sent["data"] = data
        return AiohttpClientMockResponse(
            method="post", url=url, status=200, json={"servers": [], "meta": {}}
        )

    aioclient_mock.post(OPTIONS_URL, side_effect=_capture)
    holder: dict[str, Any] = {"payload": services_payload()}
    await _setup(hass, aioclient_mock, holder)

    body = sent["data"]
    if isinstance(body, (str, bytes)):
        body = json.loads(body)
    assert body == {
        "services": {
            "interval": 60.0,  # the default scan interval
            "metrics_interval": 5.0,  # the default cadence
            "litellm_key": "",
            "litellm_port": None,
            "extra_ports": [],
        }
    }


# ------------------------------------------------ engines-only card --


async def test_round12_litellm_gets_no_tps_entity(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """litellm left the token accounting AND the card: no throughput
    sensor is created for it, while the metadata surface (models sensor,
    connectivity binary) stays and the engine keeps its own."""
    holder: dict[str, Any] = {
        "payload": services_payload(vllm_record(), litellm_record(8000))
    }
    entry = await _setup(hass, aioclient_mock, holder)
    await _two_ticks(hass, entry, holder)

    registry = _registry_entries(hass, entry)
    keys = set(registry)
    assert f"{DEVICE_ID}-llm_litellm_8000_tokens_per_second" not in keys
    assert f"{DEVICE_ID}-llm_vllm_6001_tokens_per_second" in keys
    # The litellm metadata surface survives — models row only (
    # the proxy gets no loaded_model row; it can't express load state).
    assert f"{DEVICE_ID}-llm_litellm_8000_models" in keys
    assert f"{DEVICE_ID}-llm_litellm_8000_loaded_model" not in keys
    # The rollup is engines-only: the device tok/s equals the engine's.
    engine = get_runtime_data(entry).economics
    assert set(engine.server_rates) == {("vllm", 6001)}


def test_round12_legacy_litellm_tps_registry_is_purged(hass: HomeAssistant) -> None:
    """The one-time migration sweep removes the retired litellm tps
    registry entries (and ONLY those) on the next setup."""
    from custom_components.jolt.sensor import _purge_litellm_tps

    entry = MockConfigEntry(domain=DOMAIN, data=dict(ENTRY_DATA), unique_id=DEVICE_ID)
    entry.add_to_hass(hass)
    registry = er.async_get(hass)
    legacy = registry.async_get_or_create(
        "sensor",
        DOMAIN,
        f"{DEVICE_ID}-llm_litellm_8000_tokens_per_second",
        config_entry=entry,
        suggested_object_id="llm_litellm_8000_tokens_per_second",
    )
    keeper = registry.async_get_or_create(
        "sensor",
        DOMAIN,
        f"{DEVICE_ID}-llm_litellm_8000_models",
        config_entry=entry,
        suggested_object_id="llm_litellm_8000_models",
    )
    assert legacy.entity_id is not None and keeper.entity_id is not None

    _purge_litellm_tps(registry, entry.entry_id)

    assert registry.async_get_entity_id("sensor", DOMAIN, legacy.unique_id) is None
    assert registry.async_get_entity_id("sensor", DOMAIN, keeper.unique_id) is not None


def test_round14_retired_loaded_models_sweep(hass: HomeAssistant) -> None:
    """The one-time sweep removes the NON-capable kinds' loaded_model rows
    (vllm/litellm/anything without a loaded source) and never touches the
    capable kinds' (ollama/triton) — own-suffix-only, idempotent."""
    from custom_components.jolt.sensor import _purge_retired_loaded_models

    entry = MockConfigEntry(domain=DOMAIN, data=dict(ENTRY_DATA), unique_id=DEVICE_ID)
    entry.add_to_hass(hass)
    registry = er.async_get(hass)

    def _make(kind: str, port: int) -> er.RegistryEntry:
        return registry.async_get_or_create(
            "sensor",
            DOMAIN,
            f"{DEVICE_ID}-llm_{kind}_{port}_loaded_model",
            config_entry=entry,
            suggested_object_id=f"llm_{kind}_{port}_loaded_model",
        )

    retired = [_make("vllm", 6001), _make("litellm", 8000), _make("unknown", 9000)]
    kept = [_make("ollama", 11434), _make("triton", 8001)]
    for reg in retired + kept:
        assert reg.entity_id is not None

    _purge_retired_loaded_models(registry, entry.entry_id)

    for reg in retired:
        assert registry.async_get_entity_id("sensor", DOMAIN, reg.unique_id) is None
    for reg in kept:
        assert registry.async_get_entity_id("sensor", DOMAIN, reg.unique_id) is not None


async def test_round12_tps_attrs_carry_cache_and_lifetime(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Round-12 attr rows on the engine throughput sensor: the cached
    counter, the lifetime block (cached ⊆ prompt, total = prompt +
    completion) and the cache-read price the blend actually used."""
    aioclient_mock.get(
        PRICE_URL,
        json=model_info_payload(
            f"http://{HOST}:6001/v1", cache_read=1e-7, cache_creation=2e-7
        ),
    )
    holder: dict[str, Any] = {"payload": services_payload(vllm_record())}
    entry = await _setup(
        hass,
        aioclient_mock,
        holder,
        options={CONF_LITELLM_ADMIN_KEY: ADMIN_KEY, CONF_FX_RATE: 1.0},
    )
    await _panel_price(hass, entry, number=3.6)
    # Second sample: prompt grew to 1150 (of which 800 served from the
    # prefix cache), completion to 470.
    holder["payload"] = services_payload(
        vllm_record(1150.0, 470.0, cached=800.0), litellm_record()
    )
    await _feed(hass, entry)
    services = get_runtime_data(entry).services
    assert services is not None
    await services.async_refresh()
    await hass.async_block_till_done()

    state = _state(hass, entry, "llm_vllm_6001_tokens_per_second")
    assert state is not None and state.state != "unknown"
    row = state.attributes["models"][MODEL]
    # Old keys stable + the rows.
    assert row["prompt"] == pytest.approx(1150.0)
    assert row["completion"] == pytest.approx(470.0)
    assert row["cached"] == pytest.approx(800.0)
    assert row["lifetime"] == {
        "prompt": pytest.approx(1150.0),
        "completion": pytest.approx(470.0),
        "cached": pytest.approx(800.0),
        "total": pytest.approx(1620.0),
    }
    # The effective cache prices actually used: 1e-7 USD/token cache read
    # = 0.1 USD/1M, 2e-7 cache creation = 0.2 USD/1M. Round 12b renamed the
    # attr (cloud-leg clarity) — the old key is GONE.
    assert row["cloud_cache_usd_per_mtok"] == pytest.approx(0.1)
    assert row["cloud_cache_creation_usd_per_mtok"] == pytest.approx(0.2)
    assert "cache_usd_per_mtok" not in row
    # The blend split: new prompt 350 @0.2, cached 800 @0.1, 470 @2.0.
    blend = (350.0 * 0.2 + 800.0 * 0.1 + 470.0 * 2.0) / 1620.0
    assert row["usd_per_mtok"] == pytest.approx(blend, rel=0.01)

    # The cloud sensor's per-model rows carry the same cache rows.
    cloud = _state(hass, entry, "token_cost_cloud")
    assert cloud is not None
    cloud_row = cloud.attributes["per_model"][MODEL]
    assert cloud_row["cached"] == pytest.approx(800.0)
    assert cloud_row["cloud_cache_usd_per_mtok"] == pytest.approx(0.1)
    assert cloud_row["cloud_cache_creation_usd_per_mtok"] == pytest.approx(0.2)
    assert "cache_usd_per_mtok" not in cloud_row


async def test_round12_savings_attrs_per_model(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """The savings sensor's per-model rows: lifetime tokens + the ACCRUED
    saved total,
    honest None before the first accrual."""
    aioclient_mock.get(PRICE_URL, json=model_info_payload(f"http://{HOST}:6001/v1"))
    holder: dict[str, Any] = {"payload": services_payload(vllm_record())}
    entry = await _setup(
        hass,
        aioclient_mock,
        holder,
        options={CONF_LITELLM_ADMIN_KEY: ADMIN_KEY, CONF_FX_RATE: 1.0},
    )
    # Without a panel price the local side is unknown: tokens ride,
    # saved_total stays None (no accrual possible).
    await _two_ticks(hass, entry, holder)
    savings = _state(hass, entry, "token_savings_total")
    assert savings is not None
    row = savings.attributes["per_model"][MODEL]
    assert row["tokens"] == pytest.approx(1620.0)
    assert row["saved_total"] is None
    assert row["local_total"] is None
    assert row["cloud_total"] is None
    assert savings.attributes["local_total"] is None
    assert savings.attributes["cloud_total"] is None

    # With the panel price the local side resolves. the FIRST
    # gated feed establishes the pairing baseline AND keeps that tick's
    # 210-token delta pending (never dropped), a charge lands, and the
    # next window adds its 150 served tokens — 360 paired tokens total.
    await _panel_price(hass, entry, number=3.6)
    holder["payload"] = services_payload(vllm_record(1300.0, 530.0), litellm_record())
    await _feed(hass, entry)  # baseline (reference) tick + pending 210
    await _charge(hass, entry)
    holder["payload"] = services_payload(vllm_record(1400.0, 580.0), litellm_record())
    await _feed(hass, entry)  # the pairing window: +150 → 360
    savings = _state(hass, entry, "token_savings_total")
    assert savings is not None
    row = savings.attributes["per_model"][MODEL]
    local_state = _state(hass, entry, "token_cost_local")
    assert local_state is not None
    local_cost = _float(local_state)
    assert local_cost is not None
    # The paired window: 210 baseline + 150 window = 360 tokens. The
    # deployment declares no cache rates (both fall back to the input
    # price); cached is 0 here, so the plain ratio over the lifetime
    # counts (1400, 580) still applies. The ledger and the read share the
    # same window marginal — the identity is exact (raw audit attr).
    blend = (1400.0 * 1.0 + 580.0 * 2.0) / 1980.0
    raw_local = local_state.attributes["local_window"]
    assert row["tokens"] == pytest.approx(1980.0)
    assert row["saved_total"] == pytest.approx(
        (360.0 / 1_000_000.0) * (blend - raw_local), rel=0.01
    )
    expected_local = (360.0 / 1_000_000.0) * raw_local
    assert row["local_total"] == pytest.approx(expected_local, rel=0.01)
    assert row["cloud_total"] == pytest.approx(
        row["saved_total"] + row["local_total"],
        rel=0.01,  # type: ignore[operator]
    )
    spend = _float(_state(hass, entry, "token_spend_total"))
    assert savings.attributes["local_total"] == pytest.approx(spend, abs=0.0001)
    assert savings.attributes["cloud_total"] == pytest.approx(
        savings.attributes["local_total"] + _float(savings), abs=0.0002
    )


async def test_t41_display_name_attrs_prefer_litellm(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    engine_model = "DeepSeek-V4.1-Flash-1214-DERISKED"
    public_name = "deepseek-public-1214"
    aioclient_mock.get(
        PRICE_URL,
        json={
            "data": [
                {
                    "model_name": public_name,
                    "litellm_params": {
                        "api_base": f"http://{HOST}:6001/v1",
                        "model": "hosted_vllm/DeepSeek-V4.1-Flash-1214",
                    },
                    "model_info": {
                        "input_cost_per_token": 1e-6,
                        "output_cost_per_token": 2e-6,
                    },
                }
            ]
        },
    )
    first = vllm_record()
    first["models"] = [{"id": engine_model}]
    first["metrics"]["per_model"] = {
        engine_model: {
            "prompt": 1000.0,
            "completion": 400.0,
            "total": 1400.0,
            "cached": 0.0,
        }
    }
    holder: dict[str, Any] = {"payload": services_payload(first, litellm_record())}
    entry = await _setup(
        hass,
        aioclient_mock,
        holder,
        options={CONF_LITELLM_ADMIN_KEY: ADMIN_KEY, CONF_FX_RATE: 1.0},
    )
    services = get_runtime_data(entry).services
    assert services is not None
    await _feed(hass, entry)
    await services.async_refresh()
    await hass.async_block_till_done()

    second = vllm_record(1150.0, 470.0)
    second["models"] = [{"id": engine_model}]
    second["metrics"]["per_model"] = {
        engine_model: {
            "prompt": 1150.0,
            "completion": 470.0,
            "total": 1620.0,
            "cached": 0.0,
        }
    }
    holder["payload"] = services_payload(second, litellm_record())
    await _feed(hass, entry)
    await services.async_refresh()
    await hass.async_block_till_done()

    tps = _state(hass, entry, "llm_vllm_6001_tokens_per_second")
    assert tps is not None
    assert tps.attributes["models"][engine_model]["display_name"] == public_name

    cloud = _state(hass, entry, "token_cost_cloud")
    assert cloud is not None
    cloud_row = cloud.attributes["per_model"]["DeepSeek-V4.1-Flash-1214"]
    assert cloud_row["display_name"] == public_name

    savings = _state(hass, entry, "token_savings_total")
    assert savings is not None
    savings_row = savings.attributes["per_model"][engine_model]
    assert savings_row["display_name"] == public_name


async def test_t41_display_name_attrs_fallback_cleanup(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    engine_model = "DeepSeek-V4.1-Flash-1214-ABLITERATED"
    first = vllm_record()
    first["models"] = [{"id": engine_model}]
    first["metrics"]["per_model"] = {
        engine_model: {
            "prompt": 1000.0,
            "completion": 400.0,
            "total": 1400.0,
            "cached": 0.0,
        }
    }
    holder: dict[str, Any] = {"payload": services_payload(first)}
    entry = await _setup(hass, aioclient_mock, holder)
    services = get_runtime_data(entry).services
    assert services is not None
    await _feed(hass, entry)
    await services.async_refresh()
    await hass.async_block_till_done()

    second = vllm_record(1150.0, 470.0)
    second["models"] = [{"id": engine_model}]
    second["metrics"]["per_model"] = {
        engine_model: {
            "prompt": 1150.0,
            "completion": 470.0,
            "total": 1620.0,
            "cached": 0.0,
        }
    }
    holder["payload"] = services_payload(second)
    await _feed(hass, entry)
    await services.async_refresh()
    await hass.async_block_till_done()

    display = "DeepSeek-V4.1-Flash-1214"
    tps = _state(hass, entry, "llm_vllm_6001_tokens_per_second")
    assert tps is not None
    assert tps.attributes["models"][engine_model]["display_name"] == display
    savings = _state(hass, entry, "token_savings_total")
    assert savings is not None
    assert savings.attributes["per_model"][engine_model]["display_name"] == display


async def test_cache_rates_absent_attrs_carry_input_fallback(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """A deployment declaring no cache rates still surfaces the effective
    prices the blend used — both cache-read and cache-creation fall back to
    the per-new-input-token price (1.0 USD/1M here)."""
    aioclient_mock.get(PRICE_URL, json=model_info_payload(f"http://{HOST}:6001/v1"))
    holder: dict[str, Any] = {"payload": services_payload(vllm_record())}
    entry = await _setup(
        hass,
        aioclient_mock,
        holder,
        options={CONF_LITELLM_ADMIN_KEY: ADMIN_KEY, CONF_FX_RATE: 1.0},
    )
    await _two_ticks(hass, entry, holder)
    holder["payload"] = services_payload(
        vllm_record(1150.0, 470.0, cached=800.0), litellm_record()
    )
    await _feed(hass, entry)
    services = get_runtime_data(entry).services
    assert services is not None
    await services.async_refresh()
    await hass.async_block_till_done()

    state = _state(hass, entry, "llm_vllm_6001_tokens_per_second")
    assert state is not None and state.state != "unknown"
    row = state.attributes["models"][MODEL]
    assert row["cloud_cache_usd_per_mtok"] == pytest.approx(1.0)
    assert row["cloud_cache_creation_usd_per_mtok"] == pytest.approx(1.0)
    # Split: new 350 @1.0, cached 800 @1.0 (input fallback), 470 @2.0.
    blend = (350.0 * 1.0 + 800.0 * 1.0 + 470.0 * 2.0) / 1620.0
    assert row["usd_per_mtok"] == pytest.approx(blend, rel=0.01)

    cloud = _state(hass, entry, "token_cost_cloud")
    assert cloud is not None
    cloud_row = cloud.attributes["per_model"][MODEL]
    assert cloud_row["cloud_cache_usd_per_mtok"] == pytest.approx(1.0)
    assert cloud_row["cloud_cache_creation_usd_per_mtok"] == pytest.approx(1.0)


async def test_cache_rates_explicit_zero_attrs_and_blend(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Explicit 0.0 cache rates stay 0: attrs carry 0.0 (not the input
    fallback) and the blend accounts completion only."""
    aioclient_mock.get(
        PRICE_URL,
        json=model_info_payload(
            f"http://{HOST}:6001/v1", cache_read=0.0, cache_creation=0.0
        ),
    )
    holder: dict[str, Any] = {"payload": services_payload(vllm_record())}
    entry = await _setup(
        hass,
        aioclient_mock,
        holder,
        options={CONF_LITELLM_ADMIN_KEY: ADMIN_KEY, CONF_FX_RATE: 1.0},
    )
    await _two_ticks(hass, entry, holder)
    holder["payload"] = services_payload(
        vllm_record(1150.0, 470.0, cached=800.0), litellm_record()
    )
    await _feed(hass, entry)
    services = get_runtime_data(entry).services
    assert services is not None
    await services.async_refresh()
    await hass.async_block_till_done()

    state = _state(hass, entry, "llm_vllm_6001_tokens_per_second")
    assert state is not None and state.state != "unknown"
    row = state.attributes["models"][MODEL]
    assert row["cloud_cache_usd_per_mtok"] == 0.0
    assert row["cloud_cache_creation_usd_per_mtok"] == 0.0
    # Split: new 350 @0.0, cached 800 @0.0, completion 470 @2.0.
    blend = (350.0 * 0.0 + 800.0 * 0.0 + 470.0 * 2.0) / 1620.0
    assert row["usd_per_mtok"] == pytest.approx(blend, rel=0.01)

    cloud = _state(hass, entry, "token_cost_cloud")
    assert cloud is not None
    cloud_row = cloud.attributes["per_model"][MODEL]
    assert cloud_row["cloud_cache_usd_per_mtok"] == 0.0
    assert cloud_row["cloud_cache_creation_usd_per_mtok"] == 0.0
    assert cloud_row["usd_per_mtok"] == pytest.approx(blend, rel=0.01)


# ----------------------------------------------------- naming sweep -----


async def test_round12b_rename_matrix(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """The renamed cost entity: unique_id/entity_id suffix
    ``token_cost_local``, friendly name "token cost local"; the old suffix
    never comes back."""
    holder: dict[str, Any] = {"payload": services_payload()}
    entry = await _setup(hass, aioclient_mock, holder)
    registry = _registry_entries(hass, entry)
    reg = registry[f"{DEVICE_ID}-token_cost_local"]
    assert reg.entity_id is not None
    assert reg.entity_id.endswith("token_cost_local")
    assert f"{DEVICE_ID}-token_cost_owned" not in registry
    state = _state(hass, entry, "token_cost_local")
    assert state is not None
    assert state.attributes["friendly_name"].endswith("token cost local")


def test_round12b_owned_sweep_purges_legacy_only(hass: HomeAssistant) -> None:
    """The one-time sweep removes the legacy ``token_cost_owned`` rows for
    numeric, garbage AND absent states alike — and NEVER touches the
    accumulator entities (their suffixes/restore keys are unchanged, so
    savings/spend continuity is structural, not carried)."""
    from custom_components.jolt.sensor import _purge_owned_rename

    entry = MockConfigEntry(domain=DOMAIN, data=dict(ENTRY_DATA), unique_id=DEVICE_ID)
    entry.add_to_hass(hass)
    registry = er.async_get(hass)

    def _make(tag: str) -> er.RegistryEntry:
        return registry.async_get_or_create(
            "sensor",
            DOMAIN,
            f"{tag}-token_cost_owned",
            config_entry=entry,
            suggested_object_id=f"token_cost_owned_{tag}",
        )

    numeric = _make("a")
    garbage = _make("b")
    absent = _make("c")
    savings = registry.async_get_or_create(
        "sensor",
        DOMAIN,
        f"{DEVICE_ID}-token_savings_total",
        config_entry=entry,
        suggested_object_id="token_savings_total",
    )
    spend = registry.async_get_or_create(
        "sensor",
        DOMAIN,
        f"{DEVICE_ID}-token_spend_total",
        config_entry=entry,
        suggested_object_id="token_spend_total",
    )
    assert savings.entity_id is not None and spend.entity_id is not None
    # A numeric legacy rate + accumulated totals: the sweep must leave the
    # accumulators (and their states) untouched.
    assert numeric.entity_id is not None
    hass.states.async_set(numeric.entity_id, "3.14")
    hass.states.async_set(garbage.entity_id, "not-a-number")
    hass.states.async_set(savings.entity_id, "12.5")
    hass.states.async_set(spend.entity_id, "7.25")

    _purge_owned_rename(hass, registry, entry.entry_id)

    for legacy in (numeric, garbage, absent):
        assert registry.async_get_entity_id("sensor", DOMAIN, legacy.unique_id) is None
    assert registry.async_get_entity_id("sensor", DOMAIN, savings.unique_id) is not None
    assert registry.async_get_entity_id("sensor", DOMAIN, spend.unique_id) is not None
    assert hass.states.get(savings.entity_id).state == "12.5"
    assert hass.states.get(spend.entity_id).state == "7.25"


async def test_round12b_restore_keys_untouched(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """The rename leaves the accumulator restore path intact: the previous
    run's savings/spend states still rehydrate the engine (nothing was
    silently zeroed)."""
    from custom_components.jolt import _restore_economics

    holder: dict[str, Any] = {"payload": services_payload()}
    entry = await _setup(hass, aioclient_mock, holder)
    registry = _registry_entries(hass, entry)
    restore = async_get_restore_state(hass)
    restore_states = restore.last_states_by_entity_registry_id
    for suffix in ("token_savings_total", "token_spend_total"):
        reg = registry[f"{DEVICE_ID}-{suffix}"]
        assert reg.entity_id is not None
        assert reg.id is not None
        assert not reg.entity_id.endswith("token_cost_owned")
        restore_states[reg.id] = StoredState(
            State(reg.entity_id, "9.5"), None, dt_util.utcnow(), reg.id
        )
    economics = TokenEconomics()
    await _restore_economics(hass, entry, economics)
    economics.configure(
        price_per_kwh=1.0, price_source="static", cost_tracking=True, currency="USD"
    )
    assert economics.savings_total == pytest.approx(9.5)
    assert economics.spend_total == pytest.approx(9.5)


async def test_t03_transient_pricing_failure_keeps_last_known_prices(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    calls = {"n": 0}

    async def _price(method: str, url: Any, data: Any) -> AiohttpClientMockResponse:
        calls["n"] += 1
        if calls["n"] == 1:
            return AiohttpClientMockResponse(
                method=method,
                url=url,
                status=200,
                json=model_info_payload(f"http://{HOST}:6001/v1"),
            )
        return AiohttpClientMockResponse(method=method, url=url, status=503, json={})

    aioclient_mock.get(PRICE_URL, side_effect=_price)
    holder: dict[str, Any] = {"payload": services_payload(vllm_record())}
    entry = await _setup(
        hass,
        aioclient_mock,
        holder,
        options={CONF_LITELLM_ADMIN_KEY: ADMIN_KEY, CONF_FX_RATE: 1.0},
    )
    services = get_runtime_data(entry).services
    assert services is not None
    await _two_ticks(hass, entry, holder)
    await hass.async_block_till_done()

    cloud_before = _state(hass, entry, "token_cost_cloud")
    assert cloud_before is not None and cloud_before.state != "unknown"
    rows_before = dict(cloud_before.attributes["per_model"])
    assert MODEL in rows_before

    # The next refresh's model-info call fails (503): last-known prices stay.
    holder["payload"] = services_payload(vllm_record(1150.0, 470.0), litellm_record())
    await services.async_refresh()
    await hass.async_block_till_done()

    cloud_after = _state(hass, entry, "token_cost_cloud")
    assert cloud_after is not None and cloud_after.state != "unknown"
    assert dict(cloud_after.attributes["per_model"]) == rows_before


async def test_availability_flip_has_no_phantom_energy_or_spend(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Driving the telemetry listener across an availability flip adds nothing."""
    clock = {"t": 1000.0}
    monkeypatch.setattr(
        "custom_components.jolt.coordinator.monotonic", lambda: clock["t"]
    )
    holder: dict[str, Any] = {"payload": services_payload()}
    entry = await _setup(
        hass,
        aioclient_mock,
        holder,
        options={"interval": 2, CONF_SERVICES_SCAN_ENABLED: False},
    )
    runtime = get_runtime_data(entry)
    economics = runtime.economics
    coordinator = runtime.coordinator
    assert isinstance(economics, TokenEconomics)
    await _panel_price(hass, entry, number=3.6)

    # Establish a serving window (flow flag true) before the outage.
    economics.note_services(
        [(("vllm", 6001), {"prompt_tokens": 0.0, "completion_tokens": 0.0})], 1000.0
    )
    economics.note_services(
        [(("vllm", 6001), {"prompt_tokens": 100.0, "completion_tokens": 100.0})],
        1001.0,
    )

    clock["t"] = 1010.0
    freezer.tick(10)
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    before_energy = economics.energy_kwh
    before_spend = economics.spend_total
    assert before_energy > 0.0
    assert before_spend is not None and before_spend > 0.0

    # Close the flow window (authoritative fresh idle) and integrate pending
    # pre-token energy: it must survive the outage flip and flush later.
    economics.note_services(
        [(("vllm", 6001), {"prompt_tokens": 100.0, "completion_tokens": 100.0})],
        1011.0,
    )
    economics.note_services(
        [(("vllm", 6001), {"prompt_tokens": 100.0, "completion_tokens": 100.0})],
        1012.0,
    )
    clock["t"] = 1020.0
    freezer.tick(10)
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    before_outage_energy = economics.energy_kwh
    assert before_outage_energy > before_energy
    assert economics.spend_total == pytest.approx(before_spend)  # pending, not spend

    # Outage: past 3×interval, the failure flip notifies the telemetry tick.
    clock["t"] = 1100.0
    freezer.tick(80)
    aioclient_mock.clear_requests()
    aioclient_mock.get(STATUS_URL, status=503)
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert not coordinator.available
    assert economics.energy_kwh == pytest.approx(before_outage_energy)
    assert economics.spend_total == pytest.approx(before_spend)

    # Recovery: the first fresh snapshot re-seeds the baseline (no gap charge)
    # while the pending pre-outage energy stays conserved.
    clock["t"] = 1101.0
    freezer.tick(1)
    aioclient_mock.clear_requests()
    aioclient_mock.get(STATUS_URL, json=status_with_power(90.0))
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert coordinator.available
    assert economics.energy_kwh == pytest.approx(before_outage_energy)
    assert economics.spend_total == pytest.approx(before_spend)

    # A post-recovery interval accrues pending energy too, then a measured
    # token delta flushes ALL pending energy (pre-outage included) to spend
    # and reopens the flow flag; the next interval is attributed directly.
    clock["t"] = 1111.0
    freezer.tick(10)
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    economics.note_services(
        [(("vllm", 6001), {"prompt_tokens": 200.0, "completion_tokens": 200.0})],
        1112.0,
    )
    clock["t"] = 1121.0
    freezer.tick(10)
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert economics.spend_total == pytest.approx(economics.energy_kwh * 3.6)


# ------------------------------------------------- T34 live entity feed --


async def test_entity_live_payload_populates_tps_and_local_window(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Entity-level live feed: first-sample live tps + real-time local window."""
    aioclient_mock.get(PRICE_URL, json=model_info_payload(f"http://{HOST}:8888/v1"))
    stamp1 = _fresh_stamp()
    live1 = {
        "decode_tps": 40.0,
        "prefill_tps": 10.0,
        "requests_running": 1.0,
        "requests_waiting": 0.0,
        "generation_tokens_running": 12.0,
        "sampled_at": stamp1,
        "source": "health",
    }
    holder: dict[str, Any] = {
        "payload": services_payload(
            tensorfold_record(sampled_at=stamp1, live=live1), litellm_record()
        )
    }
    entry = await _setup(
        hass,
        aioclient_mock,
        holder,
        options={CONF_LITELLM_ADMIN_KEY: ADMIN_KEY, CONF_FX_RATE: 1.0},
    )
    services = get_runtime_data(entry).services
    assert services is not None
    await services.async_refresh()
    await hass.async_block_till_done()  # pricing + FX bind
    await _panel_price(hass, entry, number=3.6)

    tps_suffix = "llm_tensorfold_8888_tokens_per_second"
    await _feed(hass, entry)
    tps = _state(hass, entry, tps_suffix)
    assert tps is not None and _float(tps) == pytest.approx(50.0)
    assert tps.attributes["models"][MODEL]["tok_s"] == pytest.approx(50.0)

    await _charge(hass, entry)
    stamp2 = _fresh_stamp()
    live2 = {
        "decode_tps": 60.0,
        "prefill_tps": 20.0,
        "requests_running": 1.0,
        "requests_waiting": 0.0,
        "generation_tokens_running": 30.0,
        "sampled_at": stamp2,
        "source": "health",
    }
    holder["payload"] = services_payload(
        tensorfold_record(sampled_at=stamp2, live=live2), litellm_record()
    )
    await _feed(hass, entry)
    tps2 = _state(hass, entry, tps_suffix)
    assert tps2 is not None and _float(tps2) == pytest.approx(80.0)
    economics = get_runtime_data(entry).economics
    assert isinstance(economics, TokenEconomics)
    assert economics.local_window is not None
    local = _state(hass, entry, "token_cost_local")
    assert local is not None and local.state != "unknown"
    assert _float(local) == pytest.approx(economics.local_window, rel=0.05)

    # Duplicate live/metrics stamp during active generation: deterministic
    # entity state, not unknown and not wiped to None.
    await _feed(hass, entry)
    duplicate = _state(hass, entry, "token_cost_local")
    assert duplicate is not None and duplicate.state != "unknown"
    assert _float(duplicate) == pytest.approx(_float(local))


async def test_duplicate_stamp_feed_notifies_when_window_pairs(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """A duplicate-stamp tick that closes a pending live window must notify.

    The tick consumes no new scrape, but the spend landed by telemetry pairs
    the pending live tokens into ``local_window``; the entity gate must not
    suppress that state change.
    """
    aioclient_mock.get(PRICE_URL, json=model_info_payload(f"http://{HOST}:8888/v1"))
    stamp1 = _stamp_at(1000)
    stamp2 = _stamp_at(1002)
    live1 = {
        "decode_tps": 50.0,
        "prefill_tps": 0.0,
        "requests_running": 1.0,
        "requests_waiting": 0.0,
        "generation_tokens_running": 10.0,
        "sampled_at": stamp1,
        "source": "health",
    }
    live2 = {**live1, "sampled_at": stamp2}
    holder: dict[str, Any] = {
        "payload": services_payload(
            tensorfold_record(1000.0, 200.0, sampled_at=stamp1, live=live1),
            litellm_record(),
        )
    }
    entry = await _setup(
        hass,
        aioclient_mock,
        holder,
        options={CONF_LITELLM_ADMIN_KEY: ADMIN_KEY, CONF_FX_RATE: 1.0},
    )
    runtime = get_runtime_data(entry)
    services = runtime.services
    assert services is not None
    await services.async_refresh()
    await hass.async_block_till_done()  # pricing + FX bind
    await _panel_price(hass, entry, number=3.6)

    await _feed(hass, entry)  # baseline live sample, no token delta
    holder["payload"] = services_payload(
        tensorfold_record(1000.0, 200.0, sampled_at=stamp2, live=live2),
        litellm_record(),
    )
    await _feed(hass, entry)  # +100 live tokens pending, no spend delta yet
    economics = runtime.economics
    assert isinstance(economics, TokenEconomics)
    assert economics.local_window is None

    await _charge(hass, entry)  # telemetry lands spend (no services tick)
    assert economics.spend_total > 0.0

    # Duplicate stamp: no new scrape, but pending tokens pair with spend.
    await _feed(hass, entry)
    assert economics.local_window is not None
    local = _state(hass, entry, "token_cost_local")
    assert local is not None and local.state != "unknown"
    assert _float(local) == pytest.approx(economics.local_window, rel=0.05)


async def test_equal_snapshot_refresh_notifies_economics_sensors(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Timer refresh serving an equal snapshot still updates economics states.

    ``always_update=False`` suppresses the framework entity fan-out, but each
    accepted refresh integrates new energy/spend; the sample observer must
    nudge listeners so the energy/spend entities reflect it.
    """
    holder: dict[str, Any] = {"payload": services_payload(vllm_record())}
    entry = await _setup(
        hass, aioclient_mock, holder, status=status_with_power(total_w=10000.0)
    )
    runtime = get_runtime_data(entry)
    economics = runtime.economics
    assert isinstance(economics, TokenEconomics)
    before = _float(_state(hass, entry, "energy")) or 0.0
    await asyncio.sleep(0.05)
    await runtime.coordinator.async_refresh()
    await hass.async_block_till_done()
    assert economics.energy_kwh > before
    after = _float(_state(hass, entry, "energy"))
    assert after is not None
    assert after == pytest.approx(round(economics.energy_kwh, 4), abs=0.0001)
    assert after > before


async def test_entity_live_payload_malformed_scalars_do_not_raise(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Malformed live scalars (huge int/nested/bool) never break the feed."""
    aioclient_mock.get(PRICE_URL, json=model_info_payload(f"http://{HOST}:8888/v1"))
    huge = 10**400
    tps_suffix = "llm_tensorfold_8888_tokens_per_second"
    holder: dict[str, Any] = {
        "payload": services_payload(
            tensorfold_record(
                live={
                    "decode_tps": True,
                    "prefill_tps": {"nested": 1},
                    "sampled_at": _fresh_stamp(),
                    "source": "health",
                }
            ),
            litellm_record(),
        )
    }
    entry = await _setup(
        hass,
        aioclient_mock,
        holder,
        options={CONF_LITELLM_ADMIN_KEY: ADMIN_KEY, CONF_FX_RATE: 1.0},
    )
    await _feed(hass, entry)  # must not raise
    assert _state(hass, entry, tps_suffix) is not None
    holder["payload"] = services_payload(
        tensorfold_record(
            live={
                "decode_tps": [2.0],
                "prefill_tps": "1",
                "sampled_at": _fresh_stamp(),
                "source": "health",
            }
        ),
        litellm_record(),
    )
    await _feed(hass, entry)  # must not raise
    assert _state(hass, entry, tps_suffix) is not None

    # Huge JSON ints exceed HA's orjson mock serializer; feed the parsed
    # payload directly to the entity feed path (the same note_services call).
    runtime = get_runtime_data(entry)
    services = runtime.services
    assert services is not None

    def _notify() -> None:
        runtime.coordinator.async_update_listeners()
        services.async_update_listeners()

    huge_payload = services_payload(
        tensorfold_record(
            live={
                "decode_tps": huge,
                "prefill_tps": 1.0,
                "sampled_at": _fresh_stamp(),
                "source": "health",
            }
        ),
        litellm_record(),
    )
    _feed_snapshot(huge_payload, runtime.economics, _notify)
    await hass.async_block_till_done()
    assert _state(hass, entry, tps_suffix) is not None

    stamp = _fresh_stamp()
    holder["payload"] = services_payload(
        tensorfold_record(
            sampled_at=stamp,
            live={
                "decode_tps": 40.0,
                "prefill_tps": 10.0,
                "sampled_at": stamp,
                "source": "health",
            },
        ),
        litellm_record(),
    )
    await _feed(hass, entry)
    recovered = _state(hass, entry, tps_suffix)
    assert recovered is not None and _float(recovered) == pytest.approx(50.0)


def test_feed_snapshot_skips_notify_on_duplicate_stamp() -> None:
    """A duplicate-stamp feed tick changed no engine state: the BOTH-
    coordinator nudge must not fire (the old unconditional notify caused a
    full entity fan-out every metrics-feed interval even with no new scrape)."""
    economics = TokenEconomics()
    stamp = _stamp_at(1000)
    payload = services_payload(
        vllm_record(1000.0, 400.0, sampled_at=stamp), litellm_record()
    )
    notifies: list[bool] = []

    _feed_snapshot(payload, economics, lambda: notifies.append(True))
    assert notifies == [True]
    _feed_snapshot(payload, economics, lambda: notifies.append(True))
    assert notifies == [True]  # duplicate stamp: nothing consumed, no nudge


async def test_setup_with_corrupted_huge_int_options_does_not_crash(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Huge-int stored options degrade to defaults instead of raising."""
    huge = 10**400
    holder: dict[str, Any] = {"payload": services_payload()}
    entry = await _setup(
        hass,
        aioclient_mock,
        holder,
        options={
            CONF_FX_RATE: huge,
            CONF_LITELLM_PORT: huge,
            CONF_METRICS_INTERVAL: huge,
            CONF_SERVICES_SCAN_INTERVAL: huge,
            CONF_UPDATE_CHECK_INTERVAL: huge,
            CONF_INTERVAL: huge,
            CONF_STREAM_INTERVAL: huge,
        },
    )
    runtime = get_runtime_data(entry)
    assert isinstance(runtime.economics, TokenEconomics)
    # Resolved intervals fall back to their documented defaults.
    from custom_components.jolt.coordinator import resolve_interval
    from custom_components.jolt.services_coordinator import (
        resolve_metrics_interval,
        resolve_services_interval,
    )
    from custom_components.jolt.update import resolve_check_interval

    assert resolve_interval(entry.options) == pytest.approx(5.0)
    assert resolve_services_interval(entry.options) == pytest.approx(60.0)
    assert resolve_metrics_interval(entry.options) == pytest.approx(5.0)
    assert resolve_check_interval(entry.options) == pytest.approx(21600.0)


# ------------------------------------------ raw energy split + external meter --


async def test_energy_sensor_exposes_raw_energy_split(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """``energy`` carries the raw inference/idle split independent of cost tracking."""
    holder: dict[str, Any] = {"payload": services_payload(vllm_record())}
    entry = await _setup(hass, aioclient_mock, holder)
    economics = get_runtime_data(entry).economics
    assert isinstance(economics, TokenEconomics)
    economics.restore(
        energy_kwh=5.0,
        inference_kwh=3.25,
        idle_kwh=1.75,
        spend_total=0.0,
        savings_total=0.0,
    )
    get_runtime_data(entry).coordinator.async_update_listeners()
    await hass.async_block_till_done()

    energy = _state(hass, entry, "energy")
    assert energy is not None
    assert energy.attributes["inference_kwh"] == pytest.approx(3.25)
    assert energy.attributes["idle_kwh"] == pytest.approx(1.75)
    assert energy.attributes["inference_kwh"] + energy.attributes["idle_kwh"] == (
        pytest.approx(5.0)
    )

    # Cost tracking off still exposes the raw kWh split.
    hass.config_entries.async_update_entry(
        entry,
        options={**entry.options, CONF_COST_TRACKING_ENABLED: False},
    )
    await hass.async_block_till_done()
    get_runtime_data(entry).coordinator.async_update_listeners()
    await hass.async_block_till_done()
    energy_off = _state(hass, entry, "energy")
    assert energy_off is not None
    assert energy_off.attributes["inference_kwh"] == pytest.approx(3.25)
    assert energy_off.attributes["idle_kwh"] == pytest.approx(1.75)


async def test_restore_energy_split_from_extra_data(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Setup-time restore rehydrates the split keys; old blobs stay compatible."""
    holder: dict[str, Any] = {"payload": services_payload()}
    entry = await _setup(hass, aioclient_mock, holder)
    registry = _registry_entries(hass, entry)
    reg = registry[f"{DEVICE_ID}-energy"]
    assert reg.entity_id is not None and reg.id is not None
    from custom_components.jolt import _restore_economics

    restore_states = async_get_restore_state(hass).last_states_by_entity_registry_id
    restore_states[reg.id] = StoredState(
        State(reg.entity_id, "5.0"),
        _EconomicsRestoreData(
            {
                "energy_kwh": 5.0,
                "inference_kwh": 3.25,
                "idle_kwh": 1.75,
            }
        ),
        dt_util.utcnow(),
        reg.id,
    )
    economics = TokenEconomics()
    await _restore_economics(hass, entry, economics)
    assert economics.energy_kwh == pytest.approx(5.0)
    assert economics.inference_kwh == pytest.approx(3.25)
    assert economics.idle_kwh == pytest.approx(1.75)

    # Legacy blob (no split keys): the total restores and the backlog is idle.
    restore_states[reg.id] = StoredState(
        State(reg.entity_id, "4.0"), None, dt_util.utcnow(), reg.id
    )
    legacy = TokenEconomics()
    await _restore_economics(hass, entry, legacy)
    assert legacy.energy_kwh == pytest.approx(4.0)
    assert legacy.inference_kwh == 0.0
    assert legacy.idle_kwh == pytest.approx(4.0)

    # State-attribute fallback (no extra data): the split attrs restore and
    # are normalized against the quantized state total.
    restore_states[reg.id] = StoredState(
        State(
            reg.entity_id,
            "5.0",
            {"inference_kwh": 3.25, "idle_kwh": 1.75},
        ),
        None,
        dt_util.utcnow(),
        reg.id,
    )
    from_attrs = TokenEconomics()
    await _restore_economics(hass, entry, from_attrs)
    assert from_attrs.energy_kwh == pytest.approx(5.0)
    assert from_attrs.inference_kwh == pytest.approx(3.25)
    assert from_attrs.idle_kwh == pytest.approx(1.75)

    # Attribute fallback with independently quantized values: sum mismatch
    # is normalized to conserve the energy total.
    restore_states[reg.id] = StoredState(
        State(
            reg.entity_id,
            "5.0",
            {"inference_kwh": 3.3, "idle_kwh": 1.8},
        ),
        None,
        dt_util.utcnow(),
        reg.id,
    )
    quantized = TokenEconomics()
    await _restore_economics(hass, entry, quantized)
    assert quantized.inference_kwh == pytest.approx(3.3)
    assert quantized.idle_kwh == pytest.approx(1.7)
    assert quantized.inference_kwh + quantized.idle_kwh == pytest.approx(
        quantized.energy_kwh
    )


async def test_total_energy_cost_view_and_missing_price(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """``total_energy_cost`` is unknown without a tariff, then prices all energy."""
    holder: dict[str, Any] = {"payload": services_payload(vllm_record())}
    entry = await _setup(hass, aioclient_mock, holder)
    cost = _state(hass, entry, "total_energy_cost")
    assert cost is not None and cost.state == "unknown"
    assert cost.attributes["cost_basis"] == "onboard_power"

    await _panel_price(hass, entry, number=3.6)
    economics = get_runtime_data(entry).economics
    assert isinstance(economics, TokenEconomics)
    expected = economics.energy_kwh * 3.6
    cost = _state(hass, entry, "total_energy_cost")
    assert cost is not None and _float(cost) == pytest.approx(
        round(expected, 4), abs=0.0001
    )
    assert cost.attributes["unit_of_measurement"] == economics.currency
    assert economics.energy_cost(economics.energy_kwh) == pytest.approx(expected)

    economics.restore(
        energy_kwh=5.0,
        inference_kwh=3.0,
        idle_kwh=2.0,
        spend_total=0.0,
        savings_total=0.0,
    )
    get_runtime_data(entry).coordinator.async_update_listeners()
    await hass.async_block_till_done()
    cost = _state(hass, entry, "total_energy_cost")
    assert cost is not None and _float(cost) == pytest.approx(5.0 * 3.6)


async def test_external_energy_meter_exposes_total_usage(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """A configured external meter feeds ``external_energy`` + ``total_energy_cost``."""
    hass.states.async_set(
        "sensor.wall_meter",
        "12.5",
        {"device_class": "energy", "unit_of_measurement": "kWh"},
    )
    holder: dict[str, Any] = {"payload": services_payload(vllm_record())}
    entry = await _setup(
        hass,
        aioclient_mock,
        holder,
        options={CONF_EXTERNAL_ENERGY_ENTITY: "sensor.wall_meter"},
    )
    await _panel_price(hass, entry, number=3.6)

    external = _state(hass, entry, "external_energy")
    assert external is not None
    assert _float(external) == pytest.approx(12.5)
    assert external.attributes["unit_of_measurement"] == "kWh"
    assert external.attributes["source_entity"] == "sensor.wall_meter"
    cost = _state(hass, entry, "total_energy_cost")
    assert cost is not None
    assert _float(cost) == pytest.approx(12.5 * 3.6)
    assert cost.attributes["cost_basis"] == "external_meter"
    assert cost.attributes["source_entity"] == "sensor.wall_meter"

    # Meter updates propagate and non-kWh units normalize to kWh.
    hass.states.async_set(
        "sensor.wall_meter",
        "13000",
        {"device_class": "energy", "unit_of_measurement": "Wh"},
    )
    await hass.async_block_till_done()
    external = _state(hass, entry, "external_energy")
    assert external is not None and _float(external) == pytest.approx(13.0)
    assert external.attributes["source_unit"] == "Wh"
    cost = _state(hass, entry, "total_energy_cost")
    assert cost is not None and _float(cost) == pytest.approx(13.0 * 3.6)

    # No fallback to onboard power while a configured meter is unreadable.
    hass.states.async_remove("sensor.wall_meter")
    await hass.async_block_till_done()
    assert _state(hass, entry, "external_energy").state == "unknown"
    assert _state(hass, entry, "total_energy_cost").state == "unknown"

    # Non-energy / missing units degrade to unknown instead of raising.
    hass.states.async_set(
        "sensor.wall_meter", "42", {"device_class": "power", "unit_of_measurement": "W"}
    )
    await hass.async_block_till_done()
    assert _state(hass, entry, "external_energy").state == "unknown"
    assert _state(hass, entry, "total_energy_cost").state == "unknown"
    hass.states.async_set("sensor.wall_meter", "42", {})
    await hass.async_block_till_done()
    assert _state(hass, entry, "external_energy").state == "unknown"


async def test_external_meter_option_rebind_and_clear_lifecycle(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Changing/clearing the meter rebinds or removes the row and basis."""
    hass.states.async_set(
        "sensor.meter_a",
        "12.5",
        {"device_class": "energy", "unit_of_measurement": "kWh"},
    )
    hass.states.async_set(
        "sensor.meter_b",
        "20",
        {"device_class": "energy", "unit_of_measurement": "kWh"},
    )
    holder: dict[str, Any] = {"payload": services_payload(vllm_record())}
    entry = await _setup(
        hass,
        aioclient_mock,
        holder,
        options={CONF_EXTERNAL_ENERGY_ENTITY: "sensor.meter_a"},
    )
    await _panel_price(hass, entry, number=3.6)
    assert _float(_state(hass, entry, "external_energy")) == pytest.approx(12.5)

    # Rebind to meter B: the listener follows B, not A.
    hass.config_entries.async_update_entry(
        entry,
        options={**entry.options, CONF_EXTERNAL_ENERGY_ENTITY: "sensor.meter_b"},
    )
    await hass.async_block_till_done()
    external = _state(hass, entry, "external_energy")
    assert external is not None and _float(external) == pytest.approx(20.0)
    assert external.attributes["source_entity"] == "sensor.meter_b"
    hass.states.async_set(
        "sensor.meter_a",
        "99",
        {"device_class": "energy", "unit_of_measurement": "kWh"},
    )
    await hass.async_block_till_done()
    assert _float(_state(hass, entry, "external_energy")) == pytest.approx(20.0)
    hass.states.async_set(
        "sensor.meter_b",
        "21",
        {"device_class": "energy", "unit_of_measurement": "kWh"},
    )
    await hass.async_block_till_done()
    assert _float(_state(hass, entry, "external_energy")) == pytest.approx(21.0)

    # Clear the option: the external row is removed (no ghost) and the cost
    # basis reverts to the onboard integral.
    hass.config_entries.async_update_entry(
        entry,
        options={**entry.options, CONF_EXTERNAL_ENERGY_ENTITY: ""},
    )
    await hass.async_block_till_done()
    registry = _registry_entries(hass, entry)
    assert f"{DEVICE_ID}-external_energy" not in registry
    assert _state(hass, entry, "external_energy") is None
    economics = get_runtime_data(entry).economics
    assert isinstance(economics, TokenEconomics)
    economics.restore(
        energy_kwh=5.0,
        inference_kwh=3.0,
        idle_kwh=2.0,
        spend_total=0.0,
        savings_total=0.0,
    )
    get_runtime_data(entry).coordinator.async_update_listeners()
    await hass.async_block_till_done()
    cost = _state(hass, entry, "total_energy_cost")
    assert cost is not None
    assert cost.attributes["cost_basis"] == "onboard_power"
    assert "source_entity" not in cost.attributes
    assert _float(cost) == pytest.approx(5.0 * 3.6)
