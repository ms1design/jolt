"""Button platform for the Jetson integration.

Four fire-and-forget actions, all capability-gated through the control
families (``drop_caches`` for the cache button, ``power`` for the rest):

- ``button.<dev>_drop_cache`` — POST drop_caches; last result + reclaimed
  KiB + the executing mechanism (``helper``) + the page-cache-only honesty
  note as attributes(S2 ladder).
- ``button.<dev>_restart`` / ``button.<dev>_shutdown`` — polkit ``reboot`` /
  ``poweroff``; the shutdown button goes unavailable while the host is down
  (coordinator availability) and revives on agent-up detection.
- ``button.<dev>_suspend`` Ⓓ — only offered when the family matrix offers
  ``suspend`` (the agent re-gates on the ``/sys/power/mem_sleep`` probe).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from homeassistant.components.button import ButtonDeviceClass, ButtonEntity

from .control import (
    JetsonControlEntity,
    JetsonControlPanel,
    async_purge_control_entities,
    control_family_enabled,
    enabled_controls,
    get_control_panel,
    resolve_capabilities,
)
from .coordinator import JetsonCoordinator
from .platform import PlatformContext, device_platform

# Entity updates read the entry coordinator's cache — no per-entity I/O,
# so the platform never throttles (Silver parallel-updates).
PARALLEL_UPDATES = 0


class JetsonButton(JetsonControlEntity, ButtonEntity):
    """Base of the control buttons: POSTs, error-surfaced, no pending state."""


class DropCacheButton(JetsonButton):
    """POST drop_caches; attributes carry the last result."""

    _attr_translation_key = "drop_cache"
    _attr_icon = "mdi:memory-arrow-down"

    def __init__(
        self,
        coordinator: JetsonCoordinator,
        *,
        panel: JetsonControlPanel,
        device_id: str,
        identity: Mapping[str, Any],
        suffix: str,
    ) -> None:
        """Bind the button."""
        super().__init__(
            coordinator,
            panel=panel,
            device_id=device_id,
            identity=identity,
            suffix=suffix,
        )
        self._result: dict[str, Any] = {}

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Reclaimed KiB + honesty note of the last run, plus the history."""
        attributes: dict[str, Any] = dict(self._result)
        base = super().extra_state_attributes
        if base:
            attributes.update(base)
        return attributes or None

    async def async_press(self) -> None:
        """POST drop_caches — reclaims clean page cache (agent-side ladder).

        The ack names the mechanism the agent used (``helper``: ``direct``
        root write or ``sudo`` helper) — surfaced verbatim.
        """
        outcome = await self._async_fire("drop_caches", {})
        if outcome.ack is not None:
            self._result = {
                "reclaimed_kib": outcome.ack.get("reclaimed_kib"),
                "helper": outcome.ack.get("helper"),
                "note": outcome.ack.get("note"),
            }
            self._last_action = {"status": "confirmed", "detail": None}
            self.async_write_ha_state()


class PowerButton(JetsonButton):
    """One polkit power action: ``reboot`` / ``poweroff`` / ``suspend``.

    ``icon`` is optional: the restart button
    rides ``ButtonDeviceClass.RESTART``, whose HA default icon already is
    the sensible ``mdi:restart``.
    """

    def __init__(
        self,
        coordinator: JetsonCoordinator,
        *,
        panel: JetsonControlPanel,
        action: str,
        name: str,
        device_class: ButtonDeviceClass | None = None,
        disabled_by_default: bool = False,
        icon: str | None = None,
        device_id: str,
        identity: Mapping[str, Any],
        suffix: str,
    ) -> None:
        """Bind the button with its power action and registry defaults."""
        super().__init__(
            coordinator,
            panel=panel,
            device_id=device_id,
            identity=identity,
            suffix=suffix,
        )
        self._action = action
        self._attr_name = name
        self._attr_device_class = device_class
        self._attr_icon = icon
        self._attr_entity_registry_enabled_default = not disabled_by_default

    async def async_press(self) -> None:
        """POST the power action; the agent prechecks polkit before acting."""
        outcome = await self._async_fire("power", {"action": self._action})
        if outcome.ack is not None:
            self._last_action = {"status": "confirmed", "detail": None}
            self.async_write_ha_state()


async def _build(ctx: PlatformContext) -> None:
    """Bind the entry's buttons (capability-gated)."""
    offered = enabled_controls(resolve_capabilities(ctx.runtime), ctx.entry.options)
    hidden = [
        suffix
        for suffix, family in (
            ("drop_cache", "drop_caches"),
            ("restart", "power"),
            ("shutdown", "power"),
            ("suspend", "suspend"),
        )
        if not control_family_enabled(ctx.entry.options, family)
    ]
    if hidden:
        async_purge_control_entities(
            ctx.hass, ctx.entry, ctx.device_id, "button", suffixes=hidden
        )
    panel = get_control_panel(ctx.hass, ctx.entry)
    entities: list[JetsonButton] = []

    if "drop_caches" in offered:
        entities.append(
            DropCacheButton(
                ctx.coordinator,
                panel=panel,
                **ctx.entity_kwargs(suffix="drop_cache"),
            )
        )
    if "power" in offered:
        entities.append(
            PowerButton(
                ctx.coordinator,
                panel=panel,
                action="reboot",
                name="restart",
                device_class=ButtonDeviceClass.RESTART,
                **ctx.entity_kwargs(suffix="restart"),
            )
        )
        entities.append(
            PowerButton(
                ctx.coordinator,
                panel=panel,
                action="poweroff",
                name="shutdown",
                icon="mdi:power",
                **ctx.entity_kwargs(suffix="shutdown"),
            )
        )
    if "suspend" in offered:
        entities.append(
            PowerButton(
                ctx.coordinator,
                panel=panel,
                action="suspend",
                name="suspend",
                disabled_by_default=True,
                icon="mdi:power-sleep",
                **ctx.entity_kwargs(suffix="suspend"),
            )
        )
    ctx.add_entities(entities)
    # The confirmed cluster's control trio lives on the owner platform of
    # the group — same registry-sync pattern as the sensor/binary sides.
    from .cluster import ClusterEntitySync, ClusterHub  # local: mirrors sensor.py

    cluster_sync = ClusterEntitySync(
        ctx.hass,
        ClusterHub.get(ctx.hass),
        ctx.entry,
        kind="button",
        add_entities=ctx.add_entities,
    )
    cluster_sync.subscribe()
    ctx.entry.async_on_unload(cluster_sync.disable)


async_setup_entry = device_platform("button", _build)
