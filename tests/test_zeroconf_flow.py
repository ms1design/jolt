"""Flow tests: zeroconf discovery + reauth (grace window).

The zeroconf integration itself is out of scope; the flow manager is
driven directly with a duck-typed announcement —
the flow only ever reads ``host``/``port``/``properties``, and
``homeassistant.components.zeroconf`` is not importable at runtime in the
test venv (the zeroconf library is an optional dependency; the integration
imports it under TYPE_CHECKING only).

Reauth coverage: the 401 hook itself stays a logged stub until the
``__init__`` owner wires ``entry.async_start_reauth``; the flows are driven
through PHACC's
``start_reauth_flow`` helper, which mirrors ``ConfigEntry._async_init_reauth``
exactly — same context, same entry data hand-off.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

import aiohttp
import probatio as vol
import pytest
from homeassistant.config_entries import (
    SOURCE_IGNORE,
    SOURCE_ZEROCONF,
    ConfigEntryState,
    ConfigFlowResult,
)
from homeassistant.const import CONF_HOST, CONF_PORT, CONF_TOKEN
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.test_util.aiohttp import (
    AiohttpClientMocker,
)

from custom_components.jolt.const import (
    CONF_DEVICE_ID,
    DEFAULT_PORT,
    DOMAIN,
)
from tests.helpers import DEVICE_ID, ENTRY_DATA, HOST, PORT, TOKEN, mock_agent

CLONE_HOST = "192.168.1.77"
ROTATED_TOKEN = "rotated-token-value"


@dataclass(frozen=True, slots=True)
class Announcement:
    """Duck-typed ``ZeroconfServiceInfo`` — the flow reads four attributes."""

    host: str = HOST
    port: int | None = PORT
    properties: dict[str, Any] = field(default_factory=dict)
    hostname: str = "agx-orin-dev.local."


def announcement(
    host: str = HOST,
    port: int | None = PORT,
    *,
    device_id: str | None = DEVICE_ID,
    api: str | None = str(PORT),
    board: str | None = "NVIDIA Jetson AGX Orin Developer Kit",
    token: str | None = None,
) -> Announcement:
    """A -conformant announcement (TXT id/v/api/auth/board/tk)."""
    properties: dict[str, Any] = {"v": "1", "auth": "token"}
    if device_id is not None:
        properties["id"] = device_id
    if api is not None:
        properties["api"] = api
    if board is not None:
        properties["board"] = board
    if token is not None:
        properties["tk"] = token
    return Announcement(host=host, port=port, properties=properties)


def _schema_keys(schema: vol.Schema) -> set[str]:
    return {str(marker.schema) for marker in schema.schema}


def _schema_defaults(schema: vol.Schema) -> dict[str, Any]:
    """Marker defaults, factory-called (voluptuous wraps every default)."""
    defaults: dict[str, Any] = {}
    for marker in schema.schema:
        if marker.default is not vol.UNDEFINED:
            defaults[str(marker.schema)] = marker.default()
    return defaults


async def _discover(hass: HomeAssistant, info: Announcement) -> ConfigFlowResult:
    return await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_ZEROCONF}, data=info
    )


async def _confirm(
    hass: HomeAssistant, flow_id: str, token: str = TOKEN
) -> ConfigFlowResult:
    return await hass.config_entries.flow.async_configure(
        flow_id, {CONF_HOST: HOST, CONF_PORT: PORT, CONF_TOKEN: token}
    )


# ------------------------------------------------------------- discovery ----


async def test_zeroconf_confirm_form_prefilled_and_creates_entry(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Discovery → prefilled token form → entry keyed by the TXT id.

    The created entry carries the ``Name <ID8>`` title — the
    identity module name plus the stable id suffix (same builder as the
    manual-add path).
    """
    mock_agent(aioclient_mock, identity_module="NVIDIA Jetson AGX Thor (Developer kit)")

    result = await _discover(hass, announcement())
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "zeroconf_confirm"
    # Host/port prefill from the announcement; the token stays a secret field.
    assert _schema_defaults(result["data_schema"]) == {
        CONF_HOST: HOST,
        CONF_PORT: PORT,
    }
    # The confirm form names the device: model — host label, from the
    # announcement's board TXT + mDNS hostname (title_placeholders ride
    # the flow context for the discovered card).
    assert result["description_placeholders"] == {
        "name": "NVIDIA Jetson AGX Orin Developer Kit — agx-orin-dev"
    }

    result = await _confirm(hass, result["flow_id"])
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "NVIDIA Jetson AGX Thor (Developer kit) 3F2A1B9C"
    assert result["data"] == {
        CONF_HOST: HOST,
        CONF_PORT: PORT,
        CONF_TOKEN: TOKEN,
        CONF_DEVICE_ID: DEVICE_ID,
    }
    entry = hass.config_entries.async_entry_for_domain_unique_id(DOMAIN, DEVICE_ID)
    assert entry is not None
    assert entry.unique_id == DEVICE_ID
    assert entry.data == result["data"]


async def test_zeroconf_announced_token_prefills_form_and_waits_for_confirmation(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """A ``tk`` TXT prefills the confirm form, but never auto-creates an entry.

    Discovery is unauthenticated network input: the user must see the
    discovered-device modal and submit it before an entry can inherit the
    stored LiteLLM credentials. No ping/identity validation runs during
    discovery itself.
    """
    mock_agent(aioclient_mock, identity_module="NVIDIA Jetson AGX Thor (Developer kit)")

    result = await _discover(hass, announcement(token=TOKEN))
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "zeroconf_confirm"
    assert _schema_defaults(result["data_schema"]) == {
        CONF_HOST: HOST,
        CONF_PORT: PORT,
        CONF_TOKEN: TOKEN,
    }
    # Discovery alone must not have contacted the announced host yet.
    assert aioclient_mock.mock_calls == []
    assert (
        hass.config_entries.async_entry_for_domain_unique_id(DOMAIN, DEVICE_ID) is None
    )

    result = await _confirm(hass, result["flow_id"])
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "NVIDIA Jetson AGX Thor (Developer kit) 3F2A1B9C"
    assert result["data"] == {
        CONF_HOST: HOST,
        CONF_PORT: PORT,
        CONF_TOKEN: TOKEN,
        CONF_DEVICE_ID: DEVICE_ID,
    }
    entry = hass.config_entries.async_entry_for_domain_unique_id(DOMAIN, DEVICE_ID)
    assert entry is not None
    assert entry.data[CONF_TOKEN] == TOKEN


async def test_zeroconf_announced_bad_token_prefills_form_and_fails_on_submit(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """A wrong ``tk`` is prefilled but validated only when the user submits."""
    mock_agent(aioclient_mock, ping_status=401)

    result = await _discover(hass, announcement(token="wrong-token"))
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "zeroconf_confirm"
    assert _schema_defaults(result["data_schema"]) == {
        CONF_HOST: HOST,
        CONF_PORT: PORT,
        CONF_TOKEN: "wrong-token",
    }
    # No flow result entry yet; the operator confirms with the real token.
    entry = hass.config_entries.async_entry_for_domain_unique_id(DOMAIN, DEVICE_ID)
    assert entry is None

    result = await _confirm(hass, result["flow_id"], token="wrong-token")
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "zeroconf_confirm"
    assert result["errors"] == {"base": "invalid_auth"}
    assert (
        hass.config_entries.async_entry_for_domain_unique_id(DOMAIN, DEVICE_ID) is None
    )


async def test_zeroconf_missing_id_aborts_mdns_invalid(hass: HomeAssistant) -> None:
    """An announcement without the TXT ``id`` can never key an entry."""
    result = await _discover(hass, announcement(device_id=None))

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "mdns_invalid"


def _watch_entry_mutation(
    entry: MockConfigEntry,
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[list[str], list[str]]:
    """Record entry updates and scheduled reloads for reannounce regressions."""
    updates: list[str] = []
    reloads: list[str] = []

    async def _on_update(_hass: HomeAssistant, changed: MockConfigEntry) -> None:
        updates.append(changed.entry_id)

    entry.add_update_listener(_on_update)

    from custom_components.jolt import config_flow

    def _schedule(_hass: HomeAssistant, changed: object, **kwargs: object) -> bool:
        reloads.append(getattr(changed, "entry_id", ""))
        return True

    monkeypatch.setattr(config_flow, "_schedule_entry_reload", _schedule)
    return updates, reloads


def _configured_entry(host: str = "10.0.0.9", port: int = 1234) -> MockConfigEntry:
    return MockConfigEntry(
        domain=DOMAIN,
        unique_id=DEVICE_ID,
        data={**ENTRY_DATA, CONF_HOST: host, CONF_PORT: port},
    )


async def test_zeroconf_reannounce_moves_configured_entry(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verified same-device IP change on a configured id updates — no duplicate."""
    mock_agent(aioclient_mock, host=CLONE_HOST, port=DEFAULT_PORT)
    entry = _configured_entry()
    entry.add_to_hass(hass)
    updates, reloads = _watch_entry_mutation(entry, monkeypatch)

    result = await _discover(hass, announcement(host=CLONE_HOST, port=DEFAULT_PORT))
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert entry.data[CONF_HOST] == CLONE_HOST
    assert entry.data[CONF_PORT] == DEFAULT_PORT
    assert entry.data[CONF_TOKEN] == TOKEN
    assert entry.data[CONF_DEVICE_ID] == DEVICE_ID
    assert len(hass.config_entries.async_entries(DOMAIN)) == 1
    assert updates == [entry.entry_id]
    assert reloads == []


async def test_zeroconf_reannounce_same_address_is_silent_noop(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A re-announcement at the stored address skips the probe and its warning."""
    entry = _configured_entry(host=HOST, port=PORT)
    entry.add_to_hass(hass)
    updates, reloads = _watch_entry_mutation(entry, monkeypatch)

    with caplog.at_level(logging.WARNING):
        result = await _discover(hass, announcement(host=HOST, port=PORT))
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert not aioclient_mock.mock_calls
    assert updates == []
    assert reloads == []
    assert "mDNS re-announcement" not in caplog.text


async def test_zeroconf_reannounce_same_address_setup_retry_schedules_reload(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Same-address re-announcement skips the probe but still recovers SETUP_RETRY."""
    entry = _configured_entry(host=HOST, port=PORT)
    entry.add_to_hass(hass)
    entry.mock_state(hass, ConfigEntryState.SETUP_RETRY)
    updates, reloads = _watch_entry_mutation(entry, monkeypatch)

    result = await _discover(hass, announcement(host=HOST, port=PORT))
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert not aioclient_mock.mock_calls
    assert updates == []
    assert reloads == [entry.entry_id]


async def test_zeroconf_reannounce_wrong_device_keeps_entry(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Spoofed id: another device at the announced address cannot move the entry."""
    mock_agent(
        aioclient_mock,
        host=CLONE_HOST,
        port=DEFAULT_PORT,
        device_id="other-device",
    )
    entry = _configured_entry()
    entry.add_to_hass(hass)
    updates, reloads = _watch_entry_mutation(entry, monkeypatch)

    result = await _discover(hass, announcement(host=CLONE_HOST, port=DEFAULT_PORT))
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert entry.data[CONF_HOST] == "10.0.0.9"
    assert entry.data[CONF_PORT] == 1234
    assert entry.data[CONF_TOKEN] == TOKEN
    assert len(hass.config_entries.async_entries(DOMAIN)) == 1
    assert updates == []
    assert reloads == []


async def test_zeroconf_reannounce_unreachable_keeps_entry(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An unreachable candidate keeps the stored host/port and schedules no reload."""
    mock_agent(
        aioclient_mock,
        host=CLONE_HOST,
        port=DEFAULT_PORT,
        ping_exc=aiohttp.ClientConnectionError(),
    )
    entry = _configured_entry()
    entry.add_to_hass(hass)
    updates, reloads = _watch_entry_mutation(entry, monkeypatch)

    result = await _discover(hass, announcement(host=CLONE_HOST, port=DEFAULT_PORT))
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert entry.data[CONF_HOST] == "10.0.0.9"
    assert entry.data[CONF_PORT] == 1234
    assert entry.data[CONF_TOKEN] == TOKEN
    assert updates == []
    assert reloads == []


async def test_zeroconf_reannounce_wrong_token_keeps_entry(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A candidate rejecting the stored token keeps the entry and skips reload."""
    mock_agent(
        aioclient_mock,
        host=CLONE_HOST,
        port=DEFAULT_PORT,
        ping_status=401,
    )
    entry = _configured_entry()
    entry.add_to_hass(hass)
    updates, reloads = _watch_entry_mutation(entry, monkeypatch)

    result = await _discover(hass, announcement(host=CLONE_HOST, port=DEFAULT_PORT))
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert entry.data[CONF_HOST] == "10.0.0.9"
    assert entry.data[CONF_PORT] == 1234
    assert entry.data[CONF_TOKEN] == TOKEN
    assert updates == []
    assert reloads == []


@pytest.mark.parametrize("stored_token", [None, ""])
async def test_zeroconf_reannounce_unverifiable_entry_falls_through_to_confirm(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    stored_token: str | None,
) -> None:
    """No stored token to verify the candidate — confirm flow, no mutation."""
    data = {CONF_HOST: "10.0.0.9", CONF_PORT: 1234, CONF_DEVICE_ID: DEVICE_ID}
    if stored_token is not None:
        data[CONF_TOKEN] = stored_token
    entry = MockConfigEntry(domain=DOMAIN, unique_id=DEVICE_ID, data=data)
    entry.add_to_hass(hass)
    updates, reloads = _watch_entry_mutation(entry, monkeypatch)

    result = await _discover(hass, announcement(host=CLONE_HOST, port=DEFAULT_PORT))
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "zeroconf_confirm"
    assert entry.data[CONF_HOST] == "10.0.0.9"
    assert entry.data[CONF_PORT] == 1234
    assert len(hass.config_entries.async_entries(DOMAIN)) == 1
    assert updates == []
    assert reloads == []


async def test_zeroconf_same_id_second_flow_aborts(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Clone/re-announce dedupe: the second same-id flow aborts (is_matching).

    : two hosts with the identical mDNS id must not stack a
       duplicate confirm form — the flow manager's ``async_has_matching_flow``
       consults ``is_matching`` and the second announcement aborts; the string
       advises the installer's ``--regen-id`` clone fix.
    """
    mock_agent(aioclient_mock)

    first = await _discover(hass, announcement(host=HOST))
    assert first["type"] is FlowResultType.FORM

    second = await _discover(hass, announcement(host=CLONE_HOST))
    assert second["type"] is FlowResultType.ABORT
    assert second["reason"] == "already_in_progress"

    result = await _confirm(hass, first["flow_id"])
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert len(hass.config_entries.async_entries(DOMAIN)) == 1


async def test_zeroconf_different_id_gets_own_form(hass: HomeAssistant) -> None:
    """A different device id is a different entry — no false dedupe."""
    result = await _discover(hass, announcement(host=CLONE_HOST, device_id="other-id"))

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "zeroconf_confirm"


async def test_zeroconf_ignored_entry_stays_ignored(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Ignored discovery is re-offered only via the user step."""
    mock_agent(aioclient_mock)
    MockConfigEntry(
        domain=DOMAIN,
        source=SOURCE_IGNORE,
        unique_id=DEVICE_ID,
        data=ENTRY_DATA,
    ).add_to_hass(hass)

    result = await _discover(hass, announcement())

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    entries = hass.config_entries.async_entries(DOMAIN)
    assert len(entries) == 1
    assert entries[0].source == SOURCE_IGNORE


async def test_zeroconf_port_resolution(hass: HomeAssistant) -> None:
    """SRV port wins; without it the ``api`` TXT feeds the prefill."""
    srv = await _discover(hass, announcement(device_id="id-a", port=8721, api="9001"))
    assert _schema_defaults(srv["data_schema"])[CONF_PORT] == 8721

    txt = await _discover(hass, announcement(device_id="id-b", port=None, api="9001"))
    assert _schema_defaults(txt["data_schema"])[CONF_PORT] == 9001


# ----------------------------------------------------------------- reauth ----


async def test_reauth_flow_rotates_token(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """401 → reauth form (token only) → entry data updated, reload armed."""
    mock_agent(aioclient_mock)
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=DEVICE_ID,
        title="Jetson test",
        data={**ENTRY_DATA, CONF_TOKEN: "old-token"},
    )
    entry.add_to_hass(hass)

    result = await entry.start_reauth_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reauth_confirm"
    # Token-only form: host/port come from the entry, never the form.
    assert _schema_keys(result["data_schema"]) == {CONF_TOKEN}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_TOKEN: ROTATED_TOKEN}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"

    assert entry.data[CONF_TOKEN] == ROTATED_TOKEN
    assert entry.data[CONF_HOST] == HOST
    assert entry.data[CONF_PORT] == PORT
    assert entry.data[CONF_DEVICE_ID] == DEVICE_ID
    await hass.async_block_till_done()


async def test_reauth_invalid_token_keeps_flow_and_entry(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """A wrong token reports invalid_auth; the entry keeps the old one."""
    mock_agent(aioclient_mock, ping_status=401)
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=DEVICE_ID,
        data={**ENTRY_DATA, CONF_TOKEN: "old-token"},
    )
    entry.add_to_hass(hass)

    result = await entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_TOKEN: "wrong-token"}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reauth_confirm"
    assert result["errors"] == {"base": "invalid_auth"}
    assert entry.data[CONF_TOKEN] == "old-token"


async def test_reauth_rotation_grace_old_token_still_accepted(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Grace semantics: inside the 600 s grace the agent still accepts the
    OLD token — a reauth submitted with it re-validates and must not
    corrupt the entry data."""
    mock_agent(aioclient_mock)  # the grace window keeps the old token valid
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=DEVICE_ID,
        data={**ENTRY_DATA, CONF_TOKEN: TOKEN},
    )
    entry.add_to_hass(hass)

    result = await entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_TOKEN: TOKEN}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert entry.data[CONF_TOKEN] == TOKEN
    await hass.async_block_till_done()
