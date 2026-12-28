"""Shared registration path for the device platforms.

Every device platform used to repeat the same ``async_setup_entry``
prologue — fetch the entry runtime, wrap the add-callback in the hostname
prefixing scheme (``host_prefixed_add``), then thread ``device_id`` /
``identity`` into every entity constructor by hand.
This module is that shape, once: a platform binds

    async_setup_entry = device_platform("button", _build)

and implements only its entity set in ``_build``. The builder receives a
:class:`PlatformContext` — the entry, its runtime and the wrapped
add-callback — whose :meth:`PlatformContext.entity_kwargs` supplies the
common ``JetsonEntity`` constructor keywords, so the per-entry constants are
threaded exactly once.

Deliberately NOT unified here:

- ``sensor.py`` keeps its own ``async_setup_entry`` (migration machinery +
  the cluster-sensor family ride the same body; it moves once its current
  rework lands).
- The cluster registration parallel
  (:class:`~custom_components.jolt.cluster.ClusterEntitySync`) is wired by
  the builders exactly as before — cluster membership is reactive registry
  surgery driven by hub state, not one-shot construction, so it stays
  outside the generic path.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Coroutine
from dataclasses import dataclass
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import JetsonRuntimeData, get_runtime_data
from .coordinator import JetsonCoordinator
from .entity import host_prefixed_add

#: A platform builder: receives the bound context and performs the setup —
#: constructing entities, adding them through ``ctx.add_entities`` (at the
#: point in the sequence the platform needs — some wires must be in place
#: around the add), and registering the unload subscriptions.
EntityBuilder = Callable[["PlatformContext"], Awaitable[None]]

#: The module-level symbol the HA entity loader resolves per platform.
SetupEntry = Callable[
    [HomeAssistant, ConfigEntry, AddEntitiesCallback],
    Coroutine[Any, Any, None],
]


@dataclass(frozen=True, slots=True)
class PlatformContext:
    """The per-entry wiring a device platform builder needs.

    ``add_entities`` is the caller's callback already wrapped by
    :func:`host_prefixed_add` — the hostname-prefixed entity-id scheme
    applies to every entity added through it, syncs included.
    """

    hass: HomeAssistant
    entry: ConfigEntry
    runtime: JetsonRuntimeData
    add_entities: AddEntitiesCallback

    @property
    def coordinator(self) -> JetsonCoordinator:
        """The entry's data coordinator."""
        return self.runtime.coordinator

    @property
    def device_id(self) -> str:
        """The resolved device id (unique-id prefix, device registry)."""
        return self.runtime.device_id

    @property
    def identity(self) -> dict[str, Any]:
        """The entry's live identity mapping (fetched at setup, refreshed in place)."""
        return self.runtime.identity

    def entity_kwargs(self, **extra: Any) -> dict[str, Any]:
        """The common ``JetsonEntity`` constructor keywords.

        ``device_id`` and ``identity`` plus any entity-specific ``extra``;
        spread it into the constructor after the positional coordinator.
        ``extra`` keys ride OVER the base ones, so a platform may override a
        constant for one entity.
        """
        return {
            "device_id": self.device_id,
            "identity": self.identity,
            **extra,
        }


def after_snapshot(
    ctx: PlatformContext,
    predicate: Callable[[], bool],
    action: Callable[[], None],
) -> None:
    """Run ``action`` once on the first snapshot satisfying ``predicate``.

    If the predicate already holds, run immediately without subscribing;
    otherwise install a one-shot coordinator listener removed on match or
    entry unload (idempotent removal — safe with HA's listener bookkeeping).
    """
    if predicate():
        action()
        return
    unsub: Callable[[], None] | None = None

    def _unsub_once() -> None:
        nonlocal unsub
        if unsub is not None:
            remove, unsub = unsub, None
            remove()

    @callback
    def _check() -> None:
        if not predicate():
            return
        _unsub_once()
        action()

    unsub = ctx.coordinator.async_add_listener(_check)
    ctx.entry.async_on_unload(_unsub_once)
    _check()


def device_platform(domain: str, build: EntityBuilder) -> SetupEntry:
    """Compose the generic ``async_setup_entry`` for one device platform.

    ``domain`` is the HA platform name (the ``host_prefixed_add`` key);
    ``build`` is the platform's entity set (see :data:`EntityBuilder`).
    """

    async def async_setup_entry(
        hass: HomeAssistant,
        entry: ConfigEntry,
        async_add_entities: AddEntitiesCallback,
    ) -> None:
        """Bind the context and hand it to the platform builder."""
        runtime = get_runtime_data(entry)
        await build(
            PlatformContext(
                hass=hass,
                entry=entry,
                runtime=runtime,
                add_entities=host_prefixed_add(domain, runtime, async_add_entities),
            )
        )

    return async_setup_entry
