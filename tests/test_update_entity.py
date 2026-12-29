"""Update-entity tests () — SYNTHETIC-ONLY: every HTTP
interaction goes through ``aioclient_mock``; no real network, no real device.

Covered: the pure version/manifest/window helpers, the entity lifecycle
(installed from identity, latest from the manifest), the etag 304 conditional
fetch, the mocked install e2e (detected → install → progress → success),
rollback surfacing + repair issue, the version gates (refuse/warn), the
auto-update window logic (time-of-day driven), the dev manifest-URL override,
and the stale-manifest once-only logging + issue.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any
from unittest.mock import AsyncMock

import aiohttp
import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.components.update import UpdateEntityFeature
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.entity_platform import async_get_platforms
from homeassistant.helpers.issue_registry import IssueSeverity
from homeassistant.util import dt as dt_util
from homeassistant.util.dt import utcnow
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
)
from pytest_homeassistant.test_util.aiohttp import (
    AiohttpClientMocker,
    AiohttpClientMockResponse,
)
from yarl import URL

from custom_components.jolt import update as update_module
from custom_components.jolt.const import (
    CONF_AUTO_UPDATE,
    CONF_MAINTENANCE_WINDOW,
    CONF_UPDATE_CHECK_INTERVAL,
    CONF_UPDATE_MANIFEST_URL,
    DEFAULT_MANIFEST_URL,
    DEFAULT_UPDATE_CHECK_INTERVAL_SECONDS,
    DOMAIN,
    EVENTS_ENDPOINT,
    IDENTITY_ENDPOINT,
    MAX_UPDATE_CHECK_INTERVAL_SECONDS,
    MIN_UPDATE_CHECK_INTERVAL_SECONDS,
    UPDATE_CHANNEL_BETA,
    UPDATE_CHANNEL_STABLE,
    UPGRADE_ENDPOINT,
    UPGRADE_STATUS_ENDPOINT,
)
from custom_components.jolt.release_manifest import (
    GateVerdict,
    compare_semver,
    parse_manifest,
    parse_release_entry,
    parse_semver,
    version_gate,
)
from custom_components.jolt.update import (
    ISSUE_UPDATE_FAILED,
    ISSUE_UPDATE_MANIFEST_UNREACHABLE,
    parse_window,
    resolve_check_interval,
    window_allows,
)
from tests.helpers import (
    DEVICE_ID,
    ENTRY_DATA,
    STATUS_URL,
    agent_url,
    valid_status_payload,
)

# Poll mode with a long interval: no background refresh competes with the
# assertions (same rationale as test_entities.OPTIONS). The manifest URL is
# ALWAYS overridden here — the public placeholder must never be fetched.
MANIFEST_URL = "https://releases.example.test/agent-manifest.json"
RELEASE_URL = "https://downloads.example.test/agent-0.2.0.tar.gz"
NOTES_URL = "https://releases.example.test/v0.2.0"
SHA256 = "a" * 64

OPTIONS: dict[str, Any] = {
    "mode": "poll",
    "interval": 60,
    CONF_UPDATE_MANIFEST_URL: MANIFEST_URL,
}

IDENTITY: dict[str, Any] = {
    "agent": "0.1.0",
    "agent_semver": "0.1.0",
    "device_id": DEVICE_ID,
    "rev": 1,
}


# ------------------------------------------------------------------ fixtures --


@pytest.fixture
def fast_watch(monkeypatch: pytest.MonkeyPatch) -> None:
    """Shorten the status-poll cadence + deadline for the e2e tests."""
    monkeypatch.setattr(update_module, "UPGRADE_POLL_SECONDS", 0.01)


def manifest_payload(
    version: str = "0.2.0",
    *,
    channel: str | None = UPDATE_CHANNEL_STABLE,
    min_integration: str | None = None,
    with_notes: bool = False,
) -> dict[str, Any]:
    """A flat manifest payload with sensible defaults."""
    entry: dict[str, Any] = {
        "version": version,
        "url": RELEASE_URL,
        "sha256": SHA256,
    }
    if channel is not None:
        entry["channel"] = channel
    if min_integration is not None:
        entry["min_integration"] = min_integration
    if with_notes:
        entry["notes"] = "Bugfix release"
        entry["notes_url"] = NOTES_URL
    return entry


def register_manifest(
    aioclient_mock: AiohttpClientMocker,
    payload: dict[str, Any],
    *,
    etag: str | None = '"v1"',
) -> None:
    """Register the manifest GET with an optional ETag."""
    aioclient_mock.get(
        MANIFEST_URL,
        json=payload,
        headers={"ETag": etag} if etag else None,
    )


def _sequence(
    responses: list[AiohttpClientMockResponse],
) -> Callable[..., Any]:
    """An async ``side_effect`` yielding responses in order, last one repeating."""
    remaining = list(responses)

    async def side_effect(
        method: str, url: URL, data: Any
    ) -> AiohttpClientMockResponse:
        if len(remaining) > 1:
            return remaining.pop(0)
        return remaining[0]

    return side_effect


def _status_responses(
    payloads: list[dict[str, Any]],
) -> list[AiohttpClientMockResponse]:
    """Status-route responses for a side_effect sequence."""
    return [
        AiohttpClientMockResponse(
            method="get", url=URL(agent_url(UPGRADE_STATUS_ENDPOINT)), json=p
        )
        for p in payloads
    ]


def register_upgrade(
    aioclient_mock: AiohttpClientMocker,
    *,
    version: str = "0.2.0",
    status_payloads: list[dict[str, Any]] | None = None,
    post_status: int = 202,
) -> None:
    """Register the 202 ack (or a failure status) + the status sequence."""
    aioclient_mock.post(
        agent_url(UPGRADE_ENDPOINT),
        status=post_status,
        json={"accepted": True, "version": version, "state": "upgrading"},
    )
    payloads = status_payloads or [
        {"state": "idle", "version": version, "result": "ok", "error": None}
    ]
    aioclient_mock.get(
        agent_url(UPGRADE_STATUS_ENDPOINT),
        side_effect=_sequence(_status_responses(payloads)),
    )


async def _setup(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    *,
    options: dict[str, Any] | None = None,
    identity: dict[str, Any] | None = None,
) -> MockConfigEntry:
    """Set up one entry with identity + status + events mocked."""
    aioclient_mock.get(agent_url(IDENTITY_ENDPOINT), json=identity or IDENTITY)
    aioclient_mock.get(STATUS_URL, json=valid_status_payload())
    aioclient_mock.get(agent_url(EVENTS_ENDPOINT), params={"interval": "2.0"}, data=b"")
    entry = MockConfigEntry(
        domain=DOMAIN,
        data=dict(ENTRY_DATA),
        unique_id=DEVICE_ID,
        title="Jetson test",
        options={**OPTIONS, **(options or {})},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    return entry


def _update_entity(hass: HomeAssistant) -> update_module.JetsonAgentUpdate:
    """The single update entity of the loaded entry."""
    platform = next(
        p for p in async_get_platforms(hass, DOMAIN) if p.domain == "update"
    )
    entity = next(iter(platform.entities.values()))
    assert isinstance(entity, update_module.JetsonAgentUpdate)
    return entity


def _issue(hass: HomeAssistant, key: str) -> ir.IssueEntry | None:
    """The repair issue of a key for the test device (None when absent)."""
    return ir.async_get(hass).async_get_issue(DOMAIN, f"{key}_{DEVICE_ID}")


def _window_around(offset_hours: float = 0.0, span_hours: float = 2.0) -> str:
    """A ``HH:MM-HH:MM`` window centered ``offset_hours`` away from now."""
    now = dt_util.now() + timedelta(hours=offset_hours)
    start = now - timedelta(hours=span_hours / 2)
    end = now + timedelta(hours=span_hours / 2)
    return f"{start:%H:%M}-{end:%H:%M}"


# ------------------------------------------------------------- pure: semver --


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("1.0.0", (1, 0, 0)),
        ("0.1.0", (0, 1, 0)),
        ("10.20.30", (10, 20, 30)),
        ("1.0.0-alpha", (1, 0, 0)),
        ("1.0.0-rc.1", (1, 0, 0)),
        ("1.0.0+build.5", (1, 0, 0)),
        ("1.0", None),
        ("v1.0.0", None),
        ("1.0.0.0", None),
        ("not-a-version", None),
        ("", None),
    ],
)
def test_parse_semver(raw: str, expected: tuple[int, int, int] | None) -> None:
    parsed = parse_semver(raw)
    if expected is None:
        assert parsed is None
    else:
        assert parsed is not None
        assert parsed.release == expected


def test_parse_semver_prerelease_identifiers() -> None:
    plain = parse_semver("1.0.0")
    pre = parse_semver("1.0.0-alpha.1")
    assert plain is not None and pre is not None
    assert plain.prerelease is None
    # numeric identifier sorts below the alphanumeric one; keys normalize.
    assert pre.prerelease == ((1, 0, "alpha"), (0, 1, ""))


@pytest.mark.parametrize(
    ("left", "right", "sign"),
    [
        ("1.0.0", "1.0.1", -1),
        ("1.1.0", "1.0.9", 1),
        ("1.0.0", "1.0.0", 0),
        ("1.0.0-alpha", "1.0.0", -1),
        ("1.0.0", "1.0.0-beta", 1),
        ("1.0.0-alpha.1", "1.0.0-alpha.2", -1),
        ("1.0.0-alpha", "1.0.0-alpha.1", -1),  # shorter prefix sorts lower
        ("1.0.0-1", "1.0.0-alpha", -1),  # numeric < alphanumeric
        ("1.0.0-rc.1", "1.0.0-beta.2", 1),
        ("1.0.0+build1", "1.0.0", 0),  # build metadata ignored
    ],
)
def test_compare_semver_ordering(left: str, right: str, sign: int) -> None:
    a, b = parse_semver(left), parse_semver(right)
    assert a is not None and b is not None
    assert (compare_semver(a, b) > 0) - (compare_semver(a, b) < 0) == sign


# ------------------------------------------------------ pure: version gate --


@pytest.mark.parametrize(
    ("target", "installed", "minimum", "expected"),
    [
        ("0.2.0", "0.1.0", "0.1.0", GateVerdict.OK),  # upgrade
        ("0.1.0", "0.1.0", "0.0.1", GateVerdict.OK),  # equal
        ("0.1.9", "0.2.0", "0.1.0", GateVerdict.WARN),  # downgrade above floor
        ("0.0.9", "0.2.0", "0.1.0", GateVerdict.REFUSE),  # below floor
        ("0.0.9", "0.2.0", None, GateVerdict.WARN),  # no floor declared
        ("0.0.9", None, "0.1.0", GateVerdict.OK),  # unknown installed
    ],
)
def test_version_gate(
    target: str, installed: str | None, minimum: str | None, expected: GateVerdict
) -> None:
    t = parse_semver(target)
    i = parse_semver(installed) if installed else None
    m = parse_semver(minimum) if minimum else None
    assert t is not None
    assert version_gate(t, i, m) is expected


# --------------------------------------------------- pure: manifest parsing --


def test_parse_release_entry_valid_and_invalid() -> None:
    valid = {
        "version": "1.2.0",
        "url": "https://x.example.test/a.tar.gz",
        "sha256": SHA256.upper(),
        "channel": "beta",
        "min_integration": "1.0.0",
        "notes": "notes",
        "notes_url": "https://x.example.test/notes",
    }
    entry = parse_release_entry(valid)
    assert entry is not None
    assert entry.version == "1.2.0"
    assert entry.sha256 == SHA256  # normalized to lower
    assert entry.channel == UPDATE_CHANNEL_BETA
    assert entry.min_integration is not None
    assert entry.notes == "notes"

    broken = [
        {**valid, "version": "1.0"},  # not semver
        {**valid, "url": "ftp://x.example.test/a.tar.gz"},
        {**valid, "sha256": "deadbeef"},
        {**valid, "channel": "nightly"},
    ]
    for payload in broken:
        assert parse_release_entry(payload) is None


def test_parse_release_entry_unparseable_min_integration_degrades() -> None:
    entry = parse_release_entry(
        {
            "version": "1.2.0",
            "url": "https://x.example.test/a.tar.gz",
            "sha256": SHA256,
            "min_integration": "not-a-version",
        }
    )
    assert entry is not None
    assert entry.min_integration is None  # gate absent, agent still re-checks
    assert entry.channel == UPDATE_CHANNEL_STABLE  # flat default


def test_parse_manifest_channel_keyed_shape() -> None:
    stable = manifest_payload("1.1.0")
    beta = manifest_payload("1.2.0-beta.1", channel=UPDATE_CHANNEL_BETA)
    payload = {"stable": stable, "beta": beta}

    stable_entries = parse_manifest(payload, channel=UPDATE_CHANNEL_STABLE)
    assert [e.version for e in stable_entries] == ["1.1.0"]

    beta_entries = parse_manifest(payload, channel=UPDATE_CHANNEL_BETA)
    # The beta channel sees both channels, newest first.
    assert [e.version for e in beta_entries] == ["1.2.0-beta.1", "1.1.0"]

    # A newer stable release outranks an older beta on the beta channel.
    newer = parse_manifest(
        {"stable": manifest_payload("1.3.0"), "beta": beta},
        channel=UPDATE_CHANNEL_BETA,
    )
    assert [e.version for e in newer] == ["1.3.0", "1.2.0-beta.1"]


def test_parse_manifest_flat_channel_filter() -> None:
    beta_entry = manifest_payload("1.2.0-beta.1", channel=UPDATE_CHANNEL_BETA)
    # stable never surfaces a beta-channel entry...
    assert parse_manifest(beta_entry, channel=UPDATE_CHANNEL_STABLE) == ()
    # ...beta accepts everything.
    assert len(parse_manifest(beta_entry, channel=UPDATE_CHANNEL_BETA)) == 1

    # A flat entry WITHOUT a channel field: stable filters prereleases by
    # the version suffix alone; beta accepts them.
    prerelease = manifest_payload("1.2.0-rc1", channel=None)
    assert parse_manifest(prerelease, channel=UPDATE_CHANNEL_STABLE) == ()
    assert len(parse_manifest(prerelease, channel=UPDATE_CHANNEL_BETA)) == 1

    plain = manifest_payload("1.2.0", channel=None)
    assert len(parse_manifest(plain, channel=UPDATE_CHANNEL_STABLE)) == 1
    assert len(parse_manifest(plain, channel=UPDATE_CHANNEL_BETA)) == 1


@pytest.mark.parametrize("payload", [None, [], "text", 42, {}])
def test_parse_manifest_malformed(payload: Any) -> None:
    assert parse_manifest(payload) == ()


# ------------------------------------------------- pure: window + interval --


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (
            "02:00-04:00",
            (datetime(2026, 1, 15, 2).time(), datetime(2026, 1, 15, 4).time()),
        ),
        (
            "23:59-00:01",
            (datetime(2026, 1, 15, 23, 59).time(), datetime(2026, 1, 15, 0, 1).time()),
        ),
        ("25:00-26:00", None),
        ("2:60-3:00", None),
        ("0200-0400", None),
        ("02:00-04:00-06:00", None),
        ("garbage", None),
    ],
)
def test_parse_window(raw: str, expected: tuple[Any, Any] | None) -> None:
    assert parse_window(raw) == expected


@pytest.mark.parametrize(
    ("raw", "hour", "minute", "expected"),
    [
        ("", 3, 0, True),  # empty window = anytime
        ("02:00-04:00", 3, 0, True),
        ("02:00-04:00", 2, 0, True),  # inclusive start
        ("02:00-04:00", 4, 0, True),  # inclusive end
        ("02:00-04:00", 1, 59, False),
        ("02:00-04:00", 4, 1, False),
        ("22:00-06:00", 23, 30, True),  # overnight wrap, inside
        ("22:00-06:00", 5, 0, True),
        ("22:00-06:00", 12, 0, False),
        ("22:00-06:00", 6, 1, False),
        ("bogus-window", 3, 0, False),  # invalid fails closed
    ],
)
def test_window_allows(raw: str, hour: int, minute: int, expected: bool) -> None:
    now = datetime(2026, 1, 15, hour, minute)
    assert window_allows(raw, now) is expected


def test_resolve_check_interval_clamps() -> None:
    assert resolve_check_interval({}) == DEFAULT_UPDATE_CHECK_INTERVAL_SECONDS
    assert (
        resolve_check_interval({CONF_UPDATE_CHECK_INTERVAL: 10})
        == MIN_UPDATE_CHECK_INTERVAL_SECONDS
    )
    assert (
        resolve_check_interval({CONF_UPDATE_CHECK_INTERVAL: 10**9})
        == MAX_UPDATE_CHECK_INTERVAL_SECONDS
    )
    assert (
        resolve_check_interval({CONF_UPDATE_CHECK_INTERVAL: "garbage"})
        == DEFAULT_UPDATE_CHECK_INTERVAL_SECONDS
    )
    assert resolve_check_interval({CONF_UPDATE_CHECK_INTERVAL: 3600}) == 3600.0


# ------------------------------------------------------------- entity: base --


async def test_entity_registered_without_fetch_on_add(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """One ``<device_id>-agent`` entity; no manifest fetch at add time."""
    entry = await _setup(hass, aioclient_mock)
    entity = _update_entity(hass)

    from homeassistant.helpers import entity_registry as er

    regs = {
        reg.unique_id
        for reg in er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
    }
    assert f"{DEVICE_ID}-agent" in regs

    assert entity.installed_version == "0.1.0"  # from the identity payload
    assert entity.latest_version is None  # first check rides the interval
    assert entity.available
    assert not [c for c in aioclient_mock.mock_calls if str(c[1]) == MANIFEST_URL]


async def test_async_update_sets_latest_and_attributes(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """A fresh manifest fills latest/summary/url; state flips to on."""
    await _setup(hass, aioclient_mock)
    register_manifest(aioclient_mock, manifest_payload(with_notes=True))
    entity = _update_entity(hass)

    await entity.async_update()
    await hass.async_block_till_done()

    assert entity.latest_version == "0.2.0"
    assert entity.installed_version == "0.1.0"

    state = hass.states.get(entity.entity_id)
    assert state is not None
    assert state.state == "on"  # an update is available
    attrs = state.attributes
    assert attrs["title"] == "jolt-agent"
    assert attrs["installed_version"] == "0.1.0"
    assert attrs["latest_version"] == "0.2.0"
    assert attrs["release_summary"] == "Bugfix release"
    assert attrs["release_url"] == NOTES_URL
    assert attrs["in_progress"] is False


async def test_etag_304_keeps_latest_and_sends_conditional(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """200 caches the etag; the next fetch sends If-None-Match and 304s."""
    await _setup(hass, aioclient_mock)
    responses = [
        AiohttpClientMockResponse(
            method="get",
            url=URL(MANIFEST_URL),
            status=200,
            json=manifest_payload(),
            headers={"ETag": '"v1"'},
        ),
        AiohttpClientMockResponse(method="get", url=URL(MANIFEST_URL), status=304),
    ]
    aioclient_mock.get(MANIFEST_URL, side_effect=_sequence(responses))
    entity = _update_entity(hass)

    await entity.async_update()
    assert entity.latest_version == "0.2.0"
    assert entity._etag == '"v1"'

    await entity.async_update()
    assert entity.latest_version == "0.2.0"  # 304 keeps the last-known release

    manifest_calls = [c for c in aioclient_mock.mock_calls if str(c[1]) == MANIFEST_URL]
    assert len(manifest_calls) == 2
    assert manifest_calls[1][3].get("If-None-Match") == '"v1"'


# ------------------------------------------------------- entity: staleness --


async def test_manifest_unreachable_keeps_latest_and_issues_once(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Stale keeps the last-known release; log once; one WARNING issue; a
    successful fetch again clears it."""
    register_manifest(aioclient_mock, manifest_payload())  # bg initial fetch sees this
    await _setup(hass, aioclient_mock)
    entity = _update_entity(hass)
    if entity._initial_task and not entity._initial_task.done():
        await entity._initial_task  # join the initial fetch
    await entity.async_update()
    assert entity.latest_version == "0.2.0"

    aioclient_mock.clear_requests()
    aioclient_mock.get(MANIFEST_URL, exc=aiohttp.ClientConnectionError("network down"))
    with caplog.at_level(logging.WARNING, logger="custom_components.jolt.update"):
        await entity.async_update()
        await entity.async_update()

    warnings = [
        r for r in caplog.records if "release manifest unreachable" in r.getMessage()
    ]
    assert len(warnings) == 1  # logged once per episode
    assert entity.latest_version == "0.2.0"  # never flaps to unknown
    assert entity.available

    issue = _issue(hass, ISSUE_UPDATE_MANIFEST_UNREACHABLE)
    assert issue is not None
    assert issue.severity is IssueSeverity.WARNING
    assert issue.translation_placeholders == {"url": MANIFEST_URL}

    # Recovery: a good fetch removes the stale issue.
    aioclient_mock.clear_requests()
    register_manifest(aioclient_mock, manifest_payload("0.3.0"))
    await entity.async_update()
    assert _issue(hass, ISSUE_UPDATE_MANIFEST_UNREACHABLE) is None
    assert entity.latest_version == "0.3.0"


async def test_manifest_failure_without_known_release_creates_no_issue(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Never-fetched-and-failing: log only — no repair issue (nothing stale)."""
    await _setup(hass, aioclient_mock)
    aioclient_mock.get(MANIFEST_URL, exc=aiohttp.ClientConnectionError("down"))
    entity = _update_entity(hass)

    await entity.async_update()

    assert entity.latest_version is None
    assert _issue(hass, ISSUE_UPDATE_MANIFEST_UNREACHABLE) is None


# --------------------------------------------------------- entity: install --


async def test_install_e2e_success(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    fast_watch: None,
) -> None:
    """detected → install → progress → success, all mocked; the POST body is
    the manifest entry verbatim and the new version becomes installed."""
    await _setup(hass, aioclient_mock)
    register_manifest(aioclient_mock, manifest_payload())
    entity = _update_entity(hass)
    await entity.async_update()

    register_upgrade(
        aioclient_mock,
        status_payloads=[
            {"state": "downloading", "version": "0.2.0", "result": None},
            {"state": "upgrading", "version": "0.2.0", "result": None},
            {"state": "idle", "version": "0.2.0", "result": "ok", "error": None},
        ],
    )
    await hass.services.async_call(
        "update", "install", {"entity_id": entity.entity_id}, blocking=True
    )
    await hass.async_block_till_done()

    posts = [c for c in aioclient_mock.mock_calls if c[0].upper() == "POST"]
    assert len(posts) == 1
    assert str(posts[0][1]) == agent_url(UPGRADE_ENDPOINT)
    assert posts[0][2] == {"version": "0.2.0", "url": RELEASE_URL, "sha256": SHA256}

    assert entity.installed_version == "0.2.0"
    assert entity.in_progress is False
    assert entity.available
    state = hass.states.get(entity.entity_id)
    assert state is not None
    assert state.state == "off"  # installed == latest


async def test_install_rollback_surfaces_error_and_issue(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    fast_watch: None,
) -> None:
    """rolled_back: the service call raises, the repair issue appears once,
    the installed version stays."""
    await _setup(hass, aioclient_mock)
    register_manifest(aioclient_mock, manifest_payload())
    entity = _update_entity(hass)
    await entity.async_update()

    register_upgrade(
        aioclient_mock,
        status_payloads=[
            {"state": "downloading", "result": None},
            {"state": "rolling_back", "error": "selfcheck failed"},
            {"state": "idle", "result": "rolled_back", "error": "selfcheck failed"},
        ],
    )
    with pytest.raises(HomeAssistantError, match="rolled_back"):
        await hass.services.async_call(
            "update", "install", {"entity_id": entity.entity_id}, blocking=True
        )
    await hass.async_block_till_done()

    assert entity.installed_version == "0.1.0"
    assert entity.in_progress is False
    issue = _issue(hass, ISSUE_UPDATE_FAILED)
    assert issue is not None
    assert issue.severity is IssueSeverity.ERROR
    assert "selfcheck failed" in (issue.translation_placeholders or {})["detail"]


async def test_install_watch_deadline_surfaces_timeout(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A non-terminal agent hits the watch deadline: error + repair issue."""
    monkeypatch.setattr(update_module, "UPGRADE_POLL_SECONDS", 0.01)
    monkeypatch.setattr(update_module, "UPGRADE_WATCH_SECONDS", 0.05)
    await _setup(hass, aioclient_mock)
    register_manifest(aioclient_mock, manifest_payload())
    entity = _update_entity(hass)
    await entity.async_update()

    register_upgrade(aioclient_mock, status_payloads=[{"state": "downloading"}])
    with pytest.raises(HomeAssistantError, match="reported no result"):
        await hass.services.async_call(
            "update", "install", {"entity_id": entity.entity_id}, blocking=True
        )
    assert _issue(hass, ISSUE_UPDATE_FAILED) is not None


async def test_install_refuses_downgrade_below_min_integration(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """: downgrade below the release floor is refused, no POST."""
    await _setup(hass, aioclient_mock)
    register_manifest(
        aioclient_mock, manifest_payload("0.0.9", min_integration="0.1.0")
    )
    entity = _update_entity(hass)
    await entity.async_update()
    assert entity.latest_version == "0.0.9"

    with pytest.raises(HomeAssistantError, match="refusing downgrade"):
        await hass.services.async_call(
            "update", "install", {"entity_id": entity.entity_id}, blocking=True
        )
    assert not [c for c in aioclient_mock.mock_calls if c[0].upper() == "POST"]
    assert entity.installed_version == "0.1.0"
    assert entity.in_progress is False


async def test_downgrade_refusal_resets_in_progress_and_allows_next_install(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    fast_watch: None,
) -> None:
    """Refusal outside the service wrapper resets in_progress; next install runs."""
    await _setup(hass, aioclient_mock)
    register_manifest(
        aioclient_mock, manifest_payload("0.0.9", min_integration="0.1.0")
    )
    entity = _update_entity(hass)
    await entity.async_update()
    with pytest.raises(HomeAssistantError, match="refusing downgrade"):
        await entity.async_install(None, False)
    assert entity.in_progress is False

    aioclient_mock.clear_requests()
    register_manifest(aioclient_mock, manifest_payload("0.2.0"))
    await entity.async_update()
    assert entity.latest_version == "0.2.0"
    register_upgrade(aioclient_mock)
    await hass.services.async_call(
        "update", "install", {"entity_id": entity.entity_id}, blocking=True
    )
    await hass.async_block_till_done()
    assert entity.installed_version == "0.2.0"
    posts = [c for c in aioclient_mock.mock_calls if c[0].upper() == "POST"]
    assert len(posts) == 1
    assert posts[0][2]["version"] == "0.2.0"


async def test_install_malformed_status_is_retried_during_watch(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    fast_watch: None,
) -> None:
    """AgentPayloadError on one status poll continues to the success poll."""
    await _setup(hass, aioclient_mock)
    register_manifest(aioclient_mock, manifest_payload())
    entity = _update_entity(hass)
    await entity.async_update()

    aioclient_mock.post(
        agent_url(UPGRADE_ENDPOINT),
        status=202,
        json={"accepted": True, "version": "0.2.0", "state": "upgrading"},
    )
    url = URL(agent_url(UPGRADE_STATUS_ENDPOINT))
    aioclient_mock.get(
        agent_url(UPGRADE_STATUS_ENDPOINT),
        side_effect=_sequence(
            [
                AiohttpClientMockResponse(
                    method="get", url=url, status=200, text="{truncated"
                ),
                AiohttpClientMockResponse(
                    method="get",
                    url=url,
                    json={
                        "state": "idle",
                        "version": "0.2.0",
                        "result": "ok",
                        "error": None,
                    },
                ),
            ]
        ),
    )
    await entity.async_install(None, False)
    assert entity.installed_version == "0.2.0"
    assert entity.in_progress is False


async def test_install_status_401_signals_reauth(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    fast_watch: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A 401 on the status poll triggers the reauth hook and resets progress."""
    reauth = AsyncMock()
    monkeypatch.setattr(update_module, "async_trigger_reauth", reauth)
    await _setup(hass, aioclient_mock)
    register_manifest(aioclient_mock, manifest_payload())
    entity = _update_entity(hass)
    await entity.async_update()

    aioclient_mock.post(
        agent_url(UPGRADE_ENDPOINT),
        status=202,
        json={"accepted": True, "version": "0.2.0", "state": "upgrading"},
    )
    url = URL(agent_url(UPGRADE_STATUS_ENDPOINT))
    aioclient_mock.get(
        agent_url(UPGRADE_STATUS_ENDPOINT),
        side_effect=_sequence(
            [AiohttpClientMockResponse(method="get", url=url, status=401)]
        ),
    )
    with pytest.raises(HomeAssistantError, match="refused the upgrade status poll"):
        await entity.async_install(None, False)
    assert reauth.await_count == 1
    assert entity.in_progress is False


async def test_install_warns_and_proceeds_on_other_downgrade(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    fast_watch: None,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A downgrade without a declared floor proceeds (agent re-validates)."""
    await _setup(hass, aioclient_mock)
    register_manifest(aioclient_mock, manifest_payload("0.0.9"))
    entity = _update_entity(hass)
    await entity.async_update()

    register_upgrade(
        aioclient_mock,
        version="0.0.9",
        status_payloads=[{"state": "idle", "version": "0.0.9", "result": "ok"}],
    )
    with caplog.at_level(logging.WARNING, logger="custom_components.jolt.update"):
        await hass.services.async_call(
            "update", "install", {"entity_id": entity.entity_id}, blocking=True
        )
    assert any("downgrade" in r.getMessage() for r in caplog.records)
    assert entity.installed_version == "0.0.9"


@pytest.mark.parametrize(
    ("installed_semver", "target", "note"),
    [
        ("0.2.1", "0.2.0", "Same-minor downgrade"),  # 0.2 == 0.2: inside the coupling
        ("0.2.0", "0.1.5", "Cross-minor downgrade"),  # 0.1 != 0.2: called out
    ],
)
async def test_install_warn_note_classifies_minor_boundary(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    fast_watch: None,
    caplog: pytest.LogCaptureFixture,
    installed_semver: str,
    target: str,
    note: str,
) -> None:
    """The WARN note is the honest one — the agent
    re-verifies the release itself (sha256 + manifest), and the note
    classifies the downgrade against the contract same-minor coupling."""
    identity = {**IDENTITY, "agent": installed_semver, "agent_semver": installed_semver}
    await _setup(hass, aioclient_mock, identity=identity)
    register_manifest(aioclient_mock, manifest_payload(target))
    entity = _update_entity(hass)
    await entity.async_update()
    assert entity.latest_version == target

    register_upgrade(
        aioclient_mock,
        version=target,
        status_payloads=[{"state": "idle", "version": target, "result": "ok"}],
    )
    with caplog.at_level(logging.WARNING, logger="custom_components.jolt.update"):
        await hass.services.async_call(
            "update", "install", {"entity_id": entity.entity_id}, blocking=True
        )
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert any(note in message for message in warnings), warnings
    assert any("re-verifies" in message for message in warnings), warnings
    assert entity.installed_version == target


# ------------------------------------------------- entity: hand-back guard --


async def test_install_already_installed_version_is_noop(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    fast_watch: None,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Guard: ``async_install`` on the installed version is a no-op —
    no POST, entity state untouched, info-level note. Even a missed identity
    notice can no longer drive a reinstall loop."""
    await _setup(hass, aioclient_mock)
    register_manifest(aioclient_mock, manifest_payload())
    register_upgrade(aioclient_mock)
    entity = _update_entity(hass)
    await entity.async_update()
    await hass.services.async_call(
        "update", "install", {"entity_id": entity.entity_id}, blocking=True
    )
    await hass.async_block_till_done()
    assert entity.installed_version == "0.2.0"  # installed == latest now

    with caplog.at_level(logging.INFO, logger="custom_components.jolt.update"):
        await entity.async_install(None, False)
    await hass.async_block_till_done()

    posts = [c for c in aioclient_mock.mock_calls if c[0].upper() == "POST"]
    assert len(posts) == 1  # the no-op added nothing
    assert entity.in_progress is False
    assert entity.available
    assert any(
        r.levelno == logging.INFO and "already at" in r.getMessage()
        for r in caplog.records
    )


async def test_upgrade_then_stale_identity_never_reinstalls(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    fast_watch: None,
) -> None:
    """No-flap: upgrade → the stale pre-restart identity payload must
    not regress ``installed_version`` below the watch-confirmed target;
    once the refreshed identity lands, latest==installed ⇒ the auto-update
    decision re-stages NOTHING (the reinstall loop is dead on both halves:
    the guard holds the target, the check settles on equal versions)."""
    entry = await _setup(hass, aioclient_mock)
    register_manifest(aioclient_mock, manifest_payload())
    register_upgrade(aioclient_mock)
    entity = _update_entity(hass)
    await entity.async_update()
    assert entity.latest_version == "0.2.0"

    await hass.services.async_call(
        "update", "install", {"entity_id": entity.entity_id}, blocking=True
    )
    await hass.async_block_till_done()
    assert entity.installed_version == "0.2.0"

    # The stale pre-upgrade payload (what runtime.data holds until a
    # hello/notice refresh lands) may not drag the installed version back:
    entry.runtime_data.identity["agent_semver"] = "0.1.0"
    entity._handle_coordinator_update()
    assert entity.installed_version == "0.2.0"  # the watch-confirmed guard holds

    # The identity refresh lands (hello/notice → /identity re-read): sync
    # adopts the new payload and the guard clears with it.
    entry.runtime_data.identity["agent_semver"] = "0.2.0"
    entity._handle_coordinator_update()
    assert entity.installed_version == "0.2.0"

    # With auto-update armed, the next check settles on equal versions —
    # one POST for the whole scenario (0.2.0 is never re-staged).
    entity._auto_update = True  # the knob is init-snapshot; flip for the check
    await entity.async_update()
    await hass.async_block_till_done()
    posts = [c for c in aioclient_mock.mock_calls if c[0].upper() == "POST"]
    assert len(posts) == 1


async def test_identity_move_resyncs_latest_from_manifest(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Hand-back: an agent identity move re-validates ``latest`` from
    the manifest — fetch-only: the auto-install decision stays on the
    manifest-check timer, so an identity change never stages an install."""
    entry = await _setup(hass, aioclient_mock)
    register_manifest(aioclient_mock, manifest_payload("0.2.0"))
    entity = _update_entity(hass)
    await entity.async_update()
    assert entity.latest_version == "0.2.0"
    fetches_before = len(
        [c for c in aioclient_mock.mock_calls if str(c[1]) == MANIFEST_URL]
    )

    # The agent identity moves (an out-of-band version change re-resolves):
    entry.runtime_data.identity["agent_semver"] = "0.3.0"
    entity._handle_coordinator_update()
    assert entity.installed_version == "0.3.0"
    assert entity._identity_resync_task is not None
    await entity._identity_resync_task  # join the fetch-only resync

    assert entity.latest_version == "0.2.0"  # manifest re-read, still settled
    fetches_after = len(
        [c for c in aioclient_mock.mock_calls if str(c[1]) == MANIFEST_URL]
    )
    assert fetches_after > fetches_before  # the resync DID re-fetch
    assert not [c for c in aioclient_mock.mock_calls if c[0].upper() == "POST"]


async def test_watch_confirmed_guard_clears_on_catch_up(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """The guard is transitional: once the refreshed identity equals
    the watch-confirmed target it clears, and normal identity tracking
    resumes (a later identity move is adopted, not guarded)."""
    entry = await _setup(hass, aioclient_mock)
    register_manifest(aioclient_mock, manifest_payload())
    entity = _update_entity(hass)
    await entity.async_update()

    entity._on_upgrade_succeeded("0.2.0")  # the watch confirms the target
    assert entity.installed_version == "0.2.0"
    assert entity._watch_confirmed == "0.2.0"

    # Stale payload: rejected, guard stays armed.
    entity._handle_coordinator_update()
    assert entity.installed_version == "0.2.0"
    assert entity._watch_confirmed == "0.2.0"

    # Catch-up: adopted AND the guard clears in the same sync.
    entry.runtime_data.identity["agent_semver"] = "0.2.0"
    entity._handle_coordinator_update()
    assert entity._watch_confirmed is None

    # Tracking is live again: a lower identity is adopted (documented
    # caveat — an out-of-band downgrade moves the entity immediately).
    entry.runtime_data.identity["agent_semver"] = "0.1.5"
    entity._handle_coordinator_update()
    assert entity.installed_version == "0.1.5"


# ----------------------------------------------------- entity: auto-update --


async def test_auto_update_installs_inside_window(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    fast_watch: None,
) -> None:
    """auto_update on + window covering now: the manifest check installs."""
    await _setup(
        hass,
        aioclient_mock,
        options={
            CONF_AUTO_UPDATE: True,
            CONF_MAINTENANCE_WINDOW: _window_around(0.0),
        },
    )
    register_manifest(aioclient_mock, manifest_payload())
    register_upgrade(aioclient_mock)
    entity = _update_entity(hass)

    await entity.async_update()
    await hass.async_block_till_done()

    assert [c for c in aioclient_mock.mock_calls if c[0].upper() == "POST"], (
        "auto-update must have POSTed the upgrade"
    )
    assert entity.installed_version == "0.2.0"


async def test_auto_update_deferred_outside_window(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Outside the maintenance window: the check informs but never installs."""
    await _setup(
        hass,
        aioclient_mock,
        options={
            CONF_AUTO_UPDATE: True,
            CONF_MAINTENANCE_WINDOW: _window_around(12.0),
        },
    )
    register_manifest(aioclient_mock, manifest_payload())
    entity = _update_entity(hass)

    await entity.async_update()
    await hass.async_block_till_done()

    assert not [c for c in aioclient_mock.mock_calls if c[0].upper() == "POST"]
    assert entity.latest_version == "0.2.0"
    assert entity.installed_version == "0.1.0"


async def test_auto_update_never_downgrades(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Auto-update only moves forward: an older manifest entry changes nothing."""
    await _setup(
        hass,
        aioclient_mock,
        options={CONF_AUTO_UPDATE: True, CONF_MAINTENANCE_WINDOW: _window_around(0.0)},
    )
    register_manifest(aioclient_mock, manifest_payload("0.0.9"))
    entity = _update_entity(hass)

    await entity.async_update()
    await hass.async_block_till_done()

    assert not [c for c in aioclient_mock.mock_calls if c[0].upper() == "POST"]
    assert entity.installed_version == "0.1.0"


# ------------------------------------------------ entity: config + cadence --


async def test_dev_manifest_url_override(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """The options URL (a deployment artifact host) is the fetch target —
    the placeholder default is never touched."""
    dev_url = "https://updates.example.test/agent-manifest.json"
    await _setup(hass, aioclient_mock, options={CONF_UPDATE_MANIFEST_URL: dev_url})
    aioclient_mock.get(dev_url, json=manifest_payload())
    entity = _update_entity(hass)

    await entity.async_update()

    assert entity.latest_version == "0.2.0"
    fetched = [str(c[1]) for c in aioclient_mock.mock_calls if str(c[1]) == dev_url]
    assert fetched == [dev_url]
    assert not [
        c for c in aioclient_mock.mock_calls if str(c[1]) == DEFAULT_MANIFEST_URL
    ]


async def test_manifest_check_rides_the_interval_timer(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
) -> None:
    """No manual trigger: the scheduled check fires with the clock."""
    await _setup(hass, aioclient_mock, options={CONF_UPDATE_CHECK_INTERVAL: 300})
    register_manifest(aioclient_mock, manifest_payload())
    entity = _update_entity(hass)
    assert entity.latest_version is None

    freezer.tick(301)
    async_fire_time_changed(hass, utcnow() + timedelta(seconds=301))
    await hass.async_block_till_done()

    assert entity.latest_version == "0.2.0"


async def test_install_watch_covers_terminal_states_and_stage_logging(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    fast_watch: None,
) -> None:
    """The watch loop's remaining branches: the failed/rolled_back terminal
    wording, the non-dict status skip, and the stage-debug path."""
    await _setup(hass, aioclient_mock)
    register_manifest(aioclient_mock, manifest_payload())
    entity = _update_entity(hass)
    await entity.async_update()

    register_upgrade(
        aioclient_mock,
        status_payloads=[
            {"state": "downloading", "version": "0.2.0", "result": None},
            # a non-dict stage: skipped, polling continues
            "junk",
            # terminal failure with a detail string
            {
                "state": "idle",
                "version": "0.2.0",
                "result": "failed",
                "error": "stage2 smoke",
            },
        ],
    )
    with pytest.raises(HomeAssistantError, match="stage2 smoke"):
        await hass.services.async_call(
            "update", "install", {"entity_id": entity.entity_id}, blocking=True
        )
    await hass.async_block_till_done()

    assert _issue(hass, ISSUE_UPDATE_FAILED) is not None


async def test_install_auth_failure_surfaces_token_error(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    fast_watch: None,
) -> None:
    """401 on the upgrade POST: the token wording, no watch, no repair."""
    await _setup(hass, aioclient_mock)
    register_manifest(aioclient_mock, manifest_payload())
    entity = _update_entity(hass)
    await entity.async_update()

    register_upgrade(aioclient_mock, post_status=401, status_payloads=[])
    with pytest.raises(HomeAssistantError, match="rejected the token"):
        await hass.services.async_call(
            "update", "install", {"entity_id": entity.entity_id}, blocking=True
        )
    await hass.async_block_till_done()

    state = hass.states.get(entity.entity_id)
    assert state is not None  # survived; the error wording is logged
    assert _issue(hass, ISSUE_UPDATE_FAILED) is None  # auth ≠ update failure


def test_check_interval_nonfinite_falls_back_to_default() -> None:
    """inf/nan intervals are garbage — the default stands."""
    assert (
        resolve_check_interval({CONF_UPDATE_CHECK_INTERVAL: float("inf")})
        == DEFAULT_UPDATE_CHECK_INTERVAL_SECONDS
    )


def test_identity_guard_disarms_on_unparseable_confirmed() -> None:
    """A watch-confirm that will not parse: the guard resets, never wedges."""
    entity = update_module.JetsonAgentUpdate.__new__(update_module.JetsonAgentUpdate)
    entity._watch_confirmed = "junk"  # noqa: SLF001 — the seam
    assert entity._identity_ahead_of_confirmed("also junk") is True
    assert entity._watch_confirmed is None  # disarmed


async def test_install_no_release_and_reentrant_guard() -> None:
    """No manifest entry yet: install raises; in-flight install is a no-op."""
    from types import SimpleNamespace

    entity = update_module.JetsonAgentUpdate.__new__(update_module.JetsonAgentUpdate)
    entity._latest = None  # noqa: SLF001 — the seam
    entity._attr_in_progress = False
    with pytest.raises(HomeAssistantError, match="no release information"):
        await entity.async_install(None, False)

    entity._latest = SimpleNamespace(version="0.2.0")
    entity._attr_in_progress = True  # a cycle already running
    await entity.async_install(None, False)  # silent return, nothing staged


async def test_upgrade_post_transport_failure_surfaces_the_error(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    fast_watch: None,
) -> None:
    """A 500 on the upgrade POST: repair issue + the wrapped wording."""
    await _setup(hass, aioclient_mock)
    register_manifest(aioclient_mock, manifest_payload())
    entity = _update_entity(hass)
    await entity.async_update()

    register_upgrade(aioclient_mock, post_status=500, status_payloads=[])
    with pytest.raises(HomeAssistantError) as excinfo:
        await hass.services.async_call(
            "update", "install", {"entity_id": entity.entity_id}, blocking=True
        )
    await hass.async_block_till_done()
    assert excinfo.value.translation_key == "upgrade_request_failed"  # translatable
    assert _issue(hass, ISSUE_UPDATE_FAILED) is not None


def test_version_is_newer_uses_semver_comparator() -> None:
    """Entity state comparison delegates to compare_semver (prerelease order)."""
    entity = update_module.JetsonAgentUpdate.__new__(update_module.JetsonAgentUpdate)
    assert entity.version_is_newer("1.3.0-beta.10", "1.3.0-beta.2") is True
    assert entity.version_is_newer("1.3.0-beta.2", "1.3.0-beta.10") is False
    assert entity.version_is_newer("0.2.0", "0.1.0") is True
    assert entity.version_is_newer("0.1.0", "0.2.0") is False


async def test_release_notes_feature_returns_manifest_notes(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """RELEASE_NOTES is declared and returns the manifest notes text."""
    await _setup(hass, aioclient_mock)
    register_manifest(aioclient_mock, manifest_payload(with_notes=True))
    entity = _update_entity(hass)
    assert entity.supported_features & UpdateEntityFeature.RELEASE_NOTES
    assert await entity.async_release_notes() is None
    await entity.async_update()
    assert await entity.async_release_notes() == "Bugfix release"
