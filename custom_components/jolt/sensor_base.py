"""Sensor entity base: shared availability + history-ring plumbing."""

from __future__ import annotations

from collections import deque
from collections.abc import Mapping
from typing import Any

from homeassistant.components.sensor import SensorEntity
from homeassistant.core import callback

from .entity import JetsonEntity
from .sensors_extract import _section


class JetsonSensor(JetsonEntity, SensorEntity):
    """Sensor base: a ``None`` value means unavailable this cycle.

    Never report a frozen or zeroed stand-in for a missing reading.
    """

    _section_name: str | None = None
    # Gauge entities opt into a bounded in-memory ring of
    # recent values (``history`` extra attr) that feeds the card sparkline —
    # entities-only rule: no recorder dependency, resets on restart.
    history_len: int | None = None

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Init the history ring when the subclass opts in."""
        super().__init__(*args, **kwargs)
        self._history: deque[float] = deque(maxlen=self.history_len or 0)

    @callback
    def _handle_coordinator_update(self) -> None:
        """Record the ring, then the ONE state write.

        Recording happens inside the single update handler so every tick
        costs exactly ONE state-machine write — a second listener writing
        on top of the ``CoordinatorEntity`` write would double every tick
        for every history entity (the availability-flip nudges ride the
        same listener set, semantics unchanged).
        """
        if self.history_len:
            value = self.native_value
            if isinstance(value, int | float) and not isinstance(value, bool):
                self._history.append(float(value))
        super()._handle_coordinator_update()

    @property
    def extra_state_attributes(self) -> Mapping[str, Any] | None:
        """Carry the sparkline ring when enabled (last ``history_len`` pts)."""
        if not self.history_len:
            return None
        return {"history": list(self._history)}

    def _section(self) -> Mapping[str, Any] | None:
        """The entity's source section of the current snapshot (may be gone)."""
        if self._section_name is None:
            return None
        return _section(self.coordinator.data, self._section_name)

    @property
    def available(self) -> bool:
        """Coordinator available AND this cycle's value present."""
        return self.coordinator.available and self.native_value is not None
