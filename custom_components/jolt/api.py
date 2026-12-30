"""Authed HTTP client for one Jetson agent — API v1.

Owns the request timeout contract (agent requests use the options-resolved
timeout, defaults connect 5 s / response 10 s) and the per-entry client
session: exactly ONE session per config entry, created from
``async_setup_entry`` and closed by HA's auto-cleanup on unload. Transports
(``transport_poll``, ``transport_sse``) issue requests through
``JetsonApi`` and never touch the session themselves — reuse, don't duplicate.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from typing import Any, Protocol, runtime_checkable

import aiohttp
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_create_clientsession

from .const import (
    API_V1_PREFIX,
    CONF_TIMEOUT_CONNECT,
    CONF_TIMEOUT_RESPONSE,
    MAX_REQUEST_TIMEOUT_SECONDS,
    MIN_REQUEST_TIMEOUT_SECONDS,
    SERVICES_ENDPOINT,
    SERVICES_OPTIONS_ENDPOINT,
    TIMEOUT_CONNECT_SECONDS,
    TIMEOUT_RESPONSE_SECONDS,
    UPGRADE_ENDPOINT,
)

# Default timeout for every agent request: 5 s to connect, 10 s for the
# whole response.
API_TIMEOUT = aiohttp.ClientTimeout(
    connect=TIMEOUT_CONNECT_SECONDS, total=TIMEOUT_RESPONSE_SECONDS
)


class AgentAuthError(Exception):
    """The agent rejected the stored token (HTTP 401) — reauth territory."""


class AgentHttpError(Exception):
    """The agent answered with an unexpected HTTP status."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


class AgentPayloadError(Exception):
    """The response body violates the v1 contract (``schema/agent-v1.json``)."""


@runtime_checkable
class AgentApi(Protocol):
    """The HTTP surface transports depend on (dependency inversion)."""

    async def get_json(
        self, path: str, *, params: Mapping[str, str] | None = None
    ) -> Any:
        """GET ``path`` and return the decoded JSON body."""
        ...


def _timeout_seconds(options: Mapping[str, Any], key: str, default: float) -> float:
    """Resolve one timeout option, clamped into the documented 1–60 s band."""
    raw = options.get(key, default)
    try:
        value = float(raw)
    except OverflowError, TypeError, ValueError:
        return default
    if not math.isfinite(value):
        return default
    return max(MIN_REQUEST_TIMEOUT_SECONDS, min(MAX_REQUEST_TIMEOUT_SECONDS, value))


def resolve_request_timeout(options: Mapping[str, Any]) -> aiohttp.ClientTimeout:
    """Build the entry's request timeout from the options (clamped)."""
    return aiohttp.ClientTimeout(
        connect=_timeout_seconds(
            options, CONF_TIMEOUT_CONNECT, TIMEOUT_CONNECT_SECONDS
        ),
        total=_timeout_seconds(
            options, CONF_TIMEOUT_RESPONSE, TIMEOUT_RESPONSE_SECONDS
        ),
    )


def resolve_connect_timeout(options: Mapping[str, Any]) -> float:
    """Resolve only the connect timeout option (for long-lived streams)."""
    return _timeout_seconds(options, CONF_TIMEOUT_CONNECT, TIMEOUT_CONNECT_SECONDS)


def create_agent_session(hass: HomeAssistant) -> aiohttp.ClientSession:
    """Create the entry's client session with the default session timeout.

    Agent requests pass the options-resolved timeout explicitly per call, so
    the option never changes the timeout of non-agent requests sharing this
    session (ECB FX, release manifest). ``auto_cleanup`` is HA's contract:
    the session closes when the entry unloads — transports must never close
    it themselves.
    """
    return async_create_clientsession(hass, timeout=API_TIMEOUT)


class JetsonApi:
    """Authed client for one agent's v1 API (one config entry)."""

    def __init__(
        self,
        *,
        session: aiohttp.ClientSession,
        host: str,
        port: int,
        token: str,
        timeout: aiohttp.ClientTimeout | None = None,
    ) -> None:
        self._session = session
        self._base_url = f"http://{host}:{port}"
        self._headers = {"Authorization": f"Bearer {token}"}
        self._timeout = timeout or API_TIMEOUT

    async def get_json(
        self, path: str, *, params: Mapping[str, str] | None = None
    ) -> Any:
        """GET ``path`` with the bearer token and decode the JSON body.

        Raises:
        AgentAuthError: 401 — the token was rejected (reauth flow).
        AgentHttpError: any other non-200 status.
        AgentPayloadError: 200, but the body is not decodable JSON.

        Timeouts and connection errors propagate to the caller, which owns
        retry classification.
        """
        async with self._session.get(
            f"{self._base_url}{path}",
            headers=self._headers,
            params=params,
            timeout=self._timeout,
        ) as resp:
            if resp.status == 401:
                raise AgentAuthError(
                    f"agent at {self._base_url} rejected the token (401)"
                )
            if resp.status != 200:
                raise AgentHttpError(
                    resp.status, f"agent returned HTTP {resp.status} for {path}"
                )
            try:
                return await resp.json()
            except (aiohttp.ClientError, ValueError) as err:
                raise AgentPayloadError(f"undecodable response body: {err}") from err

    async def get_services(self) -> Any:
        """GET ``/api/v1/services`` — the agent's cached inference scan .

        The route serves the last probe snapshot; the error
        taxonomy of :meth:`get_json` applies unchanged.
        """
        return await self.get_json(SERVICES_ENDPOINT)

    async def post_services_options(self, payload: Mapping[str, Any]) -> Any:
        """POST ``/api/v1/services/options`` — push the services options block:
        the agent merges it into its probe matrix (the SAME
        ``apply_options`` implementation its CLI drives) and answers with the
        fresh scan payload.

        An older agent without the route answers 404 → :class:`AgentHttpError`;
        callers degrade (the extra ports simply are not scanned yet).
        """
        async with self._session.post(
            f"{self._base_url}{SERVICES_OPTIONS_ENDPOINT}",
            headers=self._headers,
            json=dict(payload),
            timeout=self._timeout,
        ) as resp:
            if resp.status == 401:
                raise AgentAuthError(
                    f"agent at {self._base_url} rejected the token (401)"
                )
            if resp.status != 200:
                raise AgentHttpError(
                    resp.status,
                    f"agent returned HTTP {resp.status} for services options",
                )
            try:
                return await resp.json()
            except (aiohttp.ClientError, ValueError) as err:
                raise AgentPayloadError(
                    f"undecodable services-options reply: {err}"
                ) from err

    async def get_control_state(self, control: str) -> Any:
        """GET ``/api/v1/control/{control}`` — persisted control state.

        The read-back route serves the
        jetson_clocks boot flag: ``{"boot": bool, "applies_after_s": int}``.
        An agent that pre-dates the route answers 404 → :class:`AgentHttpError`;
        callers degrade (the control entities' ack path stays authoritative).
        """
        return await self.get_json(f"{API_V1_PREFIX}/control/{control}")

    async def post_control(
        self, control: str, payload: Mapping[str, Any]
    ) -> dict[str, Any]:
        """POST ``/api/v1/control/{control}`` and return the 202 ack envelope .

        The agent answers every accepted control request with
        ``{accepted, control, request_id, journal_id, ...}`` (HTTP 202); any
        other status is a problem+json ``{code, message, retryable}``.

        Raises:
        AgentAuthError: 401 — the token was rejected (reauth flow).
        AgentHttpError: any other non-202 status; the message carries the
            agent's problem+json ``code``/``message`` when present.
        AgentPayloadError: 202, but the ack body is not a JSON object.

        Timeouts and connection errors propagate to the caller, which owns
        the classification (control entities surface them as errors).
        """
        async with self._session.post(
            f"{self._base_url}{API_V1_PREFIX}/control/{control}",
            headers=self._headers,
            json=dict(payload),
            timeout=self._timeout,
        ) as resp:
            if resp.status == 401:
                raise AgentAuthError(
                    f"agent at {self._base_url} rejected the token (401)"
                )
            if resp.status != 202:
                raise AgentHttpError(
                    resp.status, await _problem_message(resp, f"control '{control}'")
                )
            try:
                ack = await resp.json()
            except (aiohttp.ClientError, ValueError) as err:
                raise AgentPayloadError(f"undecodable control ack: {err}") from err
            if not isinstance(ack, dict):
                raise AgentPayloadError("control ack is not a JSON object")
            return ack

    async def post_upgrade(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        """POST ``/api/v1/upgrade`` — stage an agent self-upgrade .

        The agent answers every accepted request with
        ``{accepted, version, request_id, state: "upgrading"}`` (HTTP 202) and
        re-verifies the sha256 agent-side (trust chain). While a
        staging run is active every OTHER v1 route answers 503 ``upgrading`` —
        the upgrade + status routes stay exempt, so the status poll below keeps
        working through the whole cycle.

        Raises:
        AgentAuthError: 401 — the token was rejected (reauth flow).
        AgentHttpError: any other non-202 status (400 bad_request, 409
            state_conflict while one run is already in flight); the message
            carries the agent's problem+json ``code``/``message`` when present.
        AgentPayloadError: 202, but the ack body is not a JSON object.
        """
        async with self._session.post(
            f"{self._base_url}{UPGRADE_ENDPOINT}",
            headers=self._headers,
            json=dict(payload),
            timeout=self._timeout,
        ) as resp:
            if resp.status == 401:
                raise AgentAuthError(
                    f"agent at {self._base_url} rejected the token (401)"
                )
            if resp.status != 202:
                raise AgentHttpError(
                    resp.status, await _problem_message(resp, "upgrade")
                )
            try:
                ack = await resp.json()
            except (aiohttp.ClientError, ValueError) as err:
                raise AgentPayloadError(f"undecodable upgrade ack: {err}") from err
            if not isinstance(ack, dict):
                raise AgentPayloadError("upgrade ack is not a JSON object")
            return ack


async def _problem_message(resp: aiohttp.ClientResponse, what: str) -> str:
    """Describe a non-202 answer; problem+json ``message`` when present.

    ``what`` names the request in the wording (``control '<name>'`` /
    ``upgrade``) — the control phrasing is the historical one, byte-identical.
    """
    fallback = f"agent returned HTTP {resp.status} for {what}"
    try:
        body = await resp.json(content_type=None)
    except aiohttp.ClientError, ValueError:
        return fallback
    if not isinstance(body, dict):
        return fallback
    code = body.get("code")
    message = body.get("message")
    if isinstance(message, str) and message:
        prefix = f"{code}: " if isinstance(code, str) and code else ""
        return f"agent returned HTTP {resp.status} for {what} — {prefix}{message}"
    return fallback
