"""Select platform for the Jetson integration.

``select.<dev>_power_mode`` — nvpmodel power mode, gated on the ``nvpmodel``
control family. Options come from ``identity.nvpmodel.models`` (id + name);
amber modes (``requires_reboot``) are marked in the option label. Changing
the selection POSTs ``{"id": <mode id>}``; an amber answer surfaces
``reboot_required`` on the entity attribute and on the Ⓓ reboot-required
binary sensor (both fed from the last control response). The
served mode's ``id`` rides as the ``mode_id`` attribute (the nvpmodel
mirror sensor is gone; the select is the single mode surface).

``select.<dev>_gpu_clock`` — the GPU max-clock ceiling, gated on the
``gpu_clock`` control family plus a well-formed ``gpu_clock`` capabilities
dict (a degraded/absent advert never becomes an entity). Options are the
``presets_mhz`` ladder (ascending) plus a ``default`` reset; changing the
selection POSTs ``{"mhz": <step>|null}`` (null = restore the power-mode
default) and the ack's ``requested_mhz``/``applied_mhz``/``mechanism``
ride as attributes — plus ``mode_limited`` when the nvpmodel cap clamped
the realized step. The served ``stats.gpu_clock_mhz`` (int = applied
ceiling, null = at default) confirms the pending selection like every
control entity.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from homeassistant.components.select import SelectEntity

from .control import (
    JetsonControlEntity,
    JetsonControlPanel,
    NvpModelMode,
    PendingControl,
    async_purge_control_entities,
    control_family_enabled,
    enabled_controls,
    get_control_panel,
    gpu_clock_presets,
    nvpmodel_modes,
    resolve_capabilities,
)
from .coordinator import JetsonCoordinator
from .platform import PlatformContext, device_platform

# Entity updates read the entry coordinator's cache — no per-entity I/O,
# so the platform never throttles (Silver parallel-updates).
PARALLEL_UPDATES = 0

# Amber marking of a mode that demands a reboot.
AMBER_SUFFIX = " (requires reboot)"

# The default (reset) option of the gpu-clock ceiling: the POST maps it
# to ``{"mhz": null}`` (restore the power-mode default); the served
# ``gpu_clock_mhz`` null means the same.
DEFAULT_OPTION = "default"

#: The stats-section key serving the applied ceiling (int MHz, null = at default).
CLOCK_STAT_KEY = "gpu_clock_mhz"


def _mhz_option(mhz: int) -> str:
    """The option label of one ladder step (the frequency sensor's unit)."""
    return f"{mhz} MHz"


def mode_label(mode: NvpModelMode) -> str:
    """The select option label: mode name, amber-marked when it needs reboot."""
    return f"{mode.name}{AMBER_SUFFIX}" if mode.requires_reboot else mode.name


def _served_mode_name(snapshot_stats: Mapping[str, Any] | None) -> str | None:
    name = (snapshot_stats or {}).get("nvp model")
    return name if isinstance(name, str) and name else None


class NvpModelSelect(JetsonControlEntity, SelectEntity):
    """Power-mode select with optimistic-off + amber reboot surfacing."""

    _attr_translation_key = "power_mode"
    _attr_icon = "mdi:power-settings"

    def __init__(
        self,
        coordinator: JetsonCoordinator,
        *,
        panel: JetsonControlPanel,
        modes: list[NvpModelMode],
        device_id: str,
        identity: Mapping[str, Any],
        suffix: str,
    ) -> None:
        """Bind with the typed mode list from the capabilities."""
        super().__init__(
            coordinator,
            panel=panel,
            device_id=device_id,
            identity=identity,
            suffix=suffix,
        )
        self._by_label = {mode_label(mode): mode for mode in modes}
        self._by_name = {mode.name: mode for mode in modes}
        self._attr_options = [mode_label(mode) for mode in modes]

    def _served_target(self) -> str | None:
        data = self.coordinator.data
        return _served_mode_name(data.sections.get("stats") if data else None)

    def _current_mode(self) -> NvpModelMode | None:
        """The pending target's mode while unconfirmed, else the served one."""
        if self._pending is not None:
            return self._by_name.get(str(self._pending.target))
        name = self._served_target()
        return self._by_name.get(name) if name is not None else None

    @property
    def current_option(self) -> str | None:
        """Pending target while unconfirmed, else the served mode's label."""
        mode = self._current_mode()
        return mode_label(mode) if mode is not None else None

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """``mode_id`` + ``reboot_required`` from the last control response.

        The mode ``id`` rides here (the nvpmodel
        mirror sensor is gone — the select is the single mode surface).
        """
        mode = self._current_mode()
        attributes: dict[str, Any] = {
            "mode_id": mode.id if mode is not None else None,
            "reboot_required": self._panel.reboot_required,
        }
        base = super().extra_state_attributes
        if base:
            attributes.update(base)
        return attributes

    async def async_select_option(self, option: str) -> None:
        """POST ``{"id": <mode id>}``; the ack may demand a reboot (amber)."""
        mode = self._by_label.get(option)
        if mode is None:
            return  # the service validated the option against _attr_options
        outcome = await self._async_command("nvpmodel", {"id": mode.id}, mode.name)
        if outcome.ack is not None:
            self._panel.reboot_required = bool(outcome.ack.get("requires_reboot"))
            # Re-render: the attribute above reads the panel flag just set.
            self.async_write_ha_state()


class GpuClockSelect(JetsonControlEntity, SelectEntity):
    """GPU max-clock ceiling select: preset steps + the default reset.

    The ceiling trades marginal throughput for power (heat-governor
    benchmarks); the pending option rides the base class's optimistic flow —
    the next snapshot's served ``gpu_clock_mhz`` confirms it or the timeout
    reverts it.
    """

    _attr_translation_key = "gpu_clock"
    _attr_icon = "mdi:lock-clock"

    def __init__(
        self,
        coordinator: JetsonCoordinator,
        *,
        panel: JetsonControlPanel,
        presets_mhz: list[int],
        device_id: str,
        identity: Mapping[str, Any],
        suffix: str,
    ) -> None:
        """Bind the ascending capabilities presets plus the default option."""
        super().__init__(
            coordinator,
            panel=panel,
            device_id=device_id,
            identity=identity,
            suffix=suffix,
        )
        # Presets first (ascending as served), the default reset last.
        self._mhz_by_option = {
            **{_mhz_option(mhz): mhz for mhz in presets_mhz},
            DEFAULT_OPTION: None,
        }
        self._option_by_mhz = {mhz: _mhz_option(mhz) for mhz in presets_mhz}
        self._attr_options = list(self._mhz_by_option)
        self._ack: dict[str, Any] = {}

    def _served_target(self) -> str | None:
        """The option label of the served ceiling; ``None`` when unknown.

        The stats key absent (or serving garbage) is *unknown*, while a
        served ``null`` is the at-default state — the distinction keeps a
        pending default command from falsely confirming on a silent agent.
        """
        data = self.coordinator.data
        stats = data.sections.get("stats") if data else None
        if not isinstance(stats, Mapping) or CLOCK_STAT_KEY not in stats:
            return None
        value = stats.get(CLOCK_STAT_KEY)
        if value is None:
            return DEFAULT_OPTION
        if isinstance(value, bool) or not isinstance(value, int):
            return None
        return self._option_by_mhz.get(value)

    def _pending_confirmed(self, pending: PendingControl) -> bool:
        """Confirm against the ack's MHz or the raw served integer.

        A mode-limited clamp can realise a clock outside ``presets_mhz`` (no
        label mapping) and below the requested step: the served integer still
        matches the ack's ``applied_mhz``/``requested_mhz`` so the command
        confirms instead of reverting after the timeout.
        """
        data = self.coordinator.data
        stats = data.sections.get("stats") if data else None
        if not isinstance(stats, Mapping) or CLOCK_STAT_KEY not in stats:
            return False
        served = stats.get(CLOCK_STAT_KEY)
        target = str(pending.target)
        if target == DEFAULT_OPTION:
            return served is None
        if isinstance(served, bool) or not isinstance(served, int):
            return False
        requested = self._mhz_by_option.get(target)
        if requested is not None and served == requested:
            return True
        for candidate in (
            self._ack.get("requested_mhz"),
            self._ack.get("applied_mhz"),
        ):
            if (
                isinstance(candidate, int)
                and not isinstance(candidate, bool)
                and served == candidate
            ):
                return True
        return False

    @property
    def current_option(self) -> str | None:
        """Pending option while unconfirmed, else the served ceiling's label."""
        if self._pending is not None:
            return str(self._pending.target)
        return self._served_target()

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """``requested_mhz``/``applied_mhz``/``mechanism`` of the last ack
        (plus ``mode_limited`` when the ack carried the clamp flag)."""
        attributes: dict[str, Any] = dict(self._ack)
        base = super().extra_state_attributes
        if base:
            attributes.update(base)
        return attributes or None

    async def async_select_option(self, option: str) -> None:
        """POST ``{"mhz": <step>|null}``; null restores the power-mode default."""
        if option not in self._mhz_by_option:
            return  # the service validated the option against _attr_options
        outcome = await self._async_command(
            "gpu_clock", {"mhz": self._mhz_by_option[option]}, option
        )
        if outcome.ack is not None:
            self._ack = {
                "requested_mhz": outcome.ack.get("requested_mhz"),
                "applied_mhz": outcome.ack.get("applied_mhz"),
                "mechanism": outcome.ack.get("mechanism"),
            }
            # The clamp flag only rides the attributes when the ack carries it.
            if "mode_limited" in outcome.ack:
                self._ack["mode_limited"] = outcome.ack["mode_limited"]
            # Re-render: the attributes above read the ack just captured.
            self.async_write_ha_state()


async def _build(ctx: PlatformContext) -> None:
    """Build the selects (capability-gated)."""
    capabilities = resolve_capabilities(ctx.runtime)
    offered = enabled_controls(capabilities, ctx.entry.options)
    hidden = [
        suffix
        for suffix, family in (
            ("power_mode", "nvpmodel"),
            ("gpu_clock", "gpu_clock"),
        )
        if not control_family_enabled(ctx.entry.options, family)
    ]
    if hidden:
        async_purge_control_entities(
            ctx.hass, ctx.entry, ctx.device_id, "select", suffixes=hidden
        )
    panel = get_control_panel(ctx.hass, ctx.entry)
    entities: list[SelectEntity] = []

    if "nvpmodel" in offered:
        modes = nvpmodel_modes(capabilities)
        if modes:  # an empty/degraded advert never becomes an optionless select
            entities.append(
                NvpModelSelect(
                    ctx.coordinator,
                    panel=panel,
                    modes=modes,
                    **ctx.entity_kwargs(suffix="power_mode"),
                )
            )
    if "gpu_clock" in offered:
        parsed = gpu_clock_presets(capabilities)
        if parsed is not None:  # a degraded advert never becomes an entity
            presets, _default_mhz = parsed
            entities.append(
                GpuClockSelect(
                    ctx.coordinator,
                    panel=panel,
                    presets_mhz=presets,
                    **ctx.entity_kwargs(suffix="gpu_clock"),
                )
            )
    ctx.add_entities(entities)


async_setup_entry = device_platform("select", _build)
