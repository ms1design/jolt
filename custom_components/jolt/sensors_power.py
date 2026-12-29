"""Power sensors: per-rail draw and the envelope-aware total."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from homeassistant.components.sensor import SensorDeviceClass, SensorStateClass

from .coordinator import JetsonCoordinator
from .power_envelope import envelope_w
from .sensor_base import JetsonSensor
from .sensors_extract import _number, _power_view
from .transport import AgentSnapshot


class PowerRailSensor(JetsonSensor):
    """One INA3221 power rail in W (power row)."""

    _section_name = "power"
    _attr_entity_registry_enabled_default = False
    _state_quantum = 0.01
    _state_deadband = 0.05
    _attr_device_class = SensorDeviceClass.POWER
    _attr_native_unit_of_measurement = "W"
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(
        self,
        coordinator: JetsonCoordinator,
        *,
        device_id: str,
        identity: Mapping[str, Any],
        suffix: str,
        rail: str,
    ) -> None:
        """Bind a power-rail entity with a stable unique id."""
        super().__init__(
            coordinator,
            device_id=device_id,
            identity=identity,
            suffix=suffix,
        )
        self._attr_name = f"power {rail}"
        self._rail = rail

    @property
    def native_value(self) -> float | None:
        power = self._section()
        if power is None:
            return None
        rails, _ = _power_view(power)
        return _number(rails.get(self._rail))


def _board_module(identity: Mapping[str, Any]) -> str | None:
    """The board identity string for envelope matching (``module`` → ``model``).

    The same module-or-model fact path the device name uses
    (:func:`~.entity.build_device_info`): jtop boards serve ``Module``, while
    the Spark provider deliberately serves an empty ``Module`` with the DMI
    product name as ``Model`` ("DGX Spark") — the fallback is what lets the
    Spark envelope resolve.
    """
    for key in ("module", "model"):
        value = identity.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def _served_power_mode(data: AgentSnapshot | None) -> str | None:
    """The served nvpmodel mode name — the path the power-mode select reads.

    ``sections["stats"]["nvp model"]``; ``None`` when the snapshot, section,
    or key is absent (DGX Spark serves no nvpmodel at all).
    """
    stats = data.sections.get("stats") if data is not None else None
    name = (stats or {}).get("nvp model")
    return name if isinstance(name, str) and name else None


class PowerTotalSensor(JetsonSensor):
    """Onboard module/GPU power draw in W (power_total row; not wall power)."""

    history_len = 120  # sparkline ring
    _state_quantum = 0.01
    _state_deadband = 0.05

    _section_name = "power"
    _attr_device_class = SensorDeviceClass.POWER
    _attr_native_unit_of_measurement = "W"
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_translation_key = "power_total"

    @property
    def native_value(self) -> float | None:
        power = self._section()
        if power is None:
            return None
        _, total = _power_view(power)
        return _number(total)

    @property
    def extra_state_attributes(self) -> Mapping[str, Any] | None:
        """History ring + the resolved envelope as ``max_power_w``.

        The mode's nvpmodel budget when the served mode name carries one,
        else the module TDP ceiling; omitted entirely when neither the board
        identity nor the mode resolves — a missing attribute, never a guess.
        """
        attributes: dict[str, Any] = {}
        base = super().extra_state_attributes
        if base:
            attributes.update(base)
        envelope = envelope_w(
            _board_module(self.live_identity),
            _served_power_mode(self.coordinator.data),
        )
        if envelope is not None:
            attributes["max_power_w"] = envelope
        return attributes or None
