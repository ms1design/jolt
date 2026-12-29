"""Snapshot-driven sensor-set sync and the one-time legacy migration.

The desired entity set is rebuilt from the current snapshot on every
coordinator tick; the legacy-registry migration runs on the first sync.
Removal goes through the entity registry so stale series disappear
instead of freezing.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from typing import Any

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.entity_registry import (
    EntityRegistry,
    RegistryEntryDisabler,
    async_entries_for_config_entry,
)
from homeassistant.helpers.entity_registry import async_get as async_get_entity_registry

from .control import FAMILY_DGX_SPARK
from .coordinator import JetsonCoordinator
from .economics import TokenEconomics
from .entity import live_identity
from .sensor_base import JetsonSensor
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
    JoulesPerTokenSensor,
    TokenCostCloudSensor,
    TokenCostLocalSensor,
    TokenSavingsRateSensor,
    TokenSavingsTotalSensor,
    TokenSpendTotalSensor,
    TotalEnergyCostSensor,
)
from .sensors_extract import (
    _core_frequencies,
    _cpu_cores,
    _disk_records,
    _emc_record,
    _fan_records,
    _power_view,
    _section,
    _temperature_zones,
)
from .sensors_health import (
    CodecUtilizationSensor,
    FanSpeedSensor,
    OcEventCounterSensor,
    TemperatureZoneSensor,
)
from .sensors_power import PowerRailSensor, PowerTotalSensor
from .sensors_system import _BOARD_FIELDS, BoardDiagnosticSensor, DiskUsageSensor

# Migration for the pre-1.0 breaking renames: the old per-mountpoint disk
# series used ``disk_usage_<index>`` unique ids; the single per-device entity
# is ``disk_usage``.
_LEGACY_DISK_SUFFIX = re.compile(r"-disk_usage_\d+$")

# Pre-1.0 removals: the fan-profile, jetson_clocks
# and nvpmodel MIRROR sensors are gone — the fan entity owns the preset, the
# switch owns the jc state, the select owns the mode (+ mode_id attribute).
# Their classes never produce entities again, so registry entries ending in
# these suffixes are ghosts and get removed (sensor domain only — the
# ``-jetson_clocks_switch``/``-jetson_clocks_on_boot`` switches are safe:
# different domain and suffix).
_REMOVED_SENSOR_SUFFIX = re.compile(
    r"-(?:fan_profile(?:_\w+)?|jetson_clocks|nvpmodel)$"
)

# DGX Spark retired its separate ``fan_speed[_N]`` sensors once the read-only
# native fan entities took over (they carry percentage + rpm attributes).
# Only flat Spark fan records match this suffix; other families keep theirs.
_SPARK_FAN_SENSOR_SUFFIX = re.compile(r"-fan_speed(?:_\d+)?$")


def _device_family(
    coordinator: JetsonCoordinator, identity: Mapping[str, Any]
) -> str | None:
    """Board family from the live snapshot capabilities, identity fallback."""
    data = coordinator.data
    caps: Any = data.capabilities if data is not None else None
    family = caps.get("family") if isinstance(caps, Mapping) else None
    if not isinstance(family, str) or not family:
        identity_caps = identity.get("capabilities")
        if isinstance(identity_caps, Mapping):
            family = identity_caps.get("family")
    return family if isinstance(family, str) and family else None


def _scaling_served(coordinator: JetsonCoordinator) -> bool:
    """True when the current snapshot serves a non-null ``3d_scaling``."""
    stats = _section(coordinator.data, "stats")
    if stats is None:
        return False
    return stats.get("3d_scaling") is not None


def _scaling_gate_settled(coordinator: JetsonCoordinator) -> bool:
    """True when the snapshot carries an authoritative ``stats`` section.

    ``_scaling_served`` is conclusive only on a present stats mapping: a
    null/absent section (degraded frame or section error) cannot prove the
    3D-scaling gate is closed, so the pre-gate ghost purge waits for a
    conclusive frame instead of deleting a customized row.
    """
    return _section(coordinator.data, "stats") is not None


def _desired_sensors(
    coordinator: JetsonCoordinator,
    device_id: str,
    identity: Mapping[str, Any],
    economics: TokenEconomics | None = None,
    *,
    existing: Mapping[str, JetsonSensor] | None = None,
    external_energy_entity: str | None = None,
) -> dict[str, JetsonSensor]:
    """Build the entity set the current snapshot calls for, keyed by unique_id.

    Capability gating: only sections the agent actually serves
    produce entities; dict keys drive the labelled series, so stale ones
    disappear with the data instead of freezing. The economics
    sensors are fixed scalars off the shared engine (added whenever the
    engine is wired).

    ``existing`` maps unique ids to live entities: matching keys are reused
    as-is and only missing sensors are instantiated, so a steady-state tick
    does not rebuild every entity object.
    """
    data = coordinator.data
    sensors: dict[str, JetsonSensor] = {}
    reused = existing or {}

    def add(cls: type[JetsonSensor], suffix: str, **kwargs: Any) -> None:
        """Instantiate one missing entity; the key is its ``unique_id``."""
        unique_id = f"{device_id}-{suffix}"
        if unique_id in sensors:
            return
        cached = reused.get(unique_id)
        if cached is not None:
            sensors[unique_id] = cached
            return
        sensors[unique_id] = cls(
            coordinator,
            device_id=device_id,
            identity=identity,
            suffix=suffix,
            **kwargs,
        )

    if data is not None:
        add(UptimeSensor, "uptime")

    if economics is not None:
        # the device-scoped token-economics scalars — always
        # offered (their values are None-safe by contract).
        add(EnergySensor, "energy", economics=economics)
        add(JoulesPerTokenSensor, "joules_per_token", economics=economics)
        add(TokenCostLocalSensor, "token_cost_local", economics=economics)
        add(TokenCostCloudSensor, "token_cost_cloud", economics=economics)
        add(TokenSavingsRateSensor, "token_savings_rate", economics=economics)
        add(TokenSavingsTotalSensor, "token_savings_total", economics=economics)
        add(TokenSpendTotalSensor, "token_spend_total", economics=economics)
        add(
            TotalEnergyCostSensor,
            "total_energy_cost",
            economics=economics,
            external_entity=external_energy_entity,
        )
        if external_energy_entity:
            add(
                ExternalEnergySensor,
                "external_energy",
                economics=economics,
                external_entity=external_energy_entity,
            )

    cpu = _section(data, "cpu")
    if cpu is not None:
        add(CpuUtilizationSensor, "cpu_utilization")
        add(CpuGovernorSensor, "cpu_governor")
        if _core_frequencies(cpu):
            add(CpuFrequencySensor, "cpu_frequency")
        for core in _cpu_cores(cpu):
            add(CpuCoreUtilizationSensor, f"cpu_core_{core}_utilization", core=core)

    gpu = _section(data, "gpu")
    if gpu is not None:
        add(GpuUtilizationSensor, "gpu_utilization")
        add(GpuFrequencySensor, "gpu_frequency")

    memory = _section(data, "memory")
    if memory is not None:
        add(MemoryUsedSensor, "memory_used")
        add(SwapUsedSensor, "swap_used")
        if _emc_record(memory.get("EMC")) is not None:
            add(EmcUtilizationSensor, "emc_utilization")

    temperature = _section(data, "temperature")
    if temperature is not None:
        for zone in _temperature_zones(temperature):
            add(TemperatureZoneSensor, f"temperature_{zone.lower()}", zone=zone)

    power = _section(data, "power")
    if power is not None:
        rails, _ = _power_view(power)
        for rail in rails:
            add(PowerRailSensor, f"power_{rail.lower()}", rail=rail)
        # Total is always offered with the section: a None total renders
        # unavailable, never hides the row.
        add(PowerTotalSensor, "power_total")

    fan = _section(data, "fan")
    if fan is not None and _device_family(coordinator, identity) != FAMILY_DGX_SPARK:
        # DGX Spark reads fan duty + RPM from its native read-only fan
        # entities; the separate fan_speed sensor would duplicate that.
        for record in _fan_records(fan):
            add(FanSpeedSensor, record.suffix, record=record)

    engines = _section(data, "engines")
    if engines is not None:
        for name, record in engines.items():
            if isinstance(record, dict):
                add(EngineLoadSensor, f"engine_{name.lower()}_load", engine=name)

    disk = _section(data, "disk")
    if disk is not None:
        disk_records = _disk_records(disk)
        multi = len(disk_records) > 1
        for index, disk_record in enumerate(disk_records):
            # One entity per device; a genuine multi-device host
            # keeps an index suffix + mountpoint name to disambiguate.
            if multi:
                mount = disk_record.get("mount")
                label = mount if isinstance(mount, str) and mount else str(index)
                suffix = f"disk_usage_{index}"
            else:
                label = None
                suffix = "disk_usage"
            add(DiskUsageSensor, suffix, label=label)

    board = _section(data, "board")
    if board is not None:
        for field in _BOARD_FIELDS:
            value = board.get(field.key)
            if value is not None:
                add(BoardDiagnosticSensor, f"board_{field.key}", field=field)

    health = _section(data, "health")
    if isinstance(health, Mapping):
        oc = health.get("oc")
        if isinstance(oc, Mapping) and isinstance(oc.get("counters"), Mapping):
            for counter in sorted(oc["counters"]):
                add(OcEventCounterSensor, f"oc_{counter}_events", counter=counter)
        codec = health.get("codec")
        if isinstance(codec, Mapping):
            for block in sorted(codec):
                if isinstance(codec[block], Mapping):
                    add(
                        CodecUtilizationSensor,
                        f"codec_{block}_utilization",
                        block=block,
                    )

    return sensors


class _SensorSync:
    """Keeps the platform's sensor set in sync with the latest snapshot.

    Fixed scalars follow their source section; labelled series follow the
    served dict keys. Removal goes through the entity registry
    (``async_remove`` fires the registry-update event that cleans state and
    platform bookkeeping — HA 2025.1 contract), so a stale series truly
    disappears instead of freezing on its last value.
    """

    def __init__(
        self,
        hass: HomeAssistant,
        coordinator: JetsonCoordinator,
        device_id: str,
        identity: Mapping[str, Any],
        entry_id: str,
        add_entities: AddEntitiesCallback,
        economics: TokenEconomics | None = None,
        external_energy_entity: str | None = None,
    ) -> None:
        """Capture the platform wiring for one config entry."""
        self._hass = hass
        self._coordinator = coordinator
        self._device_id = device_id
        self._identity = identity
        self._entry_id = entry_id
        self._add_entities = add_entities
        self._economics = economics
        self._external_energy_entity = external_energy_entity
        self._entities: dict[str, JetsonSensor] = {}
        self._unsub: Callable[[], None] | None = None
        self._migrated = False
        self._scaling_purge_done = False

    def subscribe(self) -> None:
        """Listen to every coordinator update (including availability flips)."""
        self._unsub = self._coordinator.async_add_listener(self.sync)

    def disable(self) -> None:
        """Unsubscribe on entry unload (registered via ``async_on_unload``)."""
        if self._unsub is not None:
            self._unsub()
            self._unsub = None

    def _migrate_legacy_entries(
        self,
        registry: EntityRegistry,
        desired: set[str],
        *,
        has_snapshot: bool,
        external_configured: bool,
    ) -> None:
        """One-time upgrade cleanup for the pre-1.0 renames/removals.

        - registry entries of the removed mirror sensors (fan_profile /
          jetson_clocks / nvpmodel) are deleted outright — the classes are
          gone, so these are always ghosts.
        - Old per-mountpoint ``disk_usage_<index>`` registry entries are
          removed (the agent dedupes per device now; their restored states
          would otherwise linger as "unavailable" ghosts) — entries the
          CURRENT snapshot still calls for are kept.
        - the cpu governor row the integration disabled historically is
          re-enabled (it remains default-enabled). Detail rows (cores,
          rails, codecs, engines) are opt-in since entry v2 and are not
          re-enabled here.
        - the jetson_clocks boot-persist switch is re-enabled the same
          way (the default flipped to enabled, and HA never re-evaluates
          ``enabled_default`` on an existing entry).
        - the reboot-required binary sensor joins that set (default-enabled
          so a healthy device shows a real ``off`` instead of a hidden
          row).
        - DGX Spark ``fan_speed[_N]`` registry rows are deleted: the native
          read-only fan entities own duty + RPM now, so the separate sensors
          would linger as ghosts.
        - cpu utilization rows created before the precision attribute
          get ``suggested_display_precision=1`` patched into their registry
          options (HA only applies initial options at CREATION time; a
          user-set precision is never overwritten).
        - ``external_energy`` registry rows survive a config-entry reload
          with a fresh sync (empty ``_entities``) while the option is set;
          clearing ``external_energy_entity`` explicitly removes the ghost
          row. The configured check (not the snapshot-gated ``desired``
          set) keeps the row intact through the fresh SSE data-less setup.
        """
        entries = async_entries_for_config_entry(registry, self._entry_id)
        identity = live_identity(self._coordinator, self._identity)
        spark = _device_family(self._coordinator, identity) == FAMILY_DGX_SPARK
        for entry in entries:
            unique_id = entry.unique_id or ""
            if entry.domain not in (
                "sensor",
                "switch",
                "binary_sensor",
                "number",
            ) or (entry.entity_id is None):
                continue
            if entry.domain == "sensor" and (
                _REMOVED_SENSOR_SUFFIX.search(unique_id)
                or (unique_id.endswith("-external_energy") and not external_configured)
            ):
                registry.async_remove(entry.entity_id)
            elif not has_snapshot:
                continue
            elif (
                entry.domain == "sensor"
                and spark
                and _SPARK_FAN_SENSOR_SUFFIX.search(unique_id)
            ):
                registry.async_remove(entry.entity_id)
            elif _LEGACY_DISK_SUFFIX.search(unique_id) and unique_id not in desired:
                registry.async_remove(entry.entity_id)
            elif entry.disabled_by is RegistryEntryDisabler.INTEGRATION and (
                unique_id.endswith("-cpu_governor")
                or unique_id.endswith("-cpu_frequency")
                or unique_id.endswith("-jetson_clocks_on_boot")
                or unique_id.endswith("-reboot_required")
            ):
                registry.async_update_entity(entry.entity_id, disabled_by=None)
            elif entry.domain == "sensor" and (
                unique_id.endswith("-cpu_utilization")
                or ("-cpu_core_" in unique_id and unique_id.endswith("_utilization"))
            ):
                entry_options = entry.options
                sensor_raw = entry_options.get("sensor") if entry_options else None
                sensor_options = dict(sensor_raw or {})
                if sensor_options.get("suggested_display_precision") is None:
                    registry.async_update_entity_options(
                        entry.entity_id,
                        "sensor",
                        {**sensor_options, "suggested_display_precision": 1},
                    )

    def _purge_scaling_ghost(self, registry: EntityRegistry) -> None:
        """One-shot purge of the pre-gate ``-gpu_scaling_3d`` registry ghost.

        Runs only once a snapshot carries an authoritative ``stats`` section
        and only while that snapshot serves no ``3d_scaling``: a serving
        snapshot opens the gate (the registry row — possibly customized and
        enabled — is legitimate and the number platform adopts it), while a
        null/absent stats section proves nothing and retries on a later sync.
        """
        if self._scaling_purge_done or not _scaling_gate_settled(self._coordinator):
            return
        self._scaling_purge_done = True
        if _scaling_served(self._coordinator):
            return
        for entry in async_entries_for_config_entry(registry, self._entry_id):
            unique_id = entry.unique_id or ""
            if (
                entry.domain == "number"
                and entry.entity_id is not None
                and unique_id.endswith("-gpu_scaling_3d")
            ):
                registry.async_remove(entry.entity_id)

    @callback
    def sync(self) -> None:
        """Reconcile the entity set with the current snapshot."""
        registry = async_get_entity_registry(self._hass)
        identity = live_identity(self._coordinator, self._identity)
        if self._coordinator.data is None:
            # Fresh SSE setup forwards platforms before the first frame.
            # Data-independent ghost cleanups still run and the always-
            # offered economics entities (fed by restored state) are created;
            # snapshot-gated migrations/entities wait for the first snapshot.
            self._migrate_legacy_entries(
                registry,
                set(),
                has_snapshot=False,
                external_configured=bool(self._external_energy_entity),
            )
            desired = _desired_sensors(
                self._coordinator,
                self._device_id,
                identity,
                self._economics,
                existing=self._entities,
                external_energy_entity=self._external_energy_entity,
            )
            new_entities: list[JetsonSensor] = []
            for unique_id, entity in desired.items():
                if unique_id not in self._entities:
                    self._entities[unique_id] = entity
                    new_entities.append(entity)
            if new_entities:
                self._add_entities(new_entities)
            return

        desired = _desired_sensors(
            self._coordinator,
            self._device_id,
            identity,
            self._economics,
            existing=self._entities,
            external_energy_entity=self._external_energy_entity,
        )

        if not self._migrated:
            self._migrated = True
            self._migrate_legacy_entries(
                registry,
                set(desired),
                has_snapshot=True,
                external_configured=bool(self._external_energy_entity),
            )
        self._purge_scaling_ghost(registry)

        new: list[JetsonSensor] = []
        for unique_id, entity in desired.items():
            if unique_id not in self._entities:
                self._entities[unique_id] = entity
                new.append(entity)

        for unique_id in set(self._entities) - desired.keys():
            entity = self._entities[unique_id]
            if entity.entity_id is None:
                continue  # registration still in flight — retry next cycle
            del self._entities[unique_id]
            registry.async_remove(entity.entity_id)

        if new:
            self._add_entities(new)
