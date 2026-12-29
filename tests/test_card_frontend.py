"""Integration-served dashboard card bundle (BYO-frontend) tests.

The Marketplace lists Jolt as one integration; the card is embedded under
``custom_components/jolt/www/`` and served/loaded by the integration itself.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from homeassistant.components import http as http_component
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component

from custom_components.jolt import async_setup
from custom_components.jolt import card_frontend as card_frontend_module
from custom_components.jolt.card_frontend import (
    CARD_FILENAME,
    STATIC_DIR,
    STATIC_URL,
    async_add_card_module,
    async_remove_card_module_if_last,
    card_script_url,
)


def test_card_script_url_is_versioned_by_content_digest() -> None:
    """The URL carries manifest version + file digest (cache-busting)."""
    card = STATIC_DIR / CARD_FILENAME
    assert card.is_file()
    url = card_script_url()
    assert url.startswith(f"{STATIC_URL}/{CARD_FILENAME}?v=")
    assert url.endswith(f"-{card_frontend_module.file_digest(card)}")


async def test_async_setup_serves_card_bundle(
    hass: HomeAssistant, hass_client_no_auth: Any
) -> None:
    """``/jolt/jolt-ha-card.js`` serves the committed integration bundle."""
    assert await async_setup_component(hass, http_component.DOMAIN, {})
    assert await async_setup(hass, {}) is True
    client = await hass_client_no_auth()
    resp = await client.get(f"{STATIC_URL}/{CARD_FILENAME}")
    assert resp.status == 200
    assert (await resp.read()) == (STATIC_DIR / CARD_FILENAME).read_bytes()


def test_add_and_remove_card_module_last_entry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The module URL is added per entry and removed only after the last."""
    added: list[str] = []
    removed: list[str] = []
    monkeypatch.setattr(
        card_frontend_module, "add_extra_js_url", lambda hass, url: added.append(url)
    )
    monkeypatch.setattr(
        card_frontend_module,
        "remove_extra_js_url",
        lambda hass, url: removed.append(url),
    )
    entries = [
        SimpleNamespace(entry_id="a", state=ConfigEntryState.LOADED),
        SimpleNamespace(entry_id="b", state=ConfigEntryState.LOADED),
    ]
    hass = SimpleNamespace(
        config_entries=SimpleNamespace(async_entries=lambda domain: entries),
        data={
            card_frontend_module._ROUTED_KEY: True,
            card_frontend_module._CARD_URL_KEY: card_script_url(),
        },
    )
    entry_a = SimpleNamespace(entry_id="a")
    async_add_card_module(hass)  # type: ignore[arg-type]
    assert added == [card_script_url()]

    async_remove_card_module_if_last(hass, entry_a)  # type: ignore[arg-type]
    assert removed == []  # entry b is still loaded

    entries[:] = [SimpleNamespace(entry_id="b", state=ConfigEntryState.LOADED)]
    entry_b = SimpleNamespace(entry_id="b")
    async_remove_card_module_if_last(hass, entry_b)  # type: ignore[arg-type]
    assert removed == [card_script_url()]


def test_add_card_module_skips_when_static_path_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No static route registered → never inject a 404 module URL."""
    added: list[str] = []
    monkeypatch.setattr(
        card_frontend_module, "add_extra_js_url", lambda hass, url: added.append(url)
    )
    hass = SimpleNamespace(data={})
    async_add_card_module(hass)  # type: ignore[arg-type]
    assert added == []
