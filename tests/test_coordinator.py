"""Coordinator wiring tests: entry setup, typed snapshot, options,
availability semantics, 401→reauth, and session lifecycle."""

from __future__ import annotations

import logging
from dataclasses import replace
from datetime import timedelta
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import UpdateFailed
from homeassistant.util.dt import utcnow
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.test_util.aiohttp import (
    AiohttpClientMocker,
)

from custom_components.jolt import JetsonApi, get_runtime_data
from custom_components.jolt.const import (
    CONF_INTERVAL,
    CONF_MODE,
    DOMAIN,
    MODE_POLL,
)
from custom_components.jolt.coordinator import JetsonCoordinator, resolve_interval
from custom_components.jolt.transport import AgentSnapshot
from custom_components.jolt.transport_poll import PollTransport
from tests.helpers import DEVICE_ID, ENTRY_DATA, STATUS_URL, valid_status_payload


def _make_entry(hass: HomeAssistant, **kwargs: Any) -> MockConfigEntry:
    """Register a standard Jetson entry on ``hass``."""
    entry = MockConfigEntry(
        domain=DOMAIN, data=dict(ENTRY_DATA), unique_id=DEVICE_ID, **kwargs
    )
    entry.add_to_hass(hass)
    return entry


class StubTransport:
    """Scripted transport double for deterministic coordinator tests."""

    def __init__(self, snapshot: AgentSnapshot) -> None:
        self.snapshot = snapshot
        self.fail = False

    async def start(self) -> None:
        """No-op."""

    async def stop(self) -> None:
        """No-op."""

    async def update_snapshot(self) -> AgentSnapshot:
        """Return the scripted snapshot or fail."""
        if self.fail:
            raise UpdateFailed("agent down")
        return self.snapshot


def _snapshot() -> AgentSnapshot:
    return AgentSnapshot(
        agent="0.1.0",
        device_id=DEVICE_ID,
        uptime=3600.5,
        interval=1.0,
        capabilities={"providers": ["jtop"]},
        sections={"cpu": {"total": {"user": 12.5}}},
        errors={},
    )


async def test_setup_produces_typed_snapshot(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Happy path: the entry loads and the coordinator holds typed fields."""
    aioclient_mock.get(STATUS_URL, json=valid_status_payload())
    entry = _make_entry(hass, options={CONF_MODE: MODE_POLL})

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED

    coordinator = get_runtime_data(entry).coordinator
    snapshot = coordinator.data
    assert isinstance(snapshot, AgentSnapshot)
    assert snapshot.agent == "0.1.0"
    assert snapshot.device_id == DEVICE_ID
    assert snapshot.uptime == 3600.5
    assert snapshot.interval == 2.0
    assert snapshot.capabilities["providers"] == ["jtop"]
    assert snapshot.sections["cpu"] == {"total": {"user": 12.5}}
    assert snapshot.sections["gpu"] is None  # partial sections preserved
    assert snapshot.errors["gpu"].code == "not_detected"
    assert coordinator.available
    # Poll mode pinned (transport-agnostic assertions) -> poll default 5 s;
    # the sse default interval (1.0 s) is covered by resolve_interval tests.
    assert coordinator.update_interval == timedelta(seconds=5)


async def test_401_signals_reauth_once(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """A rejected token dispatches the reauth hook once and keeps the entry loaded."""
    aioclient_mock.get(STATUS_URL, status=401)
    entry = _make_entry(hass, options={CONF_MODE: MODE_POLL})

    with patch(
        "custom_components.jolt.async_trigger_reauth", new_callable=AsyncMock
    ) as reauth:
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

        # The entry stays loaded — unavailable entities, auto recovery.
        assert entry.state is ConfigEntryState.LOADED
        coordinator = get_runtime_data(entry).coordinator
        assert coordinator.data is None
        assert not coordinator.available
        assert reauth.await_count == 1

        # Further 401s do not spam the hook while the episode is open.
        await coordinator.async_refresh()
        assert reauth.await_count == 1


async def test_entry_stays_loaded_when_agent_unreachable_and_recovers(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """A dead agent at setup does not fail the entry; data flows when it returns."""
    aioclient_mock.get(STATUS_URL, status=503)
    entry = _make_entry(hass, options={CONF_MODE: MODE_POLL})

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED

    coordinator = get_runtime_data(entry).coordinator
    assert coordinator.data is None
    assert not coordinator.available

    aioclient_mock.clear_requests()
    aioclient_mock.get(STATUS_URL, json=valid_status_payload())
    await coordinator.async_refresh()

    assert coordinator.available
    assert isinstance(coordinator.data, AgentSnapshot)


async def test_identical_snapshot_refresh_skips_entity_listener_fanout(
    hass: HomeAssistant,
) -> None:
    """``always_update=False``: a timer refresh re-serving an equal snapshot
    must not notify entity listeners, while a real change still does; the
    accepted-sample hook still fires for time-integration observers."""
    entry = _make_entry(hass)
    transport = StubTransport(_snapshot())
    coordinator = JetsonCoordinator(hass, entry, transport, interval=2.0)

    notifications: list[bool] = []
    samples: list[int] = []
    unsub = coordinator.async_add_listener(lambda: notifications.append(True))
    unsub_samples = coordinator.async_add_sample_listener(
        lambda: samples.append(coordinator.accepted_seq)
    )
    try:
        await coordinator.async_refresh()
        assert notifications  # first success flipped availability
        before = len(notifications)
        assert samples == [1]

        await coordinator.async_refresh()  # equal snapshot -> no fan-out
        assert len(notifications) == before
        assert samples == [1, 2]  # sample observer still sees the tick
        assert coordinator.accepted_seq == 2

        transport.snapshot = AgentSnapshot(
            agent="0.1.0",
            device_id=DEVICE_ID,
            uptime=3601.5,
            interval=1.0,
            capabilities={"providers": ["jtop"]},
            sections={"cpu": {"total": {"user": 25.0}}},
            errors={},
        )
        await coordinator.async_refresh()  # changed snapshot -> notify
        assert len(notifications) == before + 1
    finally:
        unsub()
        unsub_samples()


async def test_agent_process_uptime_only_change_does_not_fan_out(
    hass: HomeAssistant,
) -> None:
    """``meta.uptime`` is informational: an otherwise-identical poll snapshot
    compares equal so ``always_update=False`` suppresses the entity fan-out."""
    base = _snapshot()
    entry = _make_entry(hass)
    transport = StubTransport(base)
    coordinator = JetsonCoordinator(hass, entry, transport, interval=2.0)

    notifications: list[bool] = []
    unsub = coordinator.async_add_listener(lambda: notifications.append(True))
    try:
        await coordinator.async_refresh()
        before = len(notifications)
        transport.snapshot = AgentSnapshot(
            agent=base.agent,
            device_id=base.device_id,
            uptime=base.uptime + 60.0,
            interval=base.interval,
            capabilities=dict(base.capabilities),
            sections={"cpu": {"total": {"user": 12.5}}},
            errors={},
        )
        await coordinator.async_refresh()
        assert coordinator.data is not None
        assert coordinator.data.uptime == base.uptime + 60.0
        assert len(notifications) == before  # no fan-out for uptime-only drift
    finally:
        unsub()


async def test_ticking_board_uptime_buckets_to_sensor_quantum(
    hass: HomeAssistant,
) -> None:
    """``stats.uptime`` ticks raw every frame but publishes on a 60 s bucket.

    Same-bucket drift must compare equal (suppressing fan-out); crossing the
    bucket fans out so the uptime sensor updates on its quantized cadence.
    """
    base = _snapshot()
    base = AgentSnapshot(
        agent=base.agent,
        device_id=base.device_id,
        uptime=base.uptime,
        interval=base.interval,
        capabilities=base.capabilities,
        sections={"stats": {"uptime": 5040.0}},
        errors={},
    )
    entry = _make_entry(hass)
    transport = StubTransport(base)
    coordinator = JetsonCoordinator(hass, entry, transport, interval=2.0)
    notifications: list[bool] = []
    unsub = coordinator.async_add_listener(lambda: notifications.append(True))
    try:
        await coordinator.async_refresh()
        before = len(notifications)
        transport.snapshot = replace(
            base,
            sections={"stats": {"uptime": 5050.0}},  # same 5040 bucket
        )
        await coordinator.async_refresh()
        assert len(notifications) == before
        transport.snapshot = replace(
            base,
            sections={"stats": {"uptime": 5101.0}},  # next bucket
        )
        await coordinator.async_refresh()
        assert len(notifications) == before + 1
    finally:
        unsub()


async def test_availability_flips_after_three_intervals_and_recovers(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """No success for 3×interval ⇒ unavailable; the next success recovers."""
    entry = _make_entry(hass)
    transport = StubTransport(_snapshot())
    coordinator = JetsonCoordinator(hass, entry, transport, interval=2.0)

    notifications: list[bool] = []
    unsub = coordinator.async_add_listener(lambda: notifications.append(True))

    try:
        await coordinator.async_refresh()
        assert coordinator.available
        assert coordinator.last_update_success_time is not None

        # One failure inside the window keeps entities available.
        transport.fail = True
        await coordinator.async_refresh()
        assert coordinator.available

        # 3×interval + 1 s without a success flips availability …
        freezer.tick(7)
        assert not coordinator.available

        # … and the flip notifies listeners despite consecutive failures.
        before = len(notifications)
        await coordinator.async_refresh()
        assert len(notifications) == before + 1

        # Recovery is automatic on the next good snapshot.
        transport.fail = False
        await coordinator.async_refresh()
        assert coordinator.available
        assert isinstance(coordinator.data, AgentSnapshot)
    finally:
        unsub()


@pytest.mark.parametrize(
    ("options", "expected"),
    [
        ({CONF_MODE: MODE_POLL}, 5.0),  # poll default
        ({CONF_MODE: MODE_POLL, CONF_INTERVAL: 3}, 3.0),
        ({CONF_MODE: MODE_POLL, CONF_INTERVAL: 1}, 2.0),  # poll floor
        ({CONF_MODE: MODE_POLL, CONF_INTERVAL: "7"}, 7.0),  # coerced
        ({CONF_MODE: MODE_POLL, CONF_INTERVAL: "abc"}, 5.0),  # garbage -> default
        ({CONF_MODE: MODE_POLL, CONF_INTERVAL: None}, 5.0),
        ({CONF_MODE: MODE_POLL, CONF_INTERVAL: float("nan")}, 5.0),  # non-finite
        ({CONF_MODE: MODE_POLL, CONF_INTERVAL: float("inf")}, 5.0),
        ({CONF_MODE: MODE_POLL, CONF_INTERVAL: float("-inf")}, 5.0),
        ({CONF_MODE: MODE_POLL, CONF_INTERVAL: "NaN"}, 5.0),
        ({CONF_MODE: MODE_POLL, CONF_INTERVAL: "inf"}, 5.0),
        ({CONF_MODE: MODE_POLL, CONF_INTERVAL: -3}, 2.0),  # negative -> floor
        ({CONF_MODE: MODE_POLL, CONF_INTERVAL: 100000}, 3600.0),  # capped
        ({CONF_MODE: MODE_POLL, CONF_INTERVAL: 3600}, 3600.0),  # boundary
    ],
)
def test_resolve_interval(options: dict[str, Any], expected: float) -> None:
    """Options plumbing: poll-mode interval resolution with default + floor.

    The sse-mode clamps live in tests/test_transport_sse.py.
    """
    assert resolve_interval(options) == expected


async def test_coordinator_interval_from_options(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """The coordinator refresh interval comes from the entry options."""
    aioclient_mock.get(STATUS_URL, json=valid_status_payload())
    entry = _make_entry(hass, options={CONF_MODE: MODE_POLL, CONF_INTERVAL: 3})

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    coordinator = get_runtime_data(entry).coordinator
    assert coordinator.update_interval == timedelta(seconds=3)


async def test_options_update_reloads_entry(hass: HomeAssistant) -> None:
    """An options change reloads the entry; the old session does not leak.

    Runs against a real client session (transport patched, no HTTP) so the
    auto-cleanup close on entry unload is genuinely exercised.
    """
    entry = _make_entry(hass, options={CONF_MODE: MODE_POLL})
    with (
        patch.object(
            PollTransport, "update_snapshot", AsyncMock(return_value=_snapshot())
        ),
        patch.multiple(
            JetsonApi,
            get_json=AsyncMock(return_value={}),
            post_services_options=AsyncMock(return_value={}),
        ),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        runtime1 = get_runtime_data(entry)
        assert runtime1.coordinator.update_interval == timedelta(seconds=5)

        hass.config_entries.async_update_entry(
            entry, options={CONF_MODE: MODE_POLL, CONF_INTERVAL: 7}
        )
        await hass.async_block_till_done()

        assert entry.state is ConfigEntryState.LOADED
        runtime2 = get_runtime_data(entry)
        assert runtime2 is not runtime1
        assert runtime1.session.closed  # old session closed on reload — no leak
        assert not runtime2.session.closed
        assert runtime1.coordinator._shutdown_requested  # old poller stopped
        assert runtime2.coordinator.update_interval == timedelta(seconds=7)


async def test_no_session_leak_on_unload_and_setup(hass: HomeAssistant) -> None:
    """Unload closes the entry session; setup mints a fresh one."""
    entry = _make_entry(hass, options={CONF_MODE: MODE_POLL})
    with (
        patch.object(
            PollTransport, "update_snapshot", AsyncMock(return_value=_snapshot())
        ),
        patch.multiple(
            JetsonApi,
            get_json=AsyncMock(return_value={}),
            post_services_options=AsyncMock(return_value={}),
        ),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        runtime1 = get_runtime_data(entry)
        assert not runtime1.session.closed

        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()
        assert entry.state is ConfigEntryState.NOT_LOADED
        assert runtime1.session.closed  # closed on unload — no leak
        assert runtime1.coordinator._shutdown_requested  # poller stopped
        assert not hasattr(entry, "runtime_data")

        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        runtime2 = get_runtime_data(entry)
        assert runtime2.session is not runtime1.session
        assert not runtime2.session.closed
        assert isinstance(runtime2.coordinator.data, AgentSnapshot)


async def test_log_once_on_loss_and_once_on_recovery(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The Silver log-when-unavailable contract: the flip logs once each
    way — repeated failures and the steady state stay silent."""
    entry = _make_entry(hass)
    transport = StubTransport(_snapshot())
    coordinator = JetsonCoordinator(hass, entry, transport, interval=2.0)

    def flips() -> tuple[int, int]:
        lost = [r for r in caplog.records if "connection lost" in r.getMessage()]
        back = [r for r in caplog.records if "connection restored" in r.getMessage()]
        return len(lost), len(back)

    await coordinator.async_refresh()  # the initial flip logs; seed past it
    assert coordinator.available

    with caplog.at_level(logging.INFO):
        caplog.clear()
        assert flips() == (0, 0)  # steady state is silent

        # one failure inside the window: no flip, no log
        transport.fail = True
        await coordinator.async_refresh()
        assert coordinator.available
        assert flips() == (0, 0)

        # past the window the flip lands — exactly one warning
        freezer.tick(7)
        await coordinator.async_refresh()
        assert not coordinator.available
        assert flips() == (1, 0)

        # consecutive failures: still one
        await coordinator.async_refresh()
        assert flips() == (1, 0)

        # recovery: exactly one info
        transport.fail = False
        await coordinator.async_refresh()
        assert coordinator.available
        assert flips() == (1, 1)


async def test_recovery_log_fires_on_the_push_path_too(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Regression guard: healthy pushes never run
    ``_async_refresh_finished`` (each push cancels the pending refresh), so
    the recovery flip — and its once-only log — must ride
    ``async_set_updated_data`` as well."""
    entry = _make_entry(hass)
    transport = StubTransport(_snapshot())
    coordinator = JetsonCoordinator(hass, entry, transport, interval=2.0)

    def flips() -> tuple[int, int]:
        lost = [r for r in caplog.records if "connection lost" in r.getMessage()]
        back = [r for r in caplog.records if "connection restored" in r.getMessage()]
        return len(lost), len(back)

    await coordinator.async_refresh()  # seed past the initial flip
    assert coordinator.available

    # loss via the refresh path (stream down, timer refresh fires)
    with caplog.at_level(logging.INFO):
        transport.fail = True
        freezer.tick(7)
        await coordinator.async_refresh()
        assert not coordinator.available
        caplog.clear()
        assert flips() == (0, 0)

        # recovery via a PUSH: no refresh runs, the log must still fire once
        transport.fail = False
        coordinator.async_set_updated_data(_snapshot())
        assert coordinator.available
        assert flips() == (0, 1)

        # steady-state pushes stay silent
        coordinator.async_set_updated_data(_snapshot())
        coordinator.async_set_updated_data(_snapshot())
        assert flips() == (0, 1)


class _StampedTransport(StubTransport):
    """SSE-like transport exposing the real frame timestamps."""

    def __init__(self, snapshot: AgentSnapshot) -> None:
        super().__init__(snapshot)
        self.snapshot_timestamp = None
        self.snapshot_monotonic: float | None = None


async def test_sse_timer_refresh_does_not_extend_availability_window(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """A stale SSE snapshot timer refresh stamps the real frame time."""
    entry = _make_entry(hass)
    snapshot = _snapshot()
    transport = _StampedTransport(snapshot)
    coordinator = JetsonCoordinator(hass, entry, transport, interval=2.0)
    frame_time = utcnow()
    transport.snapshot_timestamp = frame_time
    transport.snapshot_monotonic = 100.0

    coordinator.async_set_updated_data(snapshot)
    assert coordinator.available
    assert coordinator.last_update_success_time == frame_time

    # Two intervals later the timer refresh returns the same stale frame.
    freezer.tick(4)
    await coordinator.async_refresh()
    assert coordinator.last_update_success_time == frame_time
    assert coordinator.available

    # 3×interval + 1 s after the FRAME (not the timer refresh): unavailable.
    freezer.tick(2.1)
    assert not coordinator.available


async def test_equal_sse_push_skips_entity_fanout_but_fires_samples(
    hass: HomeAssistant,
) -> None:
    """Identical pushed frame still stamps success/acceptance/sample tick."""
    entry = _make_entry(hass)
    transport = StubTransport(_snapshot())
    coordinator = JetsonCoordinator(hass, entry, transport, interval=2.0)
    notifications: list[bool] = []
    samples: list[int] = []
    economics: list[bool] = []
    coordinator.async_add_listener(lambda: notifications.append(True))
    coordinator.async_add_sample_listener(
        lambda: samples.append(coordinator.accepted_seq)
    )
    coordinator.async_add_economics_listener(lambda: economics.append(True))
    await coordinator.async_refresh()
    assert notifications and samples == [1]

    snapshot = coordinator.data
    assert snapshot is not None
    notifications.clear()
    samples.clear()
    coordinator.async_set_updated_data(replace(snapshot))
    assert notifications == []  # equal push -> no full entity fan-out
    assert samples == [2]  # sample observer still sees the accepted tick
    assert coordinator.accepted_seq == 2
    assert coordinator.last_update_success_time is not None

    coordinator.async_notify_economics_listeners()
    assert economics == [True]
    assert notifications == []  # economics channel stays separate


async def test_economics_channel_is_independent_of_entity_fanout(
    hass: HomeAssistant,
) -> None:
    entry = _make_entry(hass)
    transport = StubTransport(_snapshot())
    coordinator = JetsonCoordinator(hass, entry, transport, interval=2.0)
    normal: list[bool] = []
    economics: list[bool] = []
    coordinator.async_add_listener(lambda: normal.append(True))
    coordinator.async_add_economics_listener(lambda: economics.append(True))
    await coordinator.async_refresh()
    normal.clear()
    coordinator.async_notify_economics_listeners()
    assert economics == [True]
    assert normal == []
