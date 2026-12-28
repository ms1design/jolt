"""FX chain tests: entity > ECB > manual precedence,
the ECB daily parse (EUR-based → USD-based), the 24 h cache, the offline
stale-keep + backoff, and the identity short-circuit.

The ECB tests swap in a tiny fake transport (never the network, never
the resolver's own logic): everything under test — parse, cache, backoff,
stale-keep, precedence — runs for real.
"""

from __future__ import annotations

import time
from typing import Any

import aiohttp
import pytest
from homeassistant.core import HomeAssistant

from custom_components.jolt.fx import (
    FX_SOURCE_ECB,
    FX_SOURCE_ENTITY,
    FX_SOURCE_IDENTITY,
    FX_SOURCE_MANUAL,
    FxRate,
    FxResolver,
)

# The live-verified ECB daily shape (EUR-based; trimmed to two currencies).
ECB_XML = """<?xml version="1.0" encoding="UTF-8"?>
<gesmes:Envelope xmlns:gesmes="http://www.gesmes.org/xml/2002-08-01"
                 xmlns="http://www.ecb.int/vocabulary/2002-08-01/eurofxref">
  <gesmes:subject>Reference rates</gesmes:subject>
  <gesmes:Sender><gesmes:name>European Central Bank</gesmes:name></gesmes:Sender>
  <Cube>
    <Cube time="2026-12-15">
      <Cube currency="USD" rate="1.0733"/>
      <Cube currency="PLN" rate="4.2010"/>
    </Cube>
  </Cube>
</gesmes:Envelope>"""


# ------------------------------------------------------------ fake transport --


class _FakeResponse:
    def __init__(self, body: str) -> None:
        self.status = 200
        self._body = body

    async def text(self) -> str:
        return self._body


class _FakeCtx:
    def __init__(self, owner: _FakeEcb) -> None:
        self._owner = owner

    async def __aenter__(self) -> Any:
        if self._owner.error is not None:
            raise self._owner.error
        return _FakeResponse(self._owner.body or "")

    async def __aexit__(self, *exc: object) -> bool:
        return False


class _FakeEcb:
    """Stand-in for the aiohttp session: serves one canned ECB payload."""

    def __init__(
        self, body: str | None = ECB_XML, error: Exception | None = None
    ) -> None:
        self.body = body
        self.error = error
        self.calls = 0

    def get(self, url: str) -> _FakeCtx:
        self.calls += 1
        return _FakeCtx(self)


def _resolver(
    hass: HomeAssistant,
    session: Any,
    *,
    entity: str | None = None,
    rate: float | None = None,
) -> FxResolver:
    return FxResolver(hass, session, entity_option=entity, rate_option=rate)


# ---------------------------------------------------------------- identity --


async def test_usd_identity_short_circuits(hass: HomeAssistant) -> None:
    transport = _FakeEcb()
    resolver = _resolver(hass, transport, entity="sensor.fx", rate=2.0)
    assert await resolver.resolve("USD") == FxRate(1.0, FX_SOURCE_IDENTITY, None)
    # case/space tolerant
    assert await resolver.resolve(" usd ") == FxRate(1.0, FX_SOURCE_IDENTITY, None)
    # an empty currency never fetches either
    assert await resolver.resolve("") == FxRate(1.0, FX_SOURCE_IDENTITY, None)
    assert transport.calls == 0


# ------------------------------------------------------------------- ECB --


async def test_ecb_rates_convert_to_usd_basis(hass: HomeAssistant) -> None:
    transport = _FakeEcb()
    resolver = _resolver(hass, transport)
    pln = await resolver.resolve("PLN")
    assert pln.rate == pytest.approx(4.2010 / 1.0733)
    assert pln.source == FX_SOURCE_ECB
    assert pln.updated == "2026-12-15"
    # EUR is the TABLE's base currency — the feed lists no EUR row, so the
    # parser seeds it at 1.0: USD→EUR = 1.0 / rate_USD .
    eur = await resolver.resolve("EUR")
    assert eur.rate == pytest.approx(1.0 / 1.0733)
    assert eur.source == FX_SOURCE_ECB
    assert eur.updated == "2026-12-15"
    # The cache serves all of it from ONE table (USD-based): one fetch.
    assert transport.calls == 1


async def test_ecb_cache_serves_without_refetch(hass: HomeAssistant) -> None:
    transport = _FakeEcb()
    resolver = _resolver(hass, transport)
    first = await resolver.resolve("PLN")
    # A currency the fresh table lacks is unanswerable WITHOUT a refetch
    # (no hammering): the backoff stamp stays untouched.
    assert await resolver.resolve("JPY") == FxRate(None, None, None)
    assert resolver._next_attempt == 0.0  # noqa: SLF001 — test probe
    again = await resolver.resolve("PLN")
    assert again == first
    assert transport.calls == 1


async def test_ecb_offline_keeps_stale_then_backs_off(
    hass: HomeAssistant,
) -> None:
    transport = _FakeEcb()
    resolver = _resolver(hass, transport)
    stale = await resolver.resolve("PLN")
    assert stale is not None
    # Force the cache stale and break the feed: the stale rate keeps
    # serving and the next attempt backs off.
    resolver._fetched_at = time.monotonic() - 90000.0  # noqa: SLF001 — test probe
    transport.error = aiohttp.ClientConnectionError()
    kept = await resolver.resolve("PLN")
    assert kept == stale
    assert resolver._next_attempt > 0.0  # noqa: SLF001 — test probe


async def test_ecb_never_throws_on_garbage(hass: HomeAssistant) -> None:
    transport = _FakeEcb(body="<gesmes:Envelope>not really xml")
    resolver = _resolver(hass, transport)
    assert await resolver.resolve("PLN") == FxRate(None, None, None)
    assert resolver._next_attempt > 0.0  # noqa: SLF001 — backoff set
    # Transport errors take the SAME never-throw path.
    resolver2 = _resolver(hass, _FakeEcb(error=OSError("dns gone")))
    assert await resolver2.resolve("PLN") == FxRate(None, None, None)


async def test_ecb_requires_a_usd_row(hass: HomeAssistant) -> None:
    """Without USD in the table there is no basis — nothing is cached."""
    xml = ECB_XML.replace('<Cube currency="USD" rate="1.0733"/>', "")
    transport = _FakeEcb(body=xml)
    resolver = _resolver(hass, transport)
    assert await resolver.resolve("PLN") == FxRate(None, None, None)


# ---------------------------------------------------------- entity/manual --


async def test_entity_wins_over_everything(hass: HomeAssistant) -> None:
    hass.states.async_set("sensor.fx", "1.15")
    transport = _FakeEcb()  # if fetched, calls would count — entity must win
    resolver = _resolver(hass, transport, entity="sensor.fx", rate=9.0)
    rate = await resolver.resolve("PLN")
    assert rate.source == FX_SOURCE_ENTITY
    assert rate.rate == pytest.approx(1.15)
    assert rate.updated is not None  # the state's last_updated
    assert transport.calls == 0


async def test_entity_garbage_falls_through_to_manual(
    hass: HomeAssistant,
) -> None:
    hass.states.async_set("sensor.fx", "unavailable")
    transport = _FakeEcb(error=aiohttp.ClientConnectionError())
    resolver = _resolver(hass, transport, entity="sensor.fx", rate=1.15)
    rate = await resolver.resolve("PLN")
    assert rate == FxRate(1.15, FX_SOURCE_MANUAL, None)


async def test_entity_comma_decimal_pins_to_none(hass: HomeAssistant) -> None:
    """A comma-decimal state ("0,5" — some locales'
    sensors serve it) does NOT parse. ``float()`` rejects it, the entity
    rate degrades to ``None`` and the chain falls through (here: failing
    ECB → manual). PINNED as-is: comma ⇒ skipped, never silently
    misread; a valid dot-decimal is pinned by the winner test above."""
    hass.states.async_set("sensor.fx", "0,5")
    transport = _FakeEcb(error=aiohttp.ClientConnectionError())
    resolver = _resolver(hass, transport, entity="sensor.fx", rate=1.15)
    rate = await resolver.resolve("PLN")
    assert rate == FxRate(1.15, FX_SOURCE_MANUAL, None)
    assert transport.calls == 1  # the chain DID try the next source


async def test_manual_last_and_unresolvable_is_none(
    hass: HomeAssistant,
) -> None:
    transport = _FakeEcb(error=aiohttp.ClientConnectionError())
    resolver = _resolver(hass, transport)
    assert await resolver.resolve("PLN") == FxRate(None, None, None)
    # A negative manual rate is garbage — same honest unknown.
    resolver = _resolver(hass, transport, rate=-2.0)
    assert await resolver.resolve("PLN") == FxRate(None, None, None)


async def test_positive_and_manual_rate_guard_overflow(hass: HomeAssistant) -> None:
    """Huge ints and non-finite rates are rejected without raising."""
    from custom_components.jolt.fx import _positive

    huge = 10**400
    assert _positive(huge) is False
    assert _positive(-huge) is False
    assert _positive(float("inf")) is False
    assert _positive(float("nan")) is False
    assert _positive(True) is False
    assert _positive(1.5) is True
    resolver = _resolver(hass, _FakeEcb(body=""), rate=huge)
    assert await resolver.resolve("PLN") == FxRate(None, None, None)
