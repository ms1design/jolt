"""Coordinator failure taxonomy at entity level.

- 401 → reauth hook → entities hold inside the 3×interval window →
  unavailable past it → automatic recovery on the next good snapshot;
- the availability timeline driven by ``async_fire_time_changed`` (the
  scheduled poll timer rides the clock advance — no manual refresh);
- options-noop: an options change with no effective effect still reloads
  the entry cleanly and the entity registry stays stable.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import timedelta
from typing import Any
from unittest.mock import AsyncMock, patch

from freezegun.api import FrozenDateTimeFactory
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_HOST, CONF_PORT, CONF_TOKEN
from homeassistant.core import HomeAssistant
from homeassistant.util.dt import utcnow
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
)
from pytest_homeassistant.test_util.aiohttp import (
    AiohttpClientMocker,
)

from custom_components.jolt import JetsonApi, _metrics_feed, get_runtime_data
from custom_components.jolt.api import AgentHttpError
from custom_components.jolt.const import (
    CONF_DEVICE_ID,
    CONF_MODE,
    DOMAIN,
    IDENTITY_ENDPOINT,
    MODE_POLL,
)
from custom_components.jolt.transport import parse_status_payload
from custom_components.jolt.transport_poll import PollTransport
from tests.helpers import DEVICE_ID, HOST, PORT, STATUS_URL, TOKEN, agent_url
from tests.test_entities import (
    IDENTITY_PAYLOAD,
    _registry_entries,
    full_jtop_status_payload,
)

# Poll floor interval: the availability window is 3×2 = 6 s.
OPTIONS: dict[str, Any] = {CONF_MODE: MODE_POLL, "interval": 2}


async def _setup(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
) -> MockConfigEntry:
    """Set up one poll-mode entry; status served from the golden payload."""
    aioclient_mock.get(agent_url(IDENTITY_ENDPOINT), json=IDENTITY_PAYLOAD)
    aioclient_mock.get(STATUS_URL, json=full_jtop_status_payload())
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_HOST: HOST,
            CONF_PORT: PORT,
            CONF_TOKEN: TOKEN,
            CONF_DEVICE_ID: DEVICE_ID,
        },
        unique_id=DEVICE_ID,
        title="Jetson failure",
        options=dict(OPTIONS),
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    return entry


def _state(hass: HomeAssistant, entry: MockConfigEntry, suffix: str):
    """The state of ``<device_id>-<suffix>`` (None until registered)."""
    reg = _registry_entries(hass, entry).get(f"{DEVICE_ID}-{suffix}")
    if reg is None or reg.entity_id is None:
        return None
    return hass.states.get(reg.entity_id)


def _connected(hass: HomeAssistant, entry: MockConfigEntry):
    state = _state(hass, entry, "agent_connected")
    assert state is not None
    return state


async def test_401_reauth_flips_entities_unavailable_and_recovers(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
) -> None:
    """The failure taxonomy end-to-end at entity level.

    One failed poll must NOT darken every sensor: entities hold
    inside the 3×interval window; the reauth hook fires once per episode;
    recovery is automatic on the next good snapshot.
    """
    with patch(
        "custom_components.jolt.async_trigger_reauth", new_callable=AsyncMock
    ) as reauth:
        entry = await _setup(hass, aioclient_mock)
        coordinator = get_runtime_data(entry).coordinator
        assert coordinator.available
        assert _state(hass, entry, "cpu_utilization").state == "8.0"

        # The agent starts rejecting the token: reauth once, entities hold.
        aioclient_mock.clear_requests()
        aioclient_mock.get(STATUS_URL, status=401)
        await coordinator.async_refresh()
        assert reauth.await_count == 1
        assert coordinator.available
        assert _state(hass, entry, "cpu_utilization").state == "8.0"

        # Past 3×interval with no success: entities unavailable, off.
        freezer.tick(7)
        await coordinator.async_refresh()
        assert not coordinator.available
        assert _state(hass, entry, "cpu_utilization").state == "unavailable"
        assert _connected(hass, entry).state == "off"
        assert reauth.await_count == 1  # deduped within the open episode

        # Recovery is automatic on the next good snapshot.
        aioclient_mock.clear_requests()
        aioclient_mock.get(STATUS_URL, json=full_jtop_status_payload())
        await coordinator.async_refresh()
        await hass.async_block_till_done()
        assert coordinator.available
        assert _state(hass, entry, "cpu_utilization").state == "8.0"
        assert _connected(hass, entry).state == "on"


async def test_availability_timeline_via_time_advance(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
) -> None:
    """The scheduled poll rides the clock: 3×interval ⇒ unavailable.

    No manual refresh — ``async_fire_time_changed`` fires the coordinator's
    due refresh timer, the failing poll lands, and the availability flip
    propagates to the entities through the listener nudge.
    """
    entry = await _setup(hass, aioclient_mock)  # window: 3×2 s = 6 s
    coordinator = get_runtime_data(entry).coordinator
    assert coordinator.available

    aioclient_mock.clear_requests()
    aioclient_mock.get(STATUS_URL, status=503)

    freezer.tick(7)  # past the window …
    async_fire_time_changed(hass, utcnow() + timedelta(seconds=3))
    await hass.async_block_till_done()  # … the due timer runs the failing poll

    assert not coordinator.available
    assert _state(hass, entry, "cpu_utilization").state == "unavailable"
    assert _connected(hass, entry).state == "off"

    # The next good poll recovers automatically.
    aioclient_mock.clear_requests()
    aioclient_mock.get(STATUS_URL, json=full_jtop_status_payload())
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert coordinator.available
    assert _state(hass, entry, "cpu_utilization").state == "8.0"
    assert _connected(hass, entry).state == "on"


async def test_options_noop_reload_keeps_the_entity_set(
    hass: HomeAssistant,
) -> None:
    """An options change with no effective effect reloads cleanly.

    ``stream_interval`` is inert in poll mode: the dict changes (the update
    listener fires, the entry reloads) but nothing effective does — the
    transport, interval, and entity set survive untouched.

    Runs against a real client session (transport patched, no HTTP — the
    ``aioclient_mock`` fixture would replace the session factory and skip
    HA's auto-cleanup registration) so the session close on reload is
    genuinely exercised.
    """
    snapshot = parse_status_payload(full_jtop_status_payload())
    with (
        patch.object(
            PollTransport, "update_snapshot", AsyncMock(return_value=snapshot)
        ),
        patch.multiple(
            JetsonApi,
            get_json=AsyncMock(return_value={}),
            post_services_options=AsyncMock(return_value={}),
        ),
    ):
        entry = MockConfigEntry(
            domain=DOMAIN,
            data={
                CONF_HOST: HOST,
                CONF_PORT: PORT,
                CONF_TOKEN: TOKEN,
                CONF_DEVICE_ID: DEVICE_ID,
            },
            unique_id=DEVICE_ID,
            title="Jetson noop",
            options={CONF_MODE: MODE_POLL, "interval": 5},
        )
        entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        assert entry.state is ConfigEntryState.LOADED

        runtime1 = get_runtime_data(entry)
        before = {
            unique_id: reg.entity_id
            for unique_id, reg in _registry_entries(hass, entry).items()
        }

        changed = hass.config_entries.async_update_entry(
            entry,
            options={CONF_MODE: MODE_POLL, "interval": 5, "stream_interval": 1.0},
        )
        await hass.async_block_till_done()

        assert changed  # the dict changed — the reload listener fired
        assert entry.state is ConfigEntryState.LOADED

        runtime2 = get_runtime_data(entry)
        assert runtime2 is not runtime1
        assert runtime1.session.closed  # old session closed on reload — no leak
        # The effective configuration is a noop …
        assert runtime2.coordinator.update_interval == timedelta(seconds=5)
        assert isinstance(runtime2.coordinator.transport, PollTransport)
        # … and the entity registry is stable across the reload.
        after = {
            unique_id: reg.entity_id
            for unique_id, reg in _registry_entries(hass, entry).items()
        }
        assert after == before
        assert _state(hass, entry, "cpu_utilization").state == "8.0"
        assert _connected(hass, entry).state == "on"


async def test_metrics_feed_downgrades_upgrade_503_to_debug(
    caplog: Any,
) -> None:
    """The agent's 503 upgrading gate is expected during a self-upgrade —
    never a WARNING; other HTTP failures keep the first-failure warning."""

    class _BusyApi:
        async def get_json(self, _path: str, *, params: Any = None) -> Any:
            raise AgentHttpError(503, "agent returned HTTP 503 for /api/v1/services")

    caplog.set_level(logging.DEBUG, logger="custom_components.jolt")
    task = asyncio.create_task(
        _metrics_feed(_BusyApi(), None, lambda: None, 60)  # type: ignore[arg-type]
    )
    await asyncio.sleep(0)
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass
    assert "metrics feed unavailable" not in caplog.text
    assert "metrics feed paused" in caplog.text
