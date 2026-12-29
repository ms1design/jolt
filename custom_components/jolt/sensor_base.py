"""Sensor entity base: shared availability + history-ring plumbing."""

from __future__ import annotations

import math
from collections import deque
from collections.abc import Mapping
from functools import wraps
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
    # Optional per-entity state stabilization: values are rounded to
    # ``_state_quantum`` and changes smaller than ``_state_deadband`` are
    # held at the last emitted value before HA writes state. This keeps
    # noisy jitter out of recorder rows and attribute diffs while leaving
    # the UI cadence untouched.
    _state_quantum: float | None = None
    _state_deadband: float | None = None
    # Gauge entities opt into a bounded in-memory ring of
    # recent values (``history`` extra attr) that feeds the card sparkline —
    # entities-only rule: no recorder dependency, resets on restart.
    history_len: int | None = None
    # The ring is display-only ephemera: keep it out of the recorder's
    # stored attribute blob (state writes still dedupe on the full attr dict
    # — the ring append dedupes unchanged values below so a quiet tick does
    # not mint a new state row at all).
    _unrecorded_attributes = frozenset({"history"})

    def __init_subclass__(cls, **kwargs: Any) -> None:
        """Wrap ``native_value`` properties with state stabilization.

        Subclasses keep declaring plain ``native_value`` properties; the
        wrapper applies their class-level ``_state_quantum`` /
        ``_state_deadband`` before HA stringifies and records the state.
        """
        super().__init_subclass__(**kwargs)
        prop = cls.__dict__.get("native_value")
        if isinstance(prop, property) and prop.fget is not None:
            raw = prop.fget

            @wraps(raw)
            def native_value(self: JetsonSensor) -> Any:
                return self._stabilize_native_value(raw(self))

            cls.native_value = property(native_value)  # type: ignore[assignment]

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Init the history ring when the subclass opts in."""
        super().__init__(*args, **kwargs)
        self._history: deque[float] = deque(maxlen=self.history_len or 0)
        self._last_stable_value: float | None = None
        self._stable_attributes: dict[str, float] = {}

    def _stabilize_native_value(self, value: Any) -> Any:
        """Quantize/deadband numeric states before a state write.

        Non-numeric and non-finite values pass through and reset the held
        value (an unavailable cycle or a new state kind must not inherit a
        stale deadband anchor).
        """
        if isinstance(value, bool) or not isinstance(value, int | float):
            self._last_stable_value = None
            self._stable_attributes.clear()
            return value
        number = float(value)
        if not math.isfinite(number):
            self._last_stable_value = None
            self._stable_attributes.clear()
            return value
        if self._state_quantum is None and self._state_deadband is None:
            self._last_stable_value = number
            return value
        quantum = self._state_quantum
        if quantum is not None and quantum > 0:
            number = round(number / quantum) * quantum
            number = round(number, 9)
            if number == 0:
                number = 0.0
        last = self._last_stable_value
        deadband = self._state_deadband
        if last is not None and deadband is not None and deadband > 0:
            if abs(number - last) < deadband:
                return last
        self._last_stable_value = number
        return number

    def _stabilize_attribute(
        self,
        key: str,
        value: Any,
        *,
        quantum: float | None = None,
        deadband: float | None = None,
    ) -> Any:
        """Quantize/hold a numeric recorded attribute like its state.

        Keeps attribute-only jitter from re-writing a held row; non-numeric
        values pass through and reset the anchor.
        """
        if isinstance(value, bool) or not isinstance(value, int | float):
            self._stable_attributes.pop(key, None)
            return value
        number = float(value)
        if not math.isfinite(number):
            self._stable_attributes.pop(key, None)
            return value
        if quantum is not None and quantum > 0:
            number = round(number / quantum) * quantum
            number = round(number, 9)
            if number == 0:
                number = 0.0
        last = self._stable_attributes.get(key)
        if last is not None and deadband is not None and deadband > 0:
            if abs(number - last) < deadband:
                return last
        self._stable_attributes[key] = number
        return number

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
                number = float(value)
                # Consecutive duplicate readings add no sparkline point and
                # would otherwise mutate the attribute list on every fan-out,
                # defeating HA's state/attribute dedupe and persisting a fresh
                # recorder row for an unchanged value.
                if not self._history or self._history[-1] != number:
                    self._history.append(number)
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
