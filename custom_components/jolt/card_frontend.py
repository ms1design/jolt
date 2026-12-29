"""Integration-served dashboard card bundle (bring-your-own frontend).

The Marketplace lists Jolt as an **integration** and installs only
``custom_components/jolt/``; the dashboard cards ride inside that folder
(``www/jolt-ha-card.js``) and are loaded by the integration itself, so no
separate dashboard/plugin listing or Lovelace resource entry is needed.

- ``async_setup`` registers the static directory once per process
  (``/jolt/jolt-ha-card.js``), cache headers off because the file name is
  fixed and the URL carries the content-version query.
- ``async_setup_entry`` adds the module to the frontend; the URL is removed
  only when the last loaded config entry unloads (HA keeps one URL set for
  all entries, per the Marketplace BYO-frontend contract).
"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Final

from homeassistant.components.frontend import add_extra_js_url, remove_extra_js_url
from homeassistant.components.http import StaticPathConfig
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.core import HomeAssistant, callback

from .const import DOMAIN
from .images import file_digest, manifest_version

_LOGGER = logging.getLogger(__name__)

STATIC_URL: Final = f"/{DOMAIN}"
STATIC_DIR: Final = Path(__file__).parent / "www"
CARD_FILENAME: Final = "jolt-ha-card.js"
_ROUTED_KEY: Final = f"{DOMAIN}_card_static_routed"
_CARD_URL_KEY: Final = f"{DOMAIN}_card_module_url"


def _card_script_url_sync() -> str | None:
    """Versioned card URL, or ``None`` when the bundle is absent (off-loop)."""
    card = STATIC_DIR / CARD_FILENAME
    if card.is_file():
        return (
            f"{STATIC_URL}/{CARD_FILENAME}?v={manifest_version()}-{file_digest(card)}"
        )
    return None


def card_script_url() -> str:
    """The versioned card module URL (content digest cache-busts updates)."""
    url = _card_script_url_sync()
    if url is not None:
        return url
    return f"{STATIC_URL}/{CARD_FILENAME}?v={manifest_version()}"


async def async_register_card_static(hass: HomeAssistant) -> None:
    """Serve the integration's ``www/`` folder (once per HA process)."""
    if hass.data.get(_ROUTED_KEY):
        return
    http = getattr(hass, "http", None)
    if http is None or not hasattr(http, "async_register_static_paths"):
        _LOGGER.debug("http component absent — card static path deferred")
        return
    if not await asyncio.to_thread(STATIC_DIR.is_dir):
        _LOGGER.info("card www directory absent — card static path not registered")
        return
    url = await asyncio.to_thread(_card_script_url_sync)
    await http.async_register_static_paths(
        [StaticPathConfig(STATIC_URL, str(STATIC_DIR), False)]
    )
    hass.data[_ROUTED_KEY] = True
    if url is not None:
        hass.data[_CARD_URL_KEY] = url
    _LOGGER.debug(
        "serving dashboard card at %s",
        url or f"{STATIC_URL}/{CARD_FILENAME}",
    )


@callback
def async_add_card_module(hass: HomeAssistant) -> None:
    """Load the card module on every page for a loaded entry.

    Skip when the static path could not be registered (missing www/ or
    http component) so the frontend never requests a 404 module URL.
    """
    url = hass.data.get(_CARD_URL_KEY)
    if not url or not hass.data.get(_ROUTED_KEY):
        _LOGGER.debug("card static path unavailable — module URL not added")
        return
    add_extra_js_url(hass, url)


@callback
def async_remove_card_module_if_last(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Remove the module URL only when no OTHER loaded entry remains."""
    url = hass.data.get(_CARD_URL_KEY)
    if not url or not hass.data.get(_ROUTED_KEY):
        return
    if any(
        other.state is ConfigEntryState.LOADED
        for other in hass.config_entries.async_entries(DOMAIN)
        if other.entry_id != entry.entry_id
    ):
        return
    remove_extra_js_url(hass, url)
