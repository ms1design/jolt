"""Fan platform for the Jetson integration.

``fan.<dev>_fan`` (one entity per fan controller on multi-fan boards) —
manual ``percentage`` 0–100 (the agent stops ``nvfancontrol`` and switches
the thermal governor to ``user_space`` first — jtop semantics)
and ``preset_modes`` from the FULL profile catalog the agent serves per
controller (jtop ``all_profiles``). ``oscillation`` is n/a (no
such control exists on Jetson hardware).

Fan-off semantics (cooling must never be accidentally
disableable): HA's fan domain always offers on/off, and a stopped fan is a
hardware hazard, so this entity never writes 0% — ``turn_off`` (and a 0
percentage) reverts the device to its default profile (the agent resolves
``FAN_DEFAULT_PROFILE`` from ``/etc/nvfancontrol.conf`` at runtime), and
``turn_on`` without arguments does the same. The Fan entity is the single
writable surface; the rpm/pwm/profile sensors are read-only.

The agent serves the current profile per controller plus the catalog; older
agents served only the current one, so the preset catalog still accumulates
the profiles seen in snapshots (sticky) as a fallback. Switching to a
profile POSTs ``{"mode": "profile", "value": <name>}``, which restarts
``nvfancontrol`` agent-side. Unknown profiles are rejected by the agent
(400 → error surface).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from homeassistant.components.fan import FanEntity, FanEntityFeature
from homeassistant.core import callback

from .control import (
    FAMILY_DGX_SPARK,
    JetsonControlEntity,
    JetsonControlPanel,
    PendingControl,
    async_purge_control_entities,
    enabled_controls,
    get_control_panel,
    resolve_capabilities,
)
from .coordinator import JetsonCoordinator
from .entity import JetsonEntity
from .platform import PlatformContext, after_snapshot, device_platform
from .sensors_extract import FanRecord, _fan_records

# Entity updates read the entry coordinator's cache — no per-entity I/O,
# so the platform never throttles (Silver parallel-updates).
PARALLEL_UPDATES = 0


def _controller_records(
    fan_section: Mapping[str, Any] | None,
) -> dict[str, Mapping[str, Any]]:
    """The jtop per-controller fan mapping (DGX Spark flat shapes have none)."""
    if not isinstance(fan_section, Mapping):
        return {}
    return {
        str(key): value
        for key, value in fan_section.items()
        if isinstance(value, Mapping)
    }


def _speed_percent(record: Mapping[str, Any]) -> int | None:
    """First served PWM speed as an int percent (jtop serves floats)."""
    speeds = record.get("speed")
    if isinstance(speeds, list) and speeds:
        value = speeds[0]
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return int(round(float(value)))
    return None


def _profile(record: Mapping[str, Any]) -> str | None:
    profile = record.get("profile")
    return profile if isinstance(profile, str) and profile else None


def _served_profiles(record: Mapping[str, Any]) -> list[str]:
    """The controller's served profile catalog (jtop ``all_profiles``)."""
    profiles = record.get("profiles")
    if not isinstance(profiles, list):
        return []
    return [name for name in profiles if isinstance(name, str) and name]


class JetsonFan(JetsonControlEntity, FanEntity):
    """Fan control: manual percentage, profile preset, safe on/off."""

    _attr_supported_features = (
        FanEntityFeature.SET_SPEED
        | FanEntityFeature.PRESET_MODE
        | FanEntityFeature.TURN_ON
        | FanEntityFeature.TURN_OFF
    )

    def __init__(
        self,
        coordinator: JetsonCoordinator,
        *,
        panel: JetsonControlPanel,
        device_id: str,
        identity: Mapping[str, Any],
        suffix: str,
        controller: str | None,
        name: str,
    ) -> None:
        """Bind one fan controller (``None`` = first served, if any)."""
        super().__init__(
            coordinator,
            panel=panel,
            device_id=device_id,
            identity=identity,
            suffix=suffix,
        )
        self._attr_name = name
        self._controller = controller
        # Sticky catalog of profiles seen in snapshots (the agent serves only
        # the current one —  "profiles from agent").
        self._known_profiles: set[str] = set()
        self._remember_profile()

    def _record(self) -> Mapping[str, Any]:
        """This entity's fan-controller record of the current snapshot."""
        data = self.coordinator.data
        controllers = _controller_records(data.sections.get("fan") if data else None)
        if self._controller is not None:
            return controllers.get(self._controller, {})
        for record in controllers.values():
            return record
        return {}

    def _served_speed(self) -> int | None:
        return _speed_percent(self._record())

    def _served_profile(self) -> str | None:
        return _profile(self._record())

    def _remember_profile(self) -> None:
        profile = self._served_profile()
        if profile is not None:
            self._known_profiles.add(profile)

    @callback
    def _handle_coordinator_update(self) -> None:
        """Grow the preset catalog, then run the base confirm/revert flow."""
        self._remember_profile()
        super()._handle_coordinator_update()

    def _pending_confirmed(self, pending: PendingControl) -> bool:
        """Speed pending confirms on the served PWM; profile on the served one."""
        kind, value = pending.target
        if kind == "speed":
            served = self._served_speed()
            return served is not None and served == value
        return bool(self._served_profile() == value)

    @property
    def percentage(self) -> int | None:
        """Pending speed while unconfirmed, else the served PWM percent."""
        if self._pending is not None and self._pending.target[0] == "speed":
            return int(self._pending.target[1])
        return self._served_speed()

    @property
    def preset_mode(self) -> str | None:
        """Pending profile while unconfirmed, else the served profile."""
        if self._pending is not None and self._pending.target[0] == "profile":
            return str(self._pending.target[1])
        return self._served_profile()

    @property
    def preset_modes(self) -> list[str] | None:
        """The served catalog first; the sticky accumulation as fallback."""
        combined = set(_served_profiles(self._record())) | self._known_profiles
        return sorted(combined) or None

    async def async_set_percentage(self, percentage: int) -> None:
        """POST ``{"mode": "speed", "value": <pct>}`` — manual PWM 0–100.

        0 is never POSTed — a stopped fan is a hardware hazard
        and the HA fan domain must not be able to disable cooling by
        accident; 0 routes to turn-off (= revert to the device default).
        """
        if percentage <= 0:
            await self.async_turn_off()
            return
        value = int(percentage)
        await self._async_command(
            "fan", {"mode": "speed", "value": value}, ("speed", value)
        )

    async def async_set_preset_mode(self, preset_mode: str) -> None:
        """POST ``{"mode": "profile", "value": <name>}`` — restart nvfancontrol."""
        await self._async_command(
            "fan", {"mode": "profile", "value": preset_mode}, ("profile", preset_mode)
        )

    async def _async_revert_default(self) -> None:
        """POST ``{"mode": "default"}`` — the agent resolves the device
        default profile (``FAN_DEFAULT_PROFILE`` in the nvfancontrol conf)
        and restores auto control. The 202 ack is the confirmation; the
        restored profile arrives with the next snapshot."""
        outcome = await self._async_fire("fan", {"mode": "default"})
        if outcome.ack is not None:
            self._last_action = {"status": "confirmed", "detail": None}
            self.async_write_ha_state()

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Revert to the device default profile — cooling continues.

        "Off" on this device means "hand control back to the device",
        never a 0% write.
        """
        await self._async_revert_default()

    async def async_turn_on(
        self,
        percentage: int | None = None,
        preset_mode: str | None = None,
        **kwargs: Any,
    ) -> None:
        """Resume operation — always safe, never a blind 100%.

        ``preset_mode``/``percentage`` arguments take their dedicated
        flows; bare "on" reverts to the device default, same as off.
        """
        if preset_mode is not None:
            await self.async_set_preset_mode(preset_mode)
        elif percentage is not None:
            await self.async_set_percentage(percentage)
        else:
            await self._async_revert_default()


def _flat_fan_records(
    fan_section: Mapping[str, Any] | None,
) -> list[FanRecord]:
    """DGX Spark flat fan records (``{"rpm": [...], "pwm": [...]}``)."""
    if not isinstance(fan_section, Mapping) or _controller_records(fan_section):
        return []
    return _fan_records(fan_section)


class SparkMonitorFan(JetsonEntity, FanEntity):
    """Read-only DGX Spark fan entity (EC owns the curve, no PWM control).

    No presets and no writable features: HA's fan domain still gives a native
    on/off state from the tach readings, and the derived speed percentage /
    RPM ride as attributes for dashboards, templates and automations.
    """

    _attr_supported_features = FanEntityFeature(0)
    _attr_icon = "mdi:fan"

    def __init__(
        self,
        coordinator: JetsonCoordinator,
        *,
        device_id: str,
        identity: Mapping[str, Any],
        suffix: str,
        name: str,
        index: int,
    ) -> None:
        """Bind one flat fan channel by index."""
        super().__init__(
            coordinator,
            device_id=device_id,
            identity=identity,
            suffix=suffix,
        )
        self._attr_name = name
        self._index = index

    def _record(self) -> FanRecord | None:
        data = self.coordinator.data
        fan_section = data.sections.get("fan") if data is not None else None
        records = _flat_fan_records(fan_section)
        if 0 <= self._index < len(records):
            return records[self._index]
        return None

    @property
    def available(self) -> bool:
        return self.coordinator.available and self._record() is not None

    @property
    def is_on(self) -> bool:
        record = self._record()
        return record is not None and record.rpm is not None and record.rpm > 0

    @property
    def percentage(self) -> int | None:
        record = self._record()
        if record is None or record.pwm_percent is None:
            return None
        return int(round(record.pwm_percent))

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        record = self._record()
        if record is None:
            return {}
        attributes: dict[str, Any] = {}
        if record.pwm_percent is not None:
            attributes["percentage"] = int(round(record.pwm_percent))
        if record.rpm is not None:
            attributes["rpm"] = record.rpm
        return attributes


def _spark_monitor_entities(
    ctx: PlatformContext, records: list[FanRecord]
) -> list[SparkMonitorFan]:
    """Build the read-only Spark fan entities from the flat fan records."""
    single = len(records) == 1
    return [
        SparkMonitorFan(
            ctx.coordinator,
            **ctx.entity_kwargs(
                suffix="fan" if single else f"fan_{i + 1}",
                name="fan" if single else f"fan {i + 1}",
                index=i,
            ),
        )
        for i in range(len(records))
    ]


def _add_control_fans(
    ctx: PlatformContext,
    panel: JetsonControlPanel,
    fan_section: Mapping[str, Any] | None,
) -> None:
    """Add the controllable fan entities for one snapshot's fan section."""
    controllers = _controller_records(fan_section)

    def build(suffix: str, controller: str | None, name: str) -> JetsonFan:
        return JetsonFan(
            ctx.coordinator,
            panel=panel,
            **ctx.entity_kwargs(suffix=suffix, controller=controller, name=name),
        )

    if len(controllers) == 1:
        (key,) = controllers
        entities = [build("fan", key, "fan")]
    elif controllers:
        entities = [build(f"fan_{key}", key, f"fan {key}") for key in controllers]
    else:  # settled empty fan section (no controller record): one generic entity
        entities = [build("fan", None, "fan")]
    ctx.add_entities(entities)


async def _build(ctx: PlatformContext) -> None:
    """Build the fan entities (capability-gated)."""
    caps = resolve_capabilities(ctx.runtime)
    if "fan" not in enabled_controls(caps, ctx.entry.options):
        # DGX Spark: EC-owned fans, no control — monitoring-only entities
        # from the flat tach/PWM lists (one per fan channel).
        if caps.get("family") != FAMILY_DGX_SPARK:
            async_purge_control_entities(
                ctx.hass,
                ctx.entry,
                ctx.device_id,
                "fan",
                prefixes=("fan",),
            )
            return
        if "fan" not in (caps.get("controls") or []):
            async_purge_control_entities(
                ctx.hass,
                ctx.entry,
                ctx.device_id,
                "fan",
                prefixes=("fan",),
            )
            return

        def _spark_records() -> list[FanRecord]:
            snapshot = ctx.coordinator.data
            section = snapshot.sections.get("fan") if snapshot is not None else None
            return _flat_fan_records(section)

        def _add_spark_when_ready() -> None:
            records = _spark_records()
            if records:
                ctx.add_entities(_spark_monitor_entities(ctx, records))

        # SSE setup can forward platforms before the first frame lands
        # (initial refresh may raise ConfigEntryNotReady): wait for the
        # first snapshot that carries the fan section, then add once.
        after_snapshot(ctx, lambda: bool(_spark_records()), _add_spark_when_ready)
        return
    panel = get_control_panel(ctx.hass, ctx.entry)

    def _control_fan_section() -> Mapping[str, Any] | None:
        snapshot = ctx.coordinator.data
        section = snapshot.sections.get("fan") if snapshot is not None else None
        return section if isinstance(section, Mapping) else None

    def _add_control_when_ready() -> None:
        section = _control_fan_section()
        if section is None:
            return
        _add_control_fans(ctx, panel, section)

    # Wait past a transient null/absent fan section; a settled mapping
    # (including an empty one) is conclusive and builds the entities now.
    after_snapshot(
        ctx, lambda: _control_fan_section() is not None, _add_control_when_ready
    )


async_setup_entry = device_platform("fan", _build)
