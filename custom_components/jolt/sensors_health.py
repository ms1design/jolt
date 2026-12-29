"""Health/thermal sensors: temperatures, fans, throttling, codec load."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from homeassistant.components.sensor import SensorDeviceClass, SensorStateClass
from homeassistant.const import PERCENTAGE, EntityCategory

from .coordinator import JetsonCoordinator
from .sensor_base import JetsonSensor
from .sensors_extract import (
    FanRecord,
    TemperatureZone,
    _fan_records,
    _number,
    _section,
    _temperature_zone_records,
)

# Fan speed unit: no UnitOfFrequency member for RPM exists in HA const.
_UNIT_RPM = "RPM"


class TemperatureZoneSensor(JetsonSensor):
    """One thermal zone in °C (temperature row)."""

    history_len = 120  # sparkline ring
    _state_quantum = 0.1
    _state_deadband = 0.5

    _section_name = "temperature"
    _attr_device_class = SensorDeviceClass.TEMPERATURE
    _attr_native_unit_of_measurement = "°C"
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(
        self,
        coordinator: JetsonCoordinator,
        *,
        device_id: str,
        identity: Mapping[str, Any],
        suffix: str,
        zone: str,
    ) -> None:
        """Bind a thermal-zone entity with a stable unique id."""
        super().__init__(
            coordinator,
            device_id=device_id,
            identity=identity,
            suffix=suffix,
        )
        self._attr_name = f"temperature {zone}"
        self._zone = zone

    def _current_zone(self) -> TemperatureZone | None:
        """This entity's zone record from the current temperature section."""
        temperature = self._section()
        if temperature is None:
            return None
        return _temperature_zone_records(temperature).get(self._zone)

    @property
    def native_value(self) -> float | None:
        zone = self._current_zone()
        return zone.temp_c if zone is not None else None

    @property
    def extra_state_attributes(self) -> Mapping[str, Any] | None:
        """History ring + per-zone thermal limits when the agent served them.

        ``max_temp_c``/``crit_temp_c`` are the per-device gauge scale source;
        absent limits are omitted, never guessed.
        """
        attributes: dict[str, Any] = {}
        base = super().extra_state_attributes
        if base:
            attributes.update(base)
        zone = self._current_zone()
        if zone is not None:
            if zone.max_temp_c is not None:
                attributes["max_temp_c"] = zone.max_temp_c
            if zone.crit_temp_c is not None:
                attributes["crit_temp_c"] = zone.crit_temp_c
        return attributes or None


class FanSpeedSensor(JetsonSensor):
    """Fan speed in RPM with PWM percent attribute."""

    _section_name = "fan"
    _state_quantum = 10.0
    _state_deadband = 20.0
    _attr_icon = "mdi:fan"
    _attr_native_unit_of_measurement = _UNIT_RPM
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(
        self,
        coordinator: JetsonCoordinator,
        *,
        device_id: str,
        identity: Mapping[str, Any],
        suffix: str,
        record: FanRecord,
    ) -> None:
        """Bind a fan entity from its normalized record."""
        super().__init__(
            coordinator,
            device_id=device_id,
            identity=identity,
            suffix=suffix,
        )
        self._attr_name = record.name
        self._suffix = suffix

    def _current_record(self) -> FanRecord | None:
        """The fan record matching this entity in the current snapshot."""
        fan = self._section()
        if fan is None:
            return None
        return next(
            (record for record in _fan_records(fan) if record.suffix == self._suffix),
            None,
        )

    @property
    def native_value(self) -> float | None:
        record = self._current_record()
        return record.rpm if record is not None else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        record = self._current_record()
        pwm = self._stabilize_attribute(
            "pwm_percent",
            record.pwm_percent if record is not None else None,
            quantum=0.1,
            deadband=1.0,
        )
        return {"pwm_percent": None if pwm is None else round(pwm, 1)}


class OcEventCounterSensor(JetsonSensor):
    """One over-current throttling-event counter (hwmon ``soctherm_oc``).

    Cumulative since driver load — ``TOTAL`` (not ``TOTAL_INCREASING``:
    a counter that resets only on module reload would read as a
    legitimate decrease otherwise). The paired ``throt_en`` flag rides
    as an attribute; a raised flag with a flat counter is the
    interesting state (throttle armed, firing pending).
    """

    _section_name = "health"
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_icon = "mdi:counter"
    _attr_state_class = SensorStateClass.TOTAL

    def __init__(
        self,
        coordinator: JetsonCoordinator,
        *,
        device_id: str,
        identity: Mapping[str, Any],
        suffix: str,
        counter: str,
    ) -> None:
        super().__init__(
            coordinator,
            device_id=device_id,
            identity=identity,
            suffix=suffix,
        )
        self._counter = counter
        self._attr_name = f"oc {counter} events"

    def _oc(self) -> Mapping[str, Any] | None:
        health = _section(self.coordinator.data, "health")
        record = health.get("oc") if isinstance(health, Mapping) else None
        return record if isinstance(record, Mapping) else None

    @property
    def native_value(self) -> float | None:
        counters = (self._oc() or {}).get("counters")
        if not isinstance(counters, Mapping):
            return None
        return _number(counters.get(self._counter))

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        throttle = (self._oc() or {}).get("throttle_enabled")
        if not isinstance(throttle, Mapping):
            return {}
        flag = throttle.get(self._counter)
        return {"throttle_enabled": flag} if flag is not None else {}


class CodecUtilizationSensor(JetsonSensor):
    """Per-block hardware codec utilization (encoder/decoder/jpg/ofa).

    NVML-sourced on the agent — only blocks the driver reports appear,
    so the entity set is board-shaped by construction.
    """

    history_len = 120  # sparkline ring
    _state_quantum = 0.1
    _state_deadband = 0.5
    _attr_entity_registry_enabled_default = False

    _section_name = "health"
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_icon = "mdi:movie-open-settings"

    def __init__(
        self,
        coordinator: JetsonCoordinator,
        *,
        device_id: str,
        identity: Mapping[str, Any],
        suffix: str,
        block: str,
    ) -> None:
        super().__init__(
            coordinator,
            device_id=device_id,
            identity=identity,
            suffix=suffix,
        )
        self._block = block
        self._attr_name = f"codec {block} utilization"

    def _record(self) -> Mapping[str, Any] | None:
        health = _section(self.coordinator.data, "health")
        codec = health.get("codec") if isinstance(health, Mapping) else None
        record = codec.get(self._block) if isinstance(codec, Mapping) else None
        return record if isinstance(record, Mapping) else None

    @property
    def native_value(self) -> float | None:
        record = self._record()
        return _number(record.get("pct")) if record is not None else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        record = self._record()
        if record is None or record.get("window_us") is None:
            return {}
        return {"sample_period_us": record["window_us"]}
