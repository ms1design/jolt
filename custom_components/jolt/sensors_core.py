"""Compute-telemetry sensors: CPU, GPU, engines, memory, uptime."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from homeassistant.components.sensor import SensorDeviceClass, SensorStateClass
from homeassistant.const import PERCENTAGE, EntityCategory, UnitOfTime

from .coordinator import JetsonCoordinator
from .sensor_base import JetsonSensor
from .sensors_extract import (
    _board_uptime_seconds,
    _core_frequencies,
    _cpu_cores,
    _cpu_total,
    _gpu_record,
    _mapping,
    _memory_views,
    _mib_to_gib,
    _number,
)


class CpuUtilizationSensor(JetsonSensor):
    """Total CPU utilization across online cores."""

    history_len = 120  # sparkline ring
    _state_quantum = 0.1
    _state_deadband = 0.5

    _section_name = "cpu"
    _attr_translation_key = "cpu_utilization"
    _attr_icon = "mdi:cpu-64-bit"
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 1  # HA-native rounding

    @property
    def native_value(self) -> float | None:
        cpu = self._section()
        return _number(_cpu_total(cpu or {}).get("user"))


class CpuCoreUtilizationSensor(JetsonSensor):
    """Per-core CPU utilization (cpu_core_N row)."""

    _section_name = "cpu"
    _attr_entity_registry_enabled_default = False
    _state_quantum = 0.1
    _state_deadband = 0.5
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 1  # HA-native rounding
    _attr_icon = "mdi:cpu-64-bit"

    def __init__(
        self,
        coordinator: JetsonCoordinator,
        *,
        device_id: str,
        identity: Mapping[str, Any],
        suffix: str,
        core: str,
    ) -> None:
        """Bind a core-index entity with a stable unique id."""
        super().__init__(
            coordinator,
            device_id=device_id,
            identity=identity,
            suffix=suffix,
        )
        self._attr_name = f"cpu core {core} utilization"
        self._core = core

    @property
    def native_value(self) -> float | None:
        cpu = self._section()
        return _number(_cpu_cores(cpu or {}).get(self._core, {}).get("user"))


class CpuGovernorSensor(JetsonSensor):
    """CPU governor.

    Fed from the agent's served governor data only — an agent without a
    governor source reports unavailable, never a fabricated value.
    """

    _section_name = "cpu"
    _attr_translation_key = "cpu_governor"
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_icon = "mdi:cpu-64-bit"

    @property
    def native_value(self) -> str | None:
        cpu = self._section()
        governor = _cpu_total(cpu or {}).get("governor")
        return governor if isinstance(governor, str) and governor else None


class CpuFrequencySensor(JetsonSensor):
    """Fastest current CPU core frequency in MHz (one entity per device).

    Replaces the per-core ``frequencies`` attribute blob that used to ride
    the rarely-changing governor entity; the value is quantized/deadbanded
    like the other numeric telemetry.
    """

    _section_name = "cpu"
    _state_quantum = 0.1
    _state_deadband = 1.0
    _attr_translation_key = "cpu_frequency"
    _attr_device_class = SensorDeviceClass.FREQUENCY
    _attr_icon = "mdi:sine-wave"
    _attr_native_unit_of_measurement = "MHz"
    _attr_state_class = SensorStateClass.MEASUREMENT

    @property
    def native_value(self) -> float | None:
        cpu = self._section()
        frequencies = _core_frequencies(cpu or {})
        if not frequencies:
            return None
        return max(frequencies.values()) / 1000.0


class GpuUtilizationSensor(JetsonSensor):
    """GPU load."""

    history_len = 120  # sparkline ring
    _state_quantum = 0.1
    _state_deadband = 0.5

    _section_name = "gpu"
    _attr_translation_key = "gpu_utilization"
    _attr_icon = "mdi:expansion-card"
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_state_class = SensorStateClass.MEASUREMENT

    @property
    def native_value(self) -> float | None:
        gpu = self._section()
        record = _gpu_record(gpu or {})
        return _number(record.get("load")) if record is not None else None


class GpuFrequencySensor(JetsonSensor):
    """Current GPU frequency in MHz; min/max as attributes."""

    _section_name = "gpu"
    _state_quantum = 0.1
    _state_deadband = 1.0
    _attr_translation_key = "gpu_frequency"
    _attr_device_class = SensorDeviceClass.FREQUENCY
    _attr_icon = "mdi:sine-wave"
    _attr_native_unit_of_measurement = "MHz"
    _attr_state_class = SensorStateClass.MEASUREMENT
    _unrecorded_attributes = frozenset({"throttle_counters_us"})

    @property
    def native_value(self) -> float | None:
        gpu = self._section()
        record = _gpu_record(gpu or {})
        return _number(record.get("freq_cur_mhz")) if record is not None else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        gpu = self._section()
        record = _gpu_record(gpu or {}) or {}
        attrs: dict[str, Any] = {
            "min_mhz": record.get("freq_min_mhz"),
            "max_mhz": record.get("freq_max_mhz"),
        }
        # GB10 throttle telemetry — attributes only when the agent served
        # the block (jtop devices carry no throttle keys at all).
        if record.get("throttle_active") is not None:
            attrs["throttle_active"] = record["throttle_active"]
        if record.get("throttle_counters_us") is not None:
            attrs["throttle_counters_us"] = record["throttle_counters_us"]
        return attrs


class EngineLoadSensor(JetsonSensor):
    """Engine load (APE, DLA0.., NVDEC, NVENC).

    A missing/``None`` load renders unavailable, never 0.

    Detail row: opt-in through the entity registry (the old default was
    enabled; existing rows are disabled by the one-time entry v2 migration).
    """

    _section_name = "engines"
    _state_quantum = 0.1
    _state_deadband = 0.5
    _attr_entity_registry_enabled_default = False
    _attr_icon = "mdi:engine"
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(
        self,
        coordinator: JetsonCoordinator,
        *,
        device_id: str,
        identity: Mapping[str, Any],
        suffix: str,
        engine: str,
    ) -> None:
        """Bind an engine-name entity with a stable unique id."""
        super().__init__(
            coordinator,
            device_id=device_id,
            identity=identity,
            suffix=suffix,
        )
        self._attr_name = f"engine {engine.lower()} load"
        self._engine = engine

    @property
    def native_value(self) -> float | None:
        engines = self._section()
        record = _mapping(_mapping(engines or {}).get(self._engine))
        return _number(record.get("load"))


class MemoryUsedSensor(JetsonSensor):
    """RAM used in GiB with percent + total attributes."""

    history_len = 120  # sparkline ring

    _section_name = "memory"
    _state_quantum = 0.01
    _state_deadband = 0.05
    _attr_translation_key = "memory_used"
    _attr_device_class = SensorDeviceClass.DATA_SIZE
    _attr_icon = "mdi:memory"
    _attr_native_unit_of_measurement = "GiB"
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 2  # HA-native rounding

    @property
    def native_value(self) -> float | None:
        memory = self._section()
        if memory is None:
            return None
        ram, _, _ = _memory_views(memory)
        return _mib_to_gib(_number(ram.get("used_mib")))

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        memory = self._section()
        ram, _, _ = _memory_views(memory or {})
        total_gib = _mib_to_gib(ram.get("total_mib"))
        used_gib = self.native_value
        # Derive percent from the stabilized published state so the attr
        # holds with the deadband (raw percent jitter re-wrote held rows).
        percent = (
            round(100.0 * used_gib / total_gib, 1)
            if isinstance(used_gib, int | float) and total_gib
            else None
        )
        return {
            "percent": percent,
            "total_gib": None if total_gib is None else round(total_gib, 2),
        }


class SwapUsedSensor(JetsonSensor):
    """SWAP used in GiB with percent attribute."""

    _section_name = "memory"
    _state_quantum = 0.01
    _state_deadband = 0.05
    _attr_translation_key = "swap_used"
    _attr_device_class = SensorDeviceClass.DATA_SIZE
    _attr_icon = "mdi:file-swap"
    _attr_native_unit_of_measurement = "GiB"
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 2  # HA-native rounding

    @property
    def native_value(self) -> float | None:
        memory = self._section()
        if memory is None:
            return None
        _, swap, _ = _memory_views(memory)
        return _mib_to_gib(_number(swap.get("used_mib")))

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        memory = self._section()
        _, swap, _ = _memory_views(memory or {})
        total_gib = _mib_to_gib(swap.get("total_mib"))
        used_gib = self.native_value
        percent = (
            round(100.0 * used_gib / total_gib, 1)
            if isinstance(used_gib, int | float) and total_gib
            else None
        )
        return {
            "percent": percent,
            "total_gib": None if total_gib is None else round(total_gib, 2),
        }


class EmcUtilizationSensor(JetsonSensor):
    """EMC (memory controller) utilization Ⓓ with frequency attributes."""

    _section_name = "memory"
    _state_quantum = 0.1
    _state_deadband = 0.5
    _attr_entity_registry_enabled_default = False
    _attr_translation_key = "emc_utilization"
    _attr_icon = "mdi:chip"
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_state_class = SensorStateClass.MEASUREMENT

    def _emc(self) -> dict[str, float | None] | None:
        memory = self._section()
        if memory is None:
            return None
        _, _, emc = _memory_views(memory)
        return emc

    @property
    def native_value(self) -> float | None:
        emc = self._emc()
        return _number(emc.get("percent")) if emc is not None else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        emc = self._emc() or {}
        return {
            "frequency_cur_khz": emc.get("frequency_cur_khz"),
            "frequency_max_khz": emc.get("frequency_max_khz"),
            "frequency_min_khz": emc.get("frequency_min_khz"),
        }


class UptimeSensor(JetsonSensor):
    """Time since boot as an elapsed duration in seconds.

    Sourced from the BOARD uptime in the ``stats`` section (jtop ``uptime``
    / Spark ``uptime_s``), rendered by HA as a duration (device class
    ``duration``, unit ``s``). The snapshot's typed ``uptime`` is the
    agent-PROCESS uptime and must not masquerade as boot time — a routine
    agent upgrade would reset it. No board uptime ⇒
    unavailable, never a fabricated boot.
    """

    _attr_device_class = SensorDeviceClass.DURATION
    _attr_native_unit_of_measurement = UnitOfTime.SECONDS
    _attr_state_class = SensorStateClass.MEASUREMENT
    _state_quantum = 60.0
    _attr_translation_key = "uptime"
    _section_name = "stats"

    @property
    def native_value(self) -> float | None:
        """Elapsed seconds since boot (full precision state)."""
        return _board_uptime_seconds(self._section())
