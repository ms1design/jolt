"""Entry lifecycle tests: setup, runtime data, unload, reauth hook stub."""

from __future__ import annotations

import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_HOST, CONF_PORT, CONF_TOKEN
from homeassistant.core import HomeAssistant
from pytest_homeassistant.common import MockConfigEntry

from custom_components.jolt import (
    JetsonApi,
    apply_log_level,
    async_trigger_reauth,
    get_runtime_data,
    release_log_level,
    resolve_log_level,
)
from custom_components.jolt.const import (
    CONF_DEVICE_ID,
    CONF_LOG_LEVEL,
    CONF_MODE,
    DOMAIN,
    MODE_POLL,
)
from tests.helpers import DEVICE_ID, HOST, PORT, TOKEN

ENTRY_DATA = {
    CONF_HOST: HOST,
    CONF_PORT: PORT,
    CONF_TOKEN: TOKEN,
    CONF_DEVICE_ID: DEVICE_ID,
}


async def test_setup_and_unload_cleans_session(hass: HomeAssistant) -> None:
    """Setup stores runtime data with a live session; unload closes it."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data=ENTRY_DATA,
        unique_id=DEVICE_ID,
        options={CONF_MODE: MODE_POLL},
    )
    entry.add_to_hass(hass)

    # socket-hygiene: background agent I/O is not under test — the new
    # pytest-homeassistant asserts zero raw sockets per test. The patches
    # stay up for the whole test: the metrics feed and the options push run
    # as delayed tasks past setup.
    with patch.multiple(
        JetsonApi,
        get_json=AsyncMock(return_value={}),
        post_services_options=AsyncMock(return_value={}),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        assert entry.state is ConfigEntryState.LOADED

        runtime = get_runtime_data(entry)
        assert runtime.host == HOST
        assert runtime.port == PORT
        assert runtime.token == TOKEN
        assert runtime.device_id == DEVICE_ID
        assert not runtime.session.closed

        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()
        assert entry.state is ConfigEntryState.NOT_LOADED
        assert runtime.session.closed
        assert not hasattr(entry, "runtime_data")

        # Reload: a fresh session replaces the detached one; unload stays clean.
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        assert entry.state is ConfigEntryState.LOADED
        runtime2 = entry.runtime_data
        assert runtime2 is not runtime
        assert not runtime2.session.closed

        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()
        assert entry.state is ConfigEntryState.NOT_LOADED
        assert runtime2.session.closed


async def test_reauth_hook_starts_flow(hass: HomeAssistant) -> None:
    """The 401→reauth hook starts the reauth flow (dedupe owned by HA)."""
    entry = MockConfigEntry(domain=DOMAIN, data=ENTRY_DATA, unique_id=DEVICE_ID)
    entry.add_to_hass(hass)

    await async_trigger_reauth(hass, entry)  # must not raise
    await hass.async_block_till_done()  # flow creation is task-deferred

    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert len(flows) == 1
    assert flows[0]["context"]["source"] == "reauth"
    assert flows[0]["step_id"] == "reauth_confirm"


def test_resolve_log_level_valid_and_invalid() -> None:
    """Known choices resolve; absent/invalid leave HA's logger untouched."""
    assert resolve_log_level({}) is None
    assert resolve_log_level({CONF_LOG_LEVEL: "debug"}) == logging.DEBUG
    assert resolve_log_level({CONF_LOG_LEVEL: "INFO"}) == logging.INFO
    assert resolve_log_level({CONF_LOG_LEVEL: "verbose"}) is None


def test_log_level_multi_entry_most_verbose_and_restore(
    hass: HomeAssistant,
) -> None:
    """Multiple entries share one logger deterministically; unload restores."""
    logger = logging.getLogger("custom_components.jolt")
    previous = logger.level
    try:
        logger.setLevel(logging.WARNING)
        entry_debug = SimpleNamespace(
            entry_id="entry-debug", options={CONF_LOG_LEVEL: "debug"}
        )
        entry_info = SimpleNamespace(
            entry_id="entry-info", options={CONF_LOG_LEVEL: "info"}
        )
        apply_log_level(hass, entry_debug)  # type: ignore[arg-type]
        assert logger.level == logging.DEBUG
        apply_log_level(hass, entry_info)  # type: ignore[arg-type]
        assert logger.level == logging.DEBUG  # most verbose wins
        release_log_level(hass, "entry-debug")
        assert logger.level == logging.INFO
        release_log_level(hass, "entry-info")
        assert logger.level == logging.WARNING  # baseline restored
    finally:
        logger.setLevel(previous)
