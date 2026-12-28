"""S2 drop_caches ladder contract tests (integration side).

The agent's drop_caches ladder (client/jolt_agent/control.py
``DropCachesRunner``) answers with ``helper`` ("direct" | "sudo") on the 202
ack, or a typed 503 ``drop_caches_unavailable`` problem+json when no
mechanism exists. This file pins the two HA-side contract extensions:

- ``button.<dev>_drop_cache`` surfaces ``helper`` verbatim alongside
  ``reclaimed_kib``/``note``;
- the typed 503 lands in the standard error surface (``last_action`` detail
  carrying the agent's problem+json message) with the repair-once issue.

Harness helpers are imported from the control-entity test module (no edits there).
"""

from __future__ import annotations

from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir
from pytest_homeassistant.test_util.aiohttp import (
    AiohttpClientMocker,
)

from custom_components.jolt.const import DOMAIN
from tests.helpers import DEVICE_ID
from tests.test_control_entities import _ack, _setup_orin, control_posts, mock_control
from tests.test_entities import _entity_id

UNAVAILABLE_MESSAGE = (
    "drop_caches unavailable: direct root write to /proc/sys/vm/drop_caches "
    "failed (Read-only file system); sudo is not installed — run the agent as "
    "root, or install via client/install.sh"
)


async def test_drop_cache_button_surfaces_helper_attribute(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """The 202 ack's ``helper`` rides onto the button attributes verbatim."""
    entry = await _setup_orin(hass, aioclient_mock)
    mock_control(
        aioclient_mock,
        "drop_caches",
        json=_ack(
            "drop_caches",
            reclaimed_kib=4096,
            helper="direct",
            note="clean page cache only",
        ),
    )
    await hass.services.async_call(
        "button",
        "press",
        {"entity_id": _entity_id(hass, entry, "drop_cache")},
        blocking=True,
    )

    assert control_posts(aioclient_mock, "drop_caches") == [{}]
    drop = hass.states.get(_entity_id(hass, entry, "drop_cache"))
    assert drop is not None
    assert drop.attributes["helper"] == "direct"
    assert drop.attributes["reclaimed_kib"] == 4096
    assert drop.attributes["note"] == "clean page cache only"
    assert drop.attributes["last_action"]["status"] == "confirmed"


async def test_drop_cache_typed_unavailable_lands_in_the_error_surface(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """503 drop_caches_unavailable: the problem+json message is the error detail."""
    entry = await _setup_orin(hass, aioclient_mock)
    body: dict[str, Any] = {
        "code": "drop_caches_unavailable",
        "message": UNAVAILABLE_MESSAGE,
        "retryable": False,
    }
    mock_control(aioclient_mock, "drop_caches", status=503, json=body)
    await hass.services.async_call(
        "button",
        "press",
        {"entity_id": _entity_id(hass, entry, "drop_cache")},
        blocking=True,
    )

    drop = hass.states.get(_entity_id(hass, entry, "drop_cache"))
    assert drop is not None
    detail = drop.attributes["last_action"]
    assert detail["status"] == "error"
    assert "503" in detail["detail"]
    assert "drop_caches_unavailable" in detail["detail"]
    assert "install" in detail["detail"]  # the actionable hint survives

    issue = ir.async_get(hass).async_get_issue(DOMAIN, f"control_failed_{DEVICE_ID}")
    assert issue is not None and issue.translation_key == "control_failed"
