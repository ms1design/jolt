"""Sensor platform for the Jetson integration.

One entity per row of the contract table, values read from the typed
``AgentSnapshot``: ``None`` renders unavailable (never a frozen zero), and
stale labelled series (offline cores/rails/zones) disappear with the served
section keys instead of freezing.

The platform follows the coordinator: fixed scalar entities are gated on
their source section being present, dict-keyed entities (cores, zones, rails,
engines, fans, disk devices, board diagnostics) are added/removed on every
update, so the entity set always mirrors what the agent serves right now —
no reload required.

This module is the HA platform entry plus the historical import surface;
the implementation lives in the ``sensor_*`` sibling modules.
"""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.entity_registry import async_get as async_get_entity_registry

from . import _option_str, get_runtime_data
from .cluster import ClusterEntitySync, ClusterHub
from .const import CONF_EXTERNAL_ENERGY_ENTITY
from .entity import host_prefixed_add
from .sensor_base import JetsonSensor
from .sensor_sync import _desired_sensors, _scaling_served, _SensorSync
from .sensors_core import (
    CpuCoreUtilizationSensor,
    CpuFrequencySensor,
    CpuGovernorSensor,
    CpuUtilizationSensor,
    EmcUtilizationSensor,
    EngineLoadSensor,
    GpuFrequencySensor,
    GpuUtilizationSensor,
    MemoryUsedSensor,
    SwapUsedSensor,
    UptimeSensor,
)
from .sensors_economy import (
    EnergySensor,
    ExternalEnergySensor,
    TokenCostCloudSensor,
    TokenCostLocalSensor,
    TokenSavingsRateSensor,
    TokenSavingsTotalSensor,
    TokenSpendTotalSensor,
    TotalEnergyCostSensor,
    _EconomicsSensor,
    _MoneySensor,
)
from .sensors_extract import FanRecord
from .sensors_health import (
    CodecUtilizationSensor,
    FanSpeedSensor,
    OcEventCounterSensor,
    TemperatureZoneSensor,
)
from .sensors_power import PowerRailSensor, PowerTotalSensor
from .sensors_services import (
    LLMServerLoadedModelSensor,
    LLMServerModelsSensor,
    LLMServerTokensPerSecondSensor,
    _purge_litellm_tps,
    _purge_owned_rename,
    _purge_retired_loaded_models,
    _setup_llm_services,
)
from .sensors_system import BoardDiagnosticSensor, BoardField, DiskUsageSensor

# Entity updates read the entry coordinator's cache — no per-entity I/O,
# so the platform never throttles (Silver parallel-updates).
PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Jetson sensors from a config entry."""
    runtime = get_runtime_data(entry)
    async_add_entities = host_prefixed_add("sensor", runtime, async_add_entities)
    external_entity = _option_str(entry.options.get(CONF_EXTERNAL_ENERGY_ENTITY))
    sync = _SensorSync(
        hass,
        runtime.coordinator,
        runtime.device_id,
        runtime.identity,
        entry.entry_id,
        async_add_entities,
        economics=runtime.economics,
        external_energy_entity=external_entity,
    )
    sync.subscribe()
    entry.async_on_unload(sync.disable)
    sync.sync()
    # The renamed cost entity exists from this cycle — retire
    # the legacy ``token_cost_owned`` registry row (one-time sweep).
    _purge_owned_rename(hass, async_get_entity_registry(hass), entry.entry_id)
    # The confirmed cluster's aggregates live on the
    # owner platform of the group — the sync adds/removes them from the
    # cluster device as members come and go (registry pattern).
    cluster_sync = ClusterEntitySync(
        hass,
        ClusterHub.get(hass),
        entry,
        kind="sensor",
        add_entities=async_add_entities,
    )
    cluster_sync.subscribe()
    entry.async_on_unload(cluster_sync.disable)
    # The inference-service sensors ride the SECOND, slow services
    # coordinator — model counts + loaded models per server.
    _setup_llm_services(hass, entry, async_add_entities)


# The pre-split import surface (``from .sensor import X``) — kept stable for
# external/test importers; the definitions live in the modules above.

__all__ = [
    "PARALLEL_UPDATES",
    "BoardDiagnosticSensor",
    "BoardField",
    "CpuCoreUtilizationSensor",
    "CpuFrequencySensor",
    "CpuGovernorSensor",
    "CpuUtilizationSensor",
    "CodecUtilizationSensor",
    "DiskUsageSensor",
    "EmcUtilizationSensor",
    "EnergySensor",
    "EngineLoadSensor",
    "ExternalEnergySensor",
    "FanRecord",
    "FanSpeedSensor",
    "GpuFrequencySensor",
    "GpuUtilizationSensor",
    "JetsonSensor",
    "LLMServerLoadedModelSensor",
    "LLMServerModelsSensor",
    "LLMServerTokensPerSecondSensor",
    "MemoryUsedSensor",
    "OcEventCounterSensor",
    "PowerRailSensor",
    "PowerTotalSensor",
    "SwapUsedSensor",
    "TemperatureZoneSensor",
    "TokenCostCloudSensor",
    "TokenCostLocalSensor",
    "TokenSavingsRateSensor",
    "TokenSavingsTotalSensor",
    "TokenSpendTotalSensor",
    "TotalEnergyCostSensor",
    "UptimeSensor",
    "_EconomicsSensor",
    "_MoneySensor",
    "_SensorSync",
    "_desired_sensors",
    "_purge_litellm_tps",
    "_purge_owned_rename",
    "_purge_retired_loaded_models",
    "_scaling_served",
    "_setup_llm_services",
]
