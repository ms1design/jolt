"""Switch platform for the Jetson integration.

Two switches, both gated on the ``jetson_clocks`` control family:

- ``switch.<dev>_jetson_clocks`` — jetson_clocks on/off; optimistic-off
  pattern (command → pending → confirmed on the next snapshot).
- ``switch.<dev>_jetson_clocks_on_boot`` — the boot-persist flag the agent
  writes (survives reboot, jtop config); applies ~60 s after
  up-time, surfaced as the ``applies_after_s`` attribute. Platform setup
  starts Unknown and schedules a background read of the agent's persisted
  flag (``GET /api/v1/control/jetson_clocks``); older agents without that
  route leave the switch Unknown. Commands refresh it from the 202 ack.
  Default-enabled (the persist switch must be visible).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Mapping
from typing import Any

import aiohttp
from homeassistant.components.switch import SwitchEntity
from homeassistant.core import callback

from . import JetsonRuntimeData
from .api import AgentAuthError, AgentHttpError, AgentPayloadError, JetsonApi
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

_LOGGER = logging.getLogger(__name__)

# Entity updates read the entry coordinator's cache — no per-entity I/O,
# so the platform never throttles (Silver parallel-updates).
PARALLEL_UPDATES = 0

# jtop's ``CONFIG_DEFAULT_DELAY`` — the boot flag applies 60 s after up-time
# ; documented on the entity.
JC_BOOT_APPLIES_AFTER_S = 60

# Retry backoff cap, in coordinator ticks, for boot-flag fetches that keep
# failing (e.g. an old agent without the control-state route).
_MAX_BOOT_FLAG_RETRY_SKIP_TICKS = 60


def stats_flag(section: Mapping[str, Any] | None, key: str) -> bool | None:
    """Boolean passthrough flag from the stats section (``"ON"``/``"OFF"``).

    Only the two documented tokens parse; anything else (``"unknown"``,
    ``"error"``, an empty string) is *unknown* (``None``) so callers can
    refuse rather than guess.
    """
    raw = (section or {}).get(key)
    if not isinstance(raw, str):
        return None
    normalized = raw.strip().lower()
    if normalized == "on":
        return True
    if normalized == "off":
        return False
    return None


class JetsonClocksSwitch(JetsonControlEntity, SwitchEntity):
    """``jetson_clocks`` on/off with snapshot confirmation.

    The entity id stays ``switch.<dev>_jetson_clocks`` (name-derived);
    the unique-id suffix carries ``_switch`` because the F2 telemetry layer
    already owns the bare ``jetson_clocks`` suffix for its sensor.
    """

    _attr_translation_key = "jetson_clocks"
    _attr_icon = "mdi:clock-fast"

    def _served_target(self) -> bool | None:
        data = self.coordinator.data
        return stats_flag(data.sections.get("stats") if data else None, "jetson_clocks")

    @property
    def is_on(self) -> bool | None:
        """Pending target while unconfirmed, else the served stats flag."""
        if self._pending is not None:
            return bool(self._pending.target)
        return self._served_target()

    async def async_turn_on(self, **kwargs: Any) -> None:
        """POST ``{enabled: true}`` — agent stores the baseline once, then maxes."""
        await self._async_command("jetson_clocks", {"enabled": True}, True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """POST ``{enabled: false}`` — the agent restores the stored baseline."""
        await self._async_command("jetson_clocks", {"enabled": False}, False)


class JetsonClocksOnBootSwitch(JetsonControlEntity, SwitchEntity):
    """Boot-persist flag; state = the agent's persisted flag (item 4).

    Platform setup starts Unknown; a background read of
    ``GET /api/v1/control/jetson_clocks`` seeds the flag without blocking
    setup. An agent that pre-dates the route (404) — or any fetch failure —
    leaves the state Unknown until a later retry; the 202 ack of a command
    refreshes it either way and settles the fetch listener.

    Default-enabled (the persist-across-reboot switch must be visible).
    Registries created while the default was still
    disabled are healed by the setup-time migration
    (:meth:`_SensorSync._migrate_legacy_entries` clears
    ``disabled_by=integration`` on the ``-jetson_clocks_on_boot`` unique-id;
    a user-disabled switch stays untouched).

    The POST must carry the *current* ``enabled`` state too (the agent always
    applies it); an unknown current state refuses the command instead of
    guessing — a wrong guess would flip jetson_clocks itself.
    """

    _attr_translation_key = "jetson_clocks_on_boot"
    _attr_icon = "mdi:lock-clock"

    def __init__(
        self,
        coordinator: JetsonCoordinator,
        *,
        panel: JetsonControlPanel,
        device_id: str,
        identity: Mapping[str, Any],
        suffix: str,
        capabilities: Mapping[str, Any],
        boot_flag: bool | None = None,
    ) -> None:
        """Bind with the resolved capabilities (jc state fallback)."""
        super().__init__(
            coordinator,
            panel=panel,
            device_id=device_id,
            identity=identity,
            suffix=suffix,
        )
        self._capabilities = capabilities
        self._boot_flag = boot_flag
        self._boot_flag_listeners: list[Callable[[], None]] = []

    @property
    def is_on(self) -> bool | None:
        """The seeded/persisted boot flag; Unknown until the agent answers."""
        return self._boot_flag

    def async_add_boot_flag_listener(self, listener: Callable[[], None]) -> None:
        """Run ``listener`` once the boot flag becomes known."""
        if self._boot_flag is not None:
            listener()
            return
        self._boot_flag_listeners.append(listener)

    def _set_boot_flag(self, flag: bool, *, overwrite: bool) -> None:
        if not overwrite and self._boot_flag is not None:
            return
        self._boot_flag = flag
        listeners, self._boot_flag_listeners = self._boot_flag_listeners, []
        for listener in listeners:
            listener()
        if self.hass is not None:
            self.async_write_ha_state()

    def async_seed_boot_flag(self, flag: bool) -> None:
        """Seed the flag while unknown; later command acks stay authoritative."""
        self._set_boot_flag(flag, overwrite=False)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """``applies_after_s`` window, plus the command history."""
        attributes: dict[str, Any] = {"applies_after_s": JC_BOOT_APPLIES_AFTER_S}
        base = super().extra_state_attributes
        if base:
            attributes.update(base)
        return attributes

    def _served_target(self) -> bool | None:
        data = self.coordinator.data
        return stats_flag(data.sections.get("stats") if data else None, "jetson_clocks")

    def _current_jc_enabled(self) -> bool | None:
        """Current jetson_clocks state: stats first, capabilities fallback.

        A stats section that *carries* the key but serves an unrecognized
        token (``"unknown"``/``"error"``) is refused rather than falling back
        to the startup capability bool — guessing could disable an active
        lock. The capability fallback only covers a section/key absent.
        """
        data = self.coordinator.data
        stats = data.sections.get("stats") if data else None
        if isinstance(stats, Mapping) and "jetson_clocks" in stats:
            return stats_flag(stats, "jetson_clocks")
        flag = self._capabilities.get("jetson_clocks")
        return flag if isinstance(flag, bool) else None

    async def async_turn_on(self, **kwargs: Any) -> None:
        """POST ``{enabled: <current>, boot: true}`` — persist at next boot."""
        await self._async_set_boot(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """POST ``{enabled: <current>, boot: false}`` — drop the boot flag."""
        await self._async_set_boot(False)

    async def _async_set_boot(self, boot: bool) -> None:
        current = self._current_jc_enabled()
        if current is None:
            self._last_action = {
                "status": "error",
                "detail": (
                    "jetson_clocks state unknown — refusing to toggle the boot flag"
                ),
            }
            self.async_write_ha_state()
            return
        outcome = await self._async_fire(
            "jetson_clocks", {"enabled": current, "boot": boot}
        )
        if outcome.ack is not None:
            self._last_action = {"status": "confirmed", "detail": None}
            self._set_boot_flag(bool(outcome.ack.get("boot", boot)), overwrite=True)


async def _async_fetch_boot_flag(runtime: JetsonRuntimeData) -> bool | None:
    """The agent's persisted jetson_clocks boot flag.

    ``None`` — the switch stays Unknown — on ANY failure: an agent that
    pre-dates the control-state route answers 404, and a fetch error never
    blocks setup (the command ack refreshes the state later regardless).
    """
    api = JetsonApi(
        session=runtime.session,
        host=runtime.host,
        port=runtime.port,
        token=runtime.token,
        timeout=runtime.request_timeout,
    )
    try:
        payload = await api.get_control_state("jetson_clocks")
    except (
        AgentAuthError,
        AgentHttpError,
        AgentPayloadError,
        TimeoutError,
        OSError,
        aiohttp.ClientError,
    ):
        return None
    boot = payload.get("boot") if isinstance(payload, Mapping) else None
    return boot if isinstance(boot, bool) else None


def _schedule_boot_flag_refresh(
    ctx: PlatformContext, entity: JetsonClocksOnBootSwitch
) -> None:
    """Fetch the persisted boot flag off the setup path.

    Platform forwarding never waits on the agent: the switch starts Unknown
    and an entry-scoped task fetches the flag in the background. A failed or
    offline attempt is retried on subsequent coordinator updates with a
    bounded exponential tick backoff until the flag becomes known; a command
    ack settles the flag and detaches the coordinator listener immediately.
    """
    task: dict[str, asyncio.Task[None] | None] = {"current": None}
    unsub: Callable[[], None] | None = None
    failures = 0
    skip_ticks = 0

    def _detach() -> None:
        nonlocal unsub
        if unsub is not None:
            remove, unsub = unsub, None
            remove()

    def _cancel() -> None:
        _detach()
        current = task["current"]
        if current is not None and not current.done():
            current.cancel()

    async def _fetch() -> None:
        nonlocal failures, skip_ticks
        flag: bool | None
        try:
            flag = await _async_fetch_boot_flag(ctx.runtime)
        except Exception as err:  # noqa: BLE001 — background refresh must not die
            _LOGGER.debug("boot flag refresh failed: %s", err)
            flag = None
        if flag is not None:
            entity.async_seed_boot_flag(flag)
            _detach()
            return
        failures += 1
        skip_ticks = (
            0
            if failures == 1
            else min(1 << (failures - 2), _MAX_BOOT_FLAG_RETRY_SKIP_TICKS)
        )

    def _schedule() -> None:
        current = task["current"]
        if current is not None and not current.done():
            return
        task["current"] = ctx.entry.async_create_task(
            ctx.hass, _fetch(), "jolt boot flag refresh"
        )

    @callback
    def _on_coordinator_update() -> None:
        nonlocal skip_ticks
        if entity.is_on is not None:
            _detach()
            return
        if skip_ticks > 0:
            skip_ticks -= 1
            return
        _schedule()

    ctx.entry.async_on_unload(_cancel)
    entity.async_add_boot_flag_listener(_detach)
    if entity.is_on is not None:
        return
    unsub = ctx.coordinator.async_add_sample_listener(_on_coordinator_update)
    _schedule()


async def _build(ctx: PlatformContext) -> None:
    """Build the JetsonClocks switches (capability-gated)."""
    capabilities = resolve_capabilities(ctx.runtime)
    if "jetson_clocks" not in enabled_controls(capabilities, ctx.entry.options):
        if not control_family_enabled(ctx.entry.options, "jetson_clocks"):
            async_purge_control_entities(
                ctx.hass,
                ctx.entry,
                ctx.device_id,
                "switch",
                suffixes=("jetson_clocks_switch", "jetson_clocks_on_boot"),
            )
        return
    panel = get_control_panel(ctx.hass, ctx.entry)
    boot_switch = JetsonClocksOnBootSwitch(
        ctx.coordinator,
        panel=panel,
        capabilities=capabilities,
        **ctx.entity_kwargs(suffix="jetson_clocks_on_boot"),
    )
    ctx.add_entities(
        [
            JetsonClocksSwitch(
                ctx.coordinator,
                panel=panel,
                **ctx.entity_kwargs(suffix="jetson_clocks_switch"),
            ),
            boot_switch,
        ]
    )
    _schedule_boot_flag_refresh(ctx, boot_switch)


async_setup_entry = device_platform("switch", _build)
