"""USD→display-currency FX chain.

The litellm deployment prices are USD (the contract's own unit); the money
sensors render in the ENERGY PANEL's display currency. The chain resolves
USD→display with this precedence:

1. ``fx_entity`` option — an entity whose state IS the USD→display rate
   (the user's own source of truth wins);
2. the built-in **ECB daily** fetch (``eurofxref-daily.xml`` — keyless,
   EUR-based; USD→X = rate_X / rate_USD). Cached 24 h on the resolver;
   offline keeps the stale rate (stale-keep) and never throws;
3. ``fx_rate`` option — the manual rate.

Display currency == ``USD`` short-circuits to the identity (rate 1.0, no
fetch). Nothing resolvable → ``FxRate(None, ...)`` — the cloud/savings
sensors render ``unknown`` (an honest unknown, never a wrong number).

The fetch rides the ENTRY's client session — verified header-free (the
bearer token is per-request in ``JetsonApi``), so no credential ever egresses
to ecb.europa.eu. Failures back off for :data:`ECB_RETRY_SECONDS` before the
next attempt (an offline box must not hammer the feed every tick).
"""

from __future__ import annotations

import logging
import math
import time
from dataclasses import dataclass
from typing import Any
from xml.etree import ElementTree

import aiohttp
from homeassistant.core import HomeAssistant

from .const import ECB_FX_URL, FX_CACHE_TTL_SECONDS

_LOGGER = logging.getLogger(__name__)

# The ECB daily XML namespace (the rate cubes live under it; the gesmes
# envelope wrapper is irrelevant to the parse).
_ECB_NS = "{http://www.ecb.int/vocabulary/2002-08-01/eurofxref}"

# Failure backoff: after a failed fetch the next attempt waits this long
# (the stale cache keeps serving in between).
ECB_RETRY_SECONDS = 3600.0

# Source labels for ``FxRate.source``.
FX_SOURCE_IDENTITY = "identity"
FX_SOURCE_ENTITY = "entity"
FX_SOURCE_ECB = "ecb"
FX_SOURCE_MANUAL = "manual"


@dataclass(frozen=True, slots=True)
class FxRate:
    """One resolved USD→display-currency rate row.

    ``rate`` ``None`` means "not resolvable" (the cloud side stays unknown);
    ``updated`` is the rate's own timestamp (ECB rate date / entity
    ``last_updated``), never the fetch time.
    """

    rate: float | None
    source: str | None
    updated: str | None


class FxResolver:
    """Per-entry USD→display resolver; the ECB cache lives on the instance."""

    def __init__(
        self,
        hass: HomeAssistant,
        session: aiohttp.ClientSession,
        *,
        entity_option: str | None = None,
        rate_option: float | None = None,
    ) -> None:
        """Bind the chain's static inputs (options snapshot at setup)."""
        self._hass = hass
        self._session = session
        self._entity_id = (
            entity_option.strip() if isinstance(entity_option, str) else None
        )
        self._manual_rate = rate_option if _positive(rate_option) else None
        self._cache: dict[str, float] | None = None  # USD-based rates
        self._rate_date: str | None = None
        self._fetched_at = 0.0  # monotonic of the last SUCCESSFUL fetch
        self._next_attempt = 0.0  # monotonic earliest next fetch (backoff)

    async def resolve(self, currency: str) -> FxRate:
        """The USD→``currency`` rate, following the chain's precedence."""
        if (
            not isinstance(currency, str)
            or not currency.strip()
            or currency.strip().upper() == "USD"
        ):
            return FxRate(1.0, FX_SOURCE_IDENTITY, None)
        target = currency.strip().upper()
        entity_rate = self._entity_rate()
        if entity_rate is not None:
            return entity_rate
        ecb_rate = await self._ecb_rate(target)
        if ecb_rate is not None:
            return ecb_rate
        if self._manual_rate is not None:
            return FxRate(self._manual_rate, FX_SOURCE_MANUAL, None)
        return FxRate(None, None, None)

    def _entity_rate(self) -> FxRate | None:
        """(1) The user's FX entity — its state IS the USD→display rate."""
        if self._entity_id is None:
            return None
        state = self._hass.states.get(self._entity_id)
        if state is None:
            return None
        try:
            value = float(state.state)
        except TypeError, ValueError:
            return None
        if not _positive(value):
            return None
        return FxRate(value, FX_SOURCE_ENTITY, state.last_updated.isoformat())

    async def _ecb_rate(self, target: str) -> FxRate | None:
        """(2) The ECB daily table — fresh cache, fetch, or stale-keep.

        A fresh (< 24 h) cache answers WITHOUT re-fetching (a currency the
        table lacks is simply unanswerable — no hammering). Failures back
        off :data:`ECB_RETRY_SECONDS`; the stale cache keeps serving between
        attempts. Never throws.
        """
        now = time.monotonic()
        if self._cache is not None and now - self._fetched_at < FX_CACHE_TTL_SECONDS:
            return self._cached(target)
        if now < self._next_attempt:
            return self._cached(target)  # backoff: serve stale, else unknown
        fresh = await self._fetch_ecb()
        if fresh is None:
            self._next_attempt = now + ECB_RETRY_SECONDS
            return self._cached(target)  # stale-keep
        self._cache, self._rate_date = fresh
        self._fetched_at = time.monotonic()
        return self._cached(target)

    def _cached(self, target: str) -> FxRate | None:
        """One lookup into the (possibly stale) cache."""
        if self._cache is None:
            return None
        rate = self._cache.get(target)
        if rate is None or not _positive(rate):
            return None
        return FxRate(rate, FX_SOURCE_ECB, self._rate_date)

    async def _fetch_ecb(self) -> tuple[dict[str, float], str] | None:
        """Fetch + parse the ECB daily XML into USD-based rates.

        Returns ``(rates, rate_date)`` with rates USD→X (``rate_X /
        rate_USD`` — the table is EUR-based), or ``None`` on ANY failure
        (network, status, XML shape, missing USD) — the caller owns the
        backoff and the stale-keep.
        """
        try:
            async with self._session.get(ECB_FX_URL) as resp:
                if resp.status != 200:
                    _LOGGER.debug("ECB FX fetch answered %s", resp.status)
                    return None
                text = await resp.text()
        except Exception as err:  # noqa: BLE001 — the chain NEVER throws
            # Offline / DNS / TLS / harness-level failures all degrade the
            # same way: no fresh rate this round (the caller owns the
            # backoff and the stale-keep).
            _LOGGER.debug("ECB FX fetch failed: %s", err)
            return None
        try:
            root = ElementTree.fromstring(text)
        except ElementTree.ParseError:
            _LOGGER.debug("ECB FX body is not valid XML")
            return None
        rates: dict[str, float] = {}
        rate_date = ""
        for cube in root.iter(f"{_ECB_NS}Cube"):
            time_attr = cube.get("time")
            if time_attr:
                rate_date = time_attr
            code = cube.get("currency")
            raw = cube.get("rate")
            if not isinstance(code, str) or not isinstance(raw, str):
                continue
            try:
                value = float(raw)
            except ValueError:
                continue
            if math.isfinite(value) and value > 0.0:
                rates[code.strip().upper()] = value
        # EUR IS the table's base currency — the feed lists no EUR row, so
        # seed it (USD→EUR = 1.0 / rate_USD; EUR-display devices would
        # otherwise never resolve from this leg).
        rates["EUR"] = 1.0
        usd = rates.get("USD")
        if usd is None or not rate_date:
            return None
        return ({code: rate / usd for code, rate in rates.items()}, rate_date)


def _positive(value: Any) -> bool:
    """True for a finite positive number (bools excluded)."""
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return False
    try:
        number = float(value)
    except OverflowError:
        return False
    return math.isfinite(number) and number > 0.0


__all__ = [
    "ECB_RETRY_SECONDS",
    "FX_SOURCE_ECB",
    "FX_SOURCE_ENTITY",
    "FX_SOURCE_IDENTITY",
    "FX_SOURCE_MANUAL",
    "FxRate",
    "FxResolver",
]
