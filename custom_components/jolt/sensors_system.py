"""System-shape sensors: disk usage and board diagnostics fields."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from homeassistant.components.sensor import SensorDeviceClass, SensorStateClass
from homeassistant.const import EntityCategory

from .coordinator import JetsonCoordinator
from .sensor_base import JetsonSensor
from .sensors_extract import _disk_records, _number


class DiskUsageSensor(JetsonSensor):
    """Disk usage in GiB (jtop fidelity — 1024³ kept).

    ONE entity per device: used GiB of the device's real root
    mount; total/percent ride as attributes. The old per-mountpoint
    ``disk_usage_N`` scheme is gone — a breaking rename, accepted pre-1.0.
    """

    _section_name = "disk"
    _state_quantum = 0.1
    _state_deadband = 0.5
    _attr_device_class = SensorDeviceClass.DATA_SIZE
    _attr_native_unit_of_measurement = "GiB"
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 1  # HA-native rounding

    def __init__(
        self,
        coordinator: JetsonCoordinator,
        *,
        device_id: str,
        identity: Mapping[str, Any],
        suffix: str,
        label: str | None,
    ) -> None:
        """Bind a disk entity; ``label`` disambiguates multi-mount sets."""
        super().__init__(
            coordinator,
            device_id=device_id,
            identity=identity,
            suffix=suffix,
        )
        self._attr_name = "disk usage" if label is None else f"disk usage {label}"
        self._suffix = suffix

    def _current_record(self) -> Mapping[str, Any] | None:
        """The disk record matching this entity in the current snapshot."""
        disk = self._section()
        if disk is None:
            return None
        records = _disk_records(disk)
        if self._suffix == "disk_usage":
            return records[0] if len(records) == 1 else None
        prefix = "disk_usage_"
        if not self._suffix.startswith(prefix):
            return None
        try:
            index = int(self._suffix[len(prefix) :])
        except ValueError:
            return None
        if 0 <= index < len(records):
            return records[index]
        return None

    @property
    def native_value(self) -> float | None:
        record = self._current_record()
        return _number(record.get("used_gib")) if record is not None else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        record = self._current_record()
        if record is None:
            return {}
        total_gib = record.get("total_gib")
        used_gib = self.native_value
        percent = (
            round(100.0 * used_gib / total_gib, 1)
            if isinstance(used_gib, int | float) and total_gib
            else None
        )
        attributes: dict[str, Any] = {
            "total_gib": None if total_gib is None else round(total_gib, 2),
            "percent": percent,
        }
        if (mount := record.get("mount")) is not None:
            attributes["mount"] = mount
        return attributes


#: Canonical board fields → diagnostics sensors. One entity per
#: field, string state, static (no state class), DIAGNOSTIC category; an
#: entity exists only while the agent serves a value for the field.
@dataclass(frozen=True, slots=True)
class BoardField:
    """One canonical board key and how it renders."""

    key: str
    name: str
    unit: str | None = None
    gib_from_mib: bool = False  # memory/swap totals render as GiB strings
    icon: str | None = None  # mdi icon


_BOARD_FIELDS: tuple[BoardField, ...] = (
    BoardField(
        "memory_total_mib",
        "total memory size",
        "GiB",
        gib_from_mib=True,
        icon="mdi:memory",
    ),
    BoardField(
        "swap_total_mib",
        "total swap size",
        "GiB",
        gib_from_mib=True,
        icon="mdi:file-swap",
    ),
    BoardField("hostname", "hostname", icon="mdi:server-network"),
    BoardField("ip", "ip", icon="mdi:ip-network"),
    BoardField("system", "system", icon="mdi:linux"),
    BoardField("machine", "machine architecture", icon="mdi:chip"),
    BoardField("release", "release", icon="mdi:tag"),
    BoardField("distribution", "device os distribution", icon="mdi:linux"),
    BoardField("module", "hardware name", icon="mdi:rename"),
    BoardField("part_number", "699-level part number", icon="mdi:barcode"),
    BoardField("p_number", "p-number", icon="mdi:barcode"),
    BoardField("soc", "soc", icon="mdi:chip"),
    BoardField("cuda_arch_bin", "cuda arch bin", icon="mdi:numeric"),
    BoardField("l4t", "l4t", icon="mdi:tag"),
    BoardField("jetpack", "jetpack", icon="mdi:rocket-launch"),
    BoardField("cuda", "cuda", icon="mdi:package-variant"),
    BoardField("cudnn", "cudnn", icon="mdi:package-variant"),
    BoardField("tensorrt", "tensorrt", icon="mdi:package-variant"),
    BoardField("vpi", "vpi", icon="mdi:package-variant"),
    BoardField("opencv", "opencv", icon="mdi:package-variant"),
)


class BoardDiagnosticSensor(JetsonSensor):
    """One static board/diagnostics field as a string state.

    Pure passthrough of the agent's canonical ``board`` section — the value
    is sourced, never fabricated; a field the agent does not serve simply
    has no entity.
    """

    _section_name = "board"
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(
        self,
        coordinator: JetsonCoordinator,
        *,
        device_id: str,
        identity: Mapping[str, Any],
        suffix: str,
        field: BoardField,
    ) -> None:
        """Bind one board-field entity with a stable unique id."""
        super().__init__(
            coordinator,
            device_id=device_id,
            identity=identity,
            suffix=suffix,
        )
        self._attr_name = field.name
        if field.unit is not None:
            self._attr_native_unit_of_measurement = field.unit
        if field.icon is not None:
            self._attr_icon = field.icon
        self._field = field

    @property
    def native_value(self) -> str | None:
        board = self._section()
        if board is None:
            return None
        value = board.get(self._field.key)
        if self._field.gib_from_mib:
            mib = _number(value)
            return None if mib is None else f"{mib / 1024.0:.1f}"
        if value is None or isinstance(value, bool):
            return None
        text = str(value).strip()
        return text or None
