"""Unit tests for the poll transport: typed parsing, failure taxonomy,
backoff, and warning dedupe — all against a scripted ``AgentApi`` double."""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any
from unittest.mock import AsyncMock

import pytest
from homeassistant.helpers.update_coordinator import UpdateFailed

from custom_components.jolt import transport_poll
from custom_components.jolt.api import AgentAuthError, AgentPayloadError
from custom_components.jolt.const import STATUS_ENDPOINT
from custom_components.jolt.transport import (
    AgentSectionError,
    AgentSnapshot,
    AgentTransport,
    SectionErrorWarner,
    parse_status_payload,
)
from custom_components.jolt.transport_poll import PollTransport
from tests.helpers import DEVICE_ID, valid_status_payload

_LOGGER_NAME = "custom_components.jolt.transport_poll"


class FakeApi:
    """Scripted ``AgentApi`` double: ``handler(call_number)`` -> payload/raise."""

    def __init__(self, handler: Callable[[int], Any]) -> None:
        self._handler = handler
        self.calls = 0
        self.paths: list[str] = []
        self.params: list[Any] = []

    async def get_json(self, path: str, *, params: Any = None) -> Any:
        self.calls += 1
        self.paths.append(path)
        self.params.append(params)
        result = self._handler(self.calls)
        if isinstance(result, BaseException):
            raise result
        return result


def make_transport(
    handler: Callable[[int], Any],
    *,
    sections: str | None = None,
    warner: SectionErrorWarner | None = None,
) -> tuple[PollTransport, FakeApi, AsyncMock]:
    """Build a PollTransport over a FakeApi plus a reauth AsyncMock."""
    api = FakeApi(handler)
    reauth = AsyncMock()
    return (
        PollTransport(api=api, reauth=reauth, sections=sections, warner=warner),
        api,
        reauth,
    )


async def test_happy_path_typed_snapshot() -> None:
    """A valid payload becomes a typed snapshot; sections/errors verbatim."""
    payload = valid_status_payload()
    transport, api, reauth = make_transport(lambda n: payload)

    # The transport implements the shared interface.
    assert isinstance(transport, AgentTransport)

    snapshot = await transport.update_snapshot()

    assert api.paths == [STATUS_ENDPOINT]
    assert snapshot.agent == "0.1.0"
    assert snapshot.device_id == DEVICE_ID
    assert snapshot.uptime == 3600.5
    assert snapshot.interval == 1.0
    assert snapshot.capabilities["providers"] == ["jtop"]
    # Per-section null + errors preserved verbatim.
    assert snapshot.sections["cpu"] == {"total": {"user": 12.5}}
    assert snapshot.sections["gpu"] is None
    assert snapshot.errors["gpu"] == AgentSectionError(
        code="not_detected", message="gpu: not detected", retryable=False
    )
    reauth.assert_not_awaited()


async def test_unknown_sections_tolerated() -> None:
    """Forward compatibility: unknown section names pass through (filled/null)."""
    payload = valid_status_payload()
    payload["sections"]["future_zone"] = {"x": 1}
    payload["sections"]["mystery"] = None
    transport, _, _ = make_transport(lambda n: payload)

    snapshot = await transport.update_snapshot()

    assert snapshot.sections["future_zone"] == {"x": 1}
    assert snapshot.sections["mystery"] is None


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("uptime", -1.0),
        ("interval", 0),
        ("uptime", True),  # bools are not numbers
        ("uptime", 10**400),  # huge int: float() would overflow
        ("interval", 10**400),
        ("interval", float("inf")),
        ("uptime", float("nan")),
        ("agent", "1.2.3.4"),  # not X.Y.Z
        ("device_id", ""),
    ],
)
def test_parse_rejects_bad_meta(field: str, value: Any) -> None:
    """Parse+validate rejects contract violations exactly once, at the edge."""
    payload = valid_status_payload()
    payload["meta"][field] = value
    with pytest.raises(AgentPayloadError):
        parse_status_payload(payload)


def _drop_meta(payload: dict[str, Any]) -> dict[str, Any]:
    payload.pop("meta")
    return payload


def _sections_not_object(payload: dict[str, Any]) -> dict[str, Any]:
    payload["sections"] = []
    return payload


def _bad_error_entry(payload: dict[str, Any]) -> dict[str, Any]:
    payload["errors"]["gpu"]["retryable"] = "no"
    return payload


@pytest.mark.parametrize(
    "mutate",
    [_drop_meta, _sections_not_object, _bad_error_entry],
    ids=["no-meta", "sections-not-object", "bad-error-entry"],
)
async def test_malformed_payload_raises_and_warns_once_per_hour(
    mutate: Callable[[dict[str, Any]], dict[str, Any]], caplog: pytest.LogCaptureFixture
) -> None:
    """Malformed payloads fail the update and WARNING at most once per hour."""
    payload = mutate(valid_status_payload())
    transport, api, _ = make_transport(lambda n: payload)

    with caplog.at_level(logging.WARNING, logger=_LOGGER_NAME):
        with pytest.raises(UpdateFailed, match="malformed"):
            await transport.update_snapshot()
        first = sum("malformed" in r.getMessage() for r in caplog.records)

        with pytest.raises(UpdateFailed, match="malformed"):
            await transport.update_snapshot()
        second = sum("malformed" in r.getMessage() for r in caplog.records)

    assert first == 1
    assert second == 1  # deduped within the hour
    assert api.calls == 2  # both polls reached the api


async def test_section_errors_warn_deduped_per_section(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Section errors warn once per section per hour; the window expires."""
    clock = {"now": 1000.0}
    warner = SectionErrorWarner(
        logging.getLogger(_LOGGER_NAME), clock=lambda: clock["now"]
    )
    payload = valid_status_payload()
    payload["errors"]["cpu"] = {
        "code": "provider_down",
        "message": "jtop socket gone",
        "retryable": True,
    }
    transport, _, _ = make_transport(lambda n: payload, warner=warner)

    with caplog.at_level(logging.WARNING, logger=_LOGGER_NAME):
        await transport.update_snapshot()
        first = sum("unavailable" in r.getMessage() for r in caplog.records)

        await transport.update_snapshot()
        second = sum("unavailable" in r.getMessage() for r in caplog.records)

        clock["now"] += 3601  # past the dedupe window
        await transport.update_snapshot()
        third = sum("unavailable" in r.getMessage() for r in caplog.records)

    assert first == 2  # gpu + cpu
    assert second == 2  # deduped within the hour
    assert third == 4  # each section warns again after the window


async def test_401_triggers_reauth_once_per_episode() -> None:
    """401 dispatches the reauth hook once; a success resets the episode."""
    state = {"rejected": True}

    def handler(n: int) -> Any:
        return AgentAuthError("401") if state["rejected"] else valid_status_payload()

    transport, _, reauth = make_transport(handler)

    with pytest.raises(UpdateFailed, match="reauth"):
        await transport.update_snapshot()
    assert reauth.await_count == 1

    with pytest.raises(UpdateFailed, match="reauth"):
        await transport.update_snapshot()
    assert reauth.await_count == 1  # deduped while the token stays rejected

    state["rejected"] = False
    snapshot = await transport.update_snapshot()
    assert isinstance(snapshot, AgentSnapshot)

    state["rejected"] = True
    with pytest.raises(UpdateFailed, match="reauth"):
        await transport.update_snapshot()
    assert reauth.await_count == 2  # a new episode signals again


async def test_timeout_backoff_suppresses_and_recovers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Timeouts arm an exponential backoff; the network is quiesced inside it."""
    clock = {"now": 1000.0}
    monkeypatch.setattr(transport_poll, "monotonic", lambda: clock["now"])

    def handler(n: int) -> Any:
        return TimeoutError() if n == 1 else valid_status_payload()

    transport, api, _ = make_transport(handler)

    with pytest.raises(UpdateFailed):
        await transport.update_snapshot()
    assert api.calls == 1

    with pytest.raises(UpdateFailed, match="backing off"):
        await transport.update_snapshot()
    assert api.calls == 1  # suppressed inside the backoff window

    clock["now"] += 5.5  # window elapsed
    snapshot = await transport.update_snapshot()
    assert api.calls == 2
    assert isinstance(snapshot, AgentSnapshot)


async def test_backoff_is_capped(monkeypatch: pytest.MonkeyPatch) -> None:
    """Repeated timeouts grow the window exponentially but never past the cap."""
    clock = {"now": 0.0}
    monkeypatch.setattr(transport_poll, "monotonic", lambda: clock["now"])
    transport, _, _ = make_transport(lambda n: TimeoutError())

    for _ in range(8):
        clock["now"] += 120  # always past any armed window
        with pytest.raises(UpdateFailed):
            await transport.update_snapshot()

    remaining = transport._backoff_deadline - clock["now"]
    assert 0 < remaining <= transport_poll._BACKOFF_CAP_SECONDS


async def test_start_stop_are_noops() -> None:
    """The poll transport holds nothing persistent to arm/disarm."""
    transport, _, _ = make_transport(lambda n: valid_status_payload())
    await transport.start()
    await transport.stop()


async def test_sections_query_rides_the_status_request() -> None:
    """``?sections=`` narrows the poll; absent option sends no param at all.

    The configured selection is the integration's contract with the
    agent's canonical parser — no param means "everything", so the
    default-options entry keeps the full snapshot.
    """
    configured, api, _ = make_transport(
        lambda _n: valid_status_payload(), sections="cpu,health"
    )
    await configured.update_snapshot()
    assert api.params[-1] == {"sections": "cpu,health"}

    plain, api_plain, _ = make_transport(lambda _n: valid_status_payload())
    await plain.update_snapshot()
    assert api_plain.params[-1] is None
