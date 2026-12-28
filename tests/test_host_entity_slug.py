"""Hostname-prefixed entity-id regression: the same-model fleet.

The device name is the PRODUCT (module) — two identical boards collide on the
device-derived slug. The integration must suggest hostname-prefixed entity ids
instead (``host_prefixed_add``), so the second Orin never degrades to ``_2``.
"""

from __future__ import annotations

from copy import deepcopy
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from tests.test_entities import (
    IDENTITY_PAYLOAD,
    _setup_entry,  # noqa: F401
)

_HOST = "agx-orin-lab"


def _identity_with_host() -> dict[str, Any]:
    payload = deepcopy(IDENTITY_PAYLOAD)
    payload["hostname"] = _HOST
    return payload


async def test_host_slug_prefixed_entity_ids(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    entry = await _setup_entry(
        hass, aioclient_mock, identity_payload=_identity_with_host()
    )
    ent_reg = er.async_get(hass)
    reg = er.async_entries_for_config_entry(ent_reg, entry.entry_id)
    assert reg, "no entities registered"
    slugs = {r.entity_id for r in reg}
    host_slugs = [e for e in slugs if f"{_HOST.replace('-', '_')}" in e]
    assert host_slugs, f"no hostname-prefixed entity ids; got: {sorted(slugs)[:8]}"
