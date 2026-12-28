"""Global LiteLLM connection settings.

The LiteLLM proxy is deployment-wide infrastructure, not a per-device
property: ONE shared store per HA instance (host/port/key under domain
storage) that every config entry inherits by default. The per-entry option
``litellm_source`` selects which side the connection fields apply from:

- ``global`` (default) — the entry uses the SHARED store (host falls back
  to the entry's own host when the store carries none — the common
  single-device shape);
- ``device`` — the entry uses its OWN stored port/key (its stored
  fields), applied only when this mode is chosen.

MIGRATION (no silent behavior change): the first setup that finds an EMPTY
store and an entry with stored per-entry litellm values seeds the store
from those values — with the source defaulting to ``global`` the effective
config is unchanged, and the entry's values remain as device-overrides.

Editing the global fields from ANY entry's options flow writes the shared
store; the edited entry reloads through the house listener (siblings pick
the new config up on their next reload — no fan-out). The push-to-agent
path and the pricing poll both consume the resolved :class:`EffectiveLitellm`.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store
from homeassistant.util.hass_dict import HassKey

from .const import (
    CONF_LITELLM_ADMIN_KEY,
    CONF_LITELLM_PORT,
    CONF_LITELLM_SOURCE,
    DEFAULT_LITELLM_SOURCE,
    DOMAIN,
    LITELLM_SETTINGS_KEY,
    LITELLM_SOURCE_DEVICE,
    LITELLM_SOURCES,
    LITELLM_STORE_VERSION,
)

_LOGGER = logging.getLogger(__name__)

# The typed hass.data key holding the singleton (HassDict's typed overloads).
_SETTINGS: HassKey["LitellmSettings"] = HassKey("jolt_litellm_settings")


@dataclass(frozen=True, slots=True)
class EffectiveLitellm:
    """The resolved connection row for one entry.

    ``port`` ``None`` means "no override" — the pricing poll falls back to
    the detected record's port and the agent adds no extra scan target.
    """

    host: str
    port: int | None
    key: str
    source: str  # LITELLM_SOURCE_*


def _valid_port(value: Any) -> int | None:
    # The options form validates NumberSelector fields as FLOATS and JSON
    # storage keeps them — integral floats are valid ports, normalized.
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        try:
            number = float(value)
        except OverflowError:
            return None
        if 1 <= number <= 65535 and number.is_integer():
            return int(number)
    return None


def _valid_key(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def normalize_source(value: Any) -> str:
    """The stored source selector as a valid choice, else the default."""
    return (
        value
        if isinstance(value, str) and value in LITELLM_SOURCES
        else DEFAULT_LITELLM_SOURCE
    )


def resolve_litellm(
    *,
    source: Any,
    entry_host: str,
    entry_port: Any,
    entry_key: Any,
    store: Mapping[str, Any],
) -> EffectiveLitellm:
    """The effective connection row (pure — every input passed in).

    ``global`` reads the shared store (empty host ⇒ the entry's own host);
    ``device`` reads the entry's own port/key options. Garbage inputs degrade
    to the documented defaults — never raise.
    """
    chosen = normalize_source(source)
    if chosen == LITELLM_SOURCE_DEVICE:
        return EffectiveLitellm(
            host=entry_host,
            port=_valid_port(entry_port),
            key=_valid_key(entry_key),
            source=chosen,
        )
    host = store.get("host")
    host = host.strip() if isinstance(host, str) and host.strip() else ""
    return EffectiveLitellm(
        host=host or entry_host,
        port=_valid_port(store.get("port")),
        key=_valid_key(store.get("key")),
        source=chosen,
    )


class LitellmSettings:
    """The shared store — ONE instance per hass, held under ``hass.data``.

    The ``Store`` lazy-loads the stored dict; ``data`` is the live in-memory
    view (the options flow mutates it through :meth:`async_update`, which
    persists immediately). Every access degrades honestly: a storage
    failure logs a warning and keeps the empty dict — entry setup never
    blocks on it.
    """

    def __init__(self, hass: HomeAssistant) -> None:
        """Bind the store (no I/O yet — :meth:`async_load` owns that)."""
        self._store: Store[dict[str, Any]] = Store(
            hass, LITELLM_STORE_VERSION, f"{DOMAIN}.{LITELLM_SETTINGS_KEY}"
        )
        self._data: dict[str, Any] = {}
        self._loaded = False
        self._lock = asyncio.Lock()

    @classmethod
    def get(cls, hass: HomeAssistant) -> LitellmSettings:
        """The per-hass singleton (created on first use)."""
        instance = hass.data.get(_SETTINGS)
        if not isinstance(instance, cls):
            instance = cls(hass)
            hass.data[_SETTINGS] = instance
        return instance

    async def async_load(self) -> None:
        """Load the stored dict once (never raises)."""
        if self._loaded:
            return
        async with self._lock:
            if self._loaded:
                return
            try:
                stored = await self._store.async_load()
            except Exception as err:  # noqa: BLE001 — degrade, never block setup
                _LOGGER.warning("litellm global settings unavailable: %s", err)
                return
            if isinstance(stored, dict):
                self._data = stored
            self._loaded = True

    @property
    def data(self) -> Mapping[str, Any]:
        """The live global view (host/port/key)."""
        return self._data

    async def async_update(self, **fields: Any) -> None:
        """Merge fields into the store and persist (never raises)."""
        async with self._lock:
            await self._async_update_unlocked(**fields)

    async def _async_update_unlocked(self, **fields: Any) -> None:
        self._data.update(fields)
        try:
            await self._store.async_save(dict(self._data))
        except Exception as err:  # noqa: BLE001 — the memory view stays live
            _LOGGER.warning("litellm global settings save failed: %s", err)

    async def async_seed_from_entry(self, entry: ConfigEntry) -> None:
        """The migration: seed an EMPTY store from stored values.

        An entry whose options carry a litellm port/key becomes the seed of
        the shared store the first time any entry sets up against an empty
        store — the source defaulting to ``global`` keeps the effective
        config unchanged (no silent behavior change), and the entry's own
        values remain as its device-overrides.
        """
        async with self._lock:
            if self._data:
                return
            seed: dict[str, Any] = {}
            port = _valid_port(entry.options.get(CONF_LITELLM_PORT))
            if port is not None:
                seed["port"] = port
            key = _valid_key(entry.options.get(CONF_LITELLM_ADMIN_KEY))
            if key:
                seed["key"] = key
            if seed:
                await self._async_update_unlocked(**seed)


def effective_for_entry(
    entry: ConfigEntry, settings: LitellmSettings
) -> EffectiveLitellm:
    """Resolve this entry's connection row (options + shared store)."""
    return resolve_litellm(
        source=entry.options.get(CONF_LITELLM_SOURCE),
        entry_host=str(entry.data.get(CONF_HOST, "")),
        entry_port=entry.options.get(CONF_LITELLM_PORT),
        entry_key=entry.options.get(CONF_LITELLM_ADMIN_KEY),
        store=settings.data,
    )


__all__ = [
    "EffectiveLitellm",
    "LitellmSettings",
    "effective_for_entry",
    "normalize_source",
    "resolve_litellm",
]
