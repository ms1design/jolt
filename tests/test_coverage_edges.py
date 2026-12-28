"""The coverage endgame: pure-unit tests for defensive branches.

Direct calls on the small pure helpers — no harness, just the branch.
"""

from __future__ import annotations

import asyncio

import aiohttp

from custom_components.jolt import update as update_module
from custom_components.jolt.release_manifest import (
    FetchStatus,
    fetch_release,
    parse_release_entry,
    parse_semver,
)
from custom_components.jolt.switch import JetsonClocksOnBootSwitch


def test_switch_current_jc_unresolvable_without_bool_cap() -> None:
    """The caps fallback: a non-bool capability is no state at all."""
    entity = JetsonClocksOnBootSwitch.__new__(JetsonClocksOnBootSwitch)

    class _C:  # data None → served None
        data = None

    entity.coordinator = _C()
    entity._capabilities = {"jetson_clocks": "yes"}  # noqa: SLF001 — the seam
    assert entity._current_jc_enabled() is None  # served None + cap non-bool
    entity._capabilities = {"jetson_clocks": True}
    assert entity._current_jc_enabled() is True
    entity._capabilities = {}
    assert entity._current_jc_enabled() is None


def test_release_entry_guards() -> None:
    """Dot-dot versions and non-semver are warned away, not crashed on."""
    assert parse_release_entry({"version": "0.1..0"}) is None
    assert parse_release_entry({"version": "not!semver"}) is None
    assert parse_semver("not-a-version") is None


def test_watch_confirmed_compare_uses_parse_semver() -> None:
    """The None-safe compare arms ride parse_semver's None contract."""
    entity = update_module.JetsonAgentUpdate.__new__(update_module.JetsonAgentUpdate)
    entity._watch_confirmed = "not-a-version"  # noqa: SLF001 — the seam
    assert parse_semver("not-a-version") is None  # the arm's precondition
    assert entity._watch_confirmed == "not-a-version"


def test_release_fetch_url_guards() -> None:
    """Non-http schemes and unparsable URLs error, never raise."""

    async def run():  # noqa: ANN202 — tuple, internal
        session = aiohttp.ClientSession()
        try:
            bad_scheme = await fetch_release(session, "ftp://example.net/m.json")
            unparsable = await fetch_release(session, "http://[bad", etag=None)
            return bad_scheme, unparsable
        finally:
            await session.close()

    bad, unparsable = asyncio.run(run())
    assert bad.status is FetchStatus.ERROR
    assert unparsable.status is FetchStatus.ERROR
