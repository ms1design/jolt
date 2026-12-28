"""Poll transport: ``GET /api/v1/status`` on every coordinator tick.

v1 ships polling; the SSE transport slots in beside it
without entity changes. The coordinator's timer drives ``update_snapshot`` —
``start``/``stop`` are no-ops here.

Failure taxonomy (/):

- 401 -> the reauth hook (injected at wiring time from ``__init__``),
  deduped until the next successful snapshot;
- timeouts / connection errors -> retryable: exponential backoff suppresses
  the next network calls;
- malformed payload / per-section ``errors`` -> WARNING, deduped to once per
  hour per section (``payload`` is the dedupe key for whole-payload failures).

All failures surface as ``UpdateFailed`` so the coordinator marks the update
failed without config-entry churn.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from time import monotonic

import aiohttp
from homeassistant.helpers.update_coordinator import UpdateFailed

from .api import AgentApi, AgentAuthError, AgentHttpError, AgentPayloadError
from .const import STATUS_ENDPOINT
from .transport import AgentSnapshot, SectionErrorWarner, parse_status_payload

_LOGGER = logging.getLogger(__name__)

# Exponential backoff after timeouts (retryable errors back off; one-way).
_BACKOFF_BASE_SECONDS = 5.0
_BACKOFF_CAP_SECONDS = 60.0

# The reauth hook (``async_trigger_reauth(hass, entry)``), bound by
# ``__init__`` at wiring time so this module stays free of import cycles.
ReauthTrigger = Callable[[], Awaitable[None]]


class PollTransport:
    """Polls the agent's status endpoint through an ``AgentApi``."""

    def __init__(
        self,
        api: AgentApi,
        *,
        reauth: ReauthTrigger,
        sections: str | None = None,
        warner: SectionErrorWarner | None = None,
    ) -> None:
        self._api = api
        self._reauth = reauth
        self._sections = sections
        self._timeout_streak = 0
        self._backoff_deadline = 0.0
        self._reauth_pending = False
        # Shared deduped-warning mechanism; injectable for tests.
        self._warner = warner if warner is not None else SectionErrorWarner(_LOGGER)

    async def start(self) -> None:
        """Arm the poll loop — no-op: the coordinator's timer drives polls."""

    async def stop(self) -> None:
        """Disarm — no-op: the poll transport holds nothing persistent."""

    async def update_snapshot(self) -> AgentSnapshot:
        """Fetch and validate one status snapshot; raise on any failure."""
        if monotonic() < self._backoff_deadline:
            raise UpdateFailed("backing off after repeated timeouts")
        try:
            snapshot = parse_status_payload(
                await self._api.get_json(
                    STATUS_ENDPOINT,
                    params={"sections": self._sections} if self._sections else None,
                )
            )
        except AgentAuthError:
            await self._handle_auth_error()
            raise UpdateFailed("agent rejected the token; reauth started") from None
        except AgentPayloadError as err:
            self._warner.warn_deduped(
                "payload", "malformed agent status payload: %s", err
            )
            raise UpdateFailed(f"malformed status payload: {err}") from err
        except AgentHttpError as err:
            raise UpdateFailed(str(err)) from err
        except (TimeoutError, aiohttp.ClientError) as err:
            self._arm_backoff()
            raise UpdateFailed(f"status request failed: {err}") from err

        # Success resets the retry/backoff state.
        self._timeout_streak = 0
        self._backoff_deadline = 0.0
        self._reauth_pending = False
        self._warner.warn_section_errors(snapshot)
        return snapshot

    async def _handle_auth_error(self) -> None:
        """Signal the reauth hook once per auth-error episode."""
        if self._reauth_pending:
            return
        self._reauth_pending = True
        await self._reauth()

    def _arm_backoff(self) -> None:
        """Suppress network calls for an exponentially growing window."""
        self._timeout_streak += 1
        delay = min(
            _BACKOFF_BASE_SECONDS * 2 ** (self._timeout_streak - 1),
            _BACKOFF_CAP_SECONDS,
        )
        self._backoff_deadline = monotonic() + delay
