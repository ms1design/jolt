"""Config flow for the Jetson integration.

Four surfaces, one file (HA convention — the options flow lives here):

- ``async_step_user`` — manual add (frozen baseline);
- ``async_step_zeroconf`` — mDNS discovery confirm-form:
  the TXT ``id`` is the device identity, an already-configured id takes the
  authenticated IP-change update path, and a second in-progress flow for the
  same id dedupes through :meth:`JetsonConfigFlow.is_matching`. Every new
  announcement opens the confirmation modal first; an announced ``tk`` is
  only prefilled into the form and never creates an entry without user
  confirmation;
- ``async_step_reauth`` — token-only reauth (``SOURCE_REAUTH``), triggered
  by the 401 hook and rotation-grace expiry ;
- :class:`JetsonOptionsFlowHandler` — the contract tables: Default
  groups plus one collapsed Advanced section.

Validation everywhere = ping with the bearer token + the stable device id
from ``/api/v1/identity``.
"""

from __future__ import annotations

import logging
import math
import string
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any, Final, Self

import aiohttp
import probatio as vol
from homeassistant.config_entries import (
    DISCOVERY_SOURCES,
    ConfigEntry,
    ConfigEntryState,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.const import CONF_HOST, CONF_PORT, CONF_TOKEN
from homeassistant.core import HomeAssistantError, callback
from homeassistant.data_entry_flow import section
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.aiohttp_client import async_create_clientsession
from homeassistant.helpers.selector import (
    BooleanSelector,
    EntitySelector,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from . import _schedule_entry_reload, get_runtime_data
from .cluster import (
    ClusterCandidate,
    ClusterHub,
    async_confirm_cluster,
    async_disband_cluster,
)
from .const import (
    CONF_AUTO_UPDATE,
    CONF_CLUSTER_FORCE_SOLO,
    CONF_CLUSTER_GROUP,
    CONF_CONTROLS_DISABLED,
    CONF_CONTROLS_ENABLE,
    CONF_COST_TRACKING_ENABLED,
    CONF_DEVICE_ID,
    CONF_EXTERNAL_ENERGY_ENTITY,
    CONF_FX_ENTITY,
    CONF_FX_RATE,
    CONF_INTERVAL,
    CONF_LITELLM_ADMIN_KEY,
    CONF_LITELLM_HOST,
    CONF_LITELLM_PORT,
    CONF_LITELLM_SOURCE,
    CONF_LOG_LEVEL,
    CONF_MAINTENANCE_WINDOW,
    CONF_METRICS_INTERVAL,
    CONF_MODE,
    CONF_SERVICES_EXTRA_PORTS,
    CONF_SERVICES_SCAN_ENABLED,
    CONF_SERVICES_SCAN_INTERVAL,
    CONF_STREAM_INTERVAL,
    CONF_TELEMETRY_SECTIONS,
    CONF_TIMEOUT_CONNECT,
    CONF_TIMEOUT_RESPONSE,
    CONF_UPDATE_CHANNEL,
    CONF_UPDATE_CHECK_INTERVAL,
    CONF_UPDATE_MANIFEST_URL,
    CONTROL_FAMILIES,
    DEFAULT_COST_TRACKING_ENABLED,
    DEFAULT_INTERVAL_SECONDS,
    DEFAULT_LITELLM_SOURCE,
    DEFAULT_LOG_LEVEL,
    DEFAULT_MANIFEST_URL,
    DEFAULT_METRICS_INTERVAL,
    DEFAULT_MODE,
    DEFAULT_PORT,
    DEFAULT_SERVICES_SCAN_INTERVAL,
    DEFAULT_STREAM_INTERVAL_SECONDS,
    DEFAULT_TELEMETRY_SECTIONS,
    DEFAULT_UPDATE_CHECK_INTERVAL_SECONDS,
    DOMAIN,
    IDENTITY_ENDPOINT,
    LITELLM_SOURCE_DEVICE,
    LITELLM_SOURCE_GLOBAL,
    LITELLM_SOURCES,
    LOG_LEVEL_CHOICES,
    MAX_METRICS_INTERVAL,
    MAX_POLL_INTERVAL_SECONDS,
    MAX_REQUEST_TIMEOUT_SECONDS,
    MAX_SERVICES_SCAN_INTERVAL,
    MAX_STREAM_INTERVAL_SECONDS,
    MAX_UPDATE_CHECK_INTERVAL_SECONDS,
    MIN_INTERVAL_SECONDS,
    MIN_METRICS_INTERVAL,
    MIN_REQUEST_TIMEOUT_SECONDS,
    MIN_SERVICES_SCAN_INTERVAL,
    MIN_STREAM_INTERVAL_SECONDS,
    MIN_UPDATE_CHECK_INTERVAL_SECONDS,
    MODE_POLL,
    MODE_SSE,
    PING_ENDPOINT,
    PING_TIMEOUT_SECONDS,
    RETIRED_OPTION_KEYS,
    TELEMETRY_SECTION_CHOICES,
    TIMEOUT_CONNECT_SECONDS,
    TIMEOUT_RESPONSE_SECONDS,
    TXT_KEY_API,
    TXT_KEY_BOARD,
    TXT_KEY_ID,
    TXT_KEY_TOKEN,
    UPDATE_CHANNEL_STABLE,
    UPDATE_CHANNELS,
)
from .litellm_settings import LitellmSettings, effective_for_entry

if TYPE_CHECKING:
    # the canonical location (2026.12); the component re-export shims
    # older cores and is gone there
    from homeassistant.helpers.service_info.zeroconf import ZeroconfServiceInfo

_LOGGER = logging.getLogger(__name__)


def _secret_text() -> TextSelector:
    """A Secret-style text field(token inputs are secrets)."""
    return TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD))


USER_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_HOST): str,
        vol.Required(CONF_PORT, default=DEFAULT_PORT): vol.Coerce(int),
        # the manual-add token is a Secret field like the
        # zeroconf-confirm and reauth paths — one contract for the flow.
        vol.Required(CONF_TOKEN): _secret_text(),
    }
)

REAUTH_SCHEMA = vol.Schema({vol.Required(CONF_TOKEN): _secret_text()})

# The form's section keys — virtual schema wrappers labeled in strings.json.
OPTION_SECTIONS: Final = (
    "telemetry",
    "controls",
    "services",
    "updates",
    "cluster",
    "advanced",
)

# The virtual cluster-prompt key: an action surface, never persisted.
CLUSTER_CONFIRM_KEY: Final = "cluster_confirm"


def build_entry_title(identity: Mapping[str, Any], device_id: str) -> str:
    """The entry title: human device name + a short stable id suffix.

    ESPHome-style ``Name <ID8>`` (e.g. ``Jetson AGX Thor (Development Kit)
    F1B2C11A``). The name rides the SAME identity fields the device-registry
    name uses — jtop ``Module`` with the ``Model`` fallback(the
    chain behind ``entity.build_device_info``) — never a hardcoded device
    list. The suffix is the first 8 hex characters of the device id: stable
    across reloads and re-announcements, unique per host. A degraded
    identity (no module/model) keeps the ``Jetson`` prefix.
    """
    id8 = "".join(char for char in device_id if char in string.hexdigits)[:8].upper()
    name = identity.get("module") or identity.get("model")
    if isinstance(name, str) and name.strip():
        return f"{name.strip()} {id8}"
    return f"Jetson {id8}"


def _zeroconf_schema(host: str, port: int, token: str | None = None) -> vol.Schema:
    """The discovery confirm form: prefilled address + secret token.

    When the announcement carried a ``tk`` token it is prefilled into the
    secret field so the user only needs to confirm the modal; the entry is
    still created only after that submit.
    """
    token_field: Any = (
        vol.Required(CONF_TOKEN, default=token) if token else vol.Required(CONF_TOKEN)
    )
    return vol.Schema(
        {
            vol.Required(CONF_HOST, default=host): str,
            vol.Required(CONF_PORT, default=port): vol.Coerce(int),
            token_field: _secret_text(),
        }
    )


def _discovery_name(properties: Mapping[str, Any], info: ZeroconfServiceInfo) -> str:
    """Discovery-card title, from the announcement alone — no API roundtrip.

    The TXT ``board`` is the device model string (agent-side jtop board
    name, e.g. ``NVIDIA Jetson AGX Orin Developer Kit``); the mDNS
    hostname label is the unique per-host name. Either may be absent; the
    resolved IP is the last-resort fallback. Feeds
    ``context["title_placeholders"]`` (ESPHome/tplink pattern) so the
    discovered card reads ``<model> — <name>`` instead of the domain name.
    """
    raw_board = properties.get(TXT_KEY_BOARD)
    board = raw_board.strip() if isinstance(raw_board, str) else ""
    raw_host = (info.hostname or "").strip().rstrip(".")
    host_label = raw_host.removesuffix(".local") if raw_host else ""
    parts = [part for part in (board, host_label) if part]
    return " — ".join(parts) if parts else (info.host or "")


def _discovery_port(info: ZeroconfServiceInfo, properties: Mapping[str, Any]) -> int:
    """SRV port first, then the ``api`` TXT, then the installer default."""
    if info.port is not None:
        return info.port
    raw = properties.get(TXT_KEY_API)
    if isinstance(raw, str):
        try:
            return int(raw)
        except ValueError:
            pass
    return DEFAULT_PORT


# ------------------------------------------------------- options helpers ----


def _choice(
    options: Mapping[str, Any], key: str, choices: tuple[str, ...], default: str
) -> str:
    """Current choice option, falling back when the stored value is stale."""
    value = options.get(key, default)
    return value if isinstance(value, str) and value in choices else default


def _boolean(options: Mapping[str, Any], key: str, default: bool) -> bool:
    """Current boolean option; anything non-bool falls back to ``default``."""
    value = options.get(key, default)
    return value if isinstance(value, bool) else default


def _number(
    options: Mapping[str, Any],
    key: str,
    default: float,
    minimum: float,
    maximum: float,
) -> float:
    """Current numeric option clamped into ``[minimum, maximum]``.

    The form prefill must be schema-valid, so garbage and out-of-range
    stored values fall back to the documented default.
    """
    raw = options.get(key, default)
    try:
        value = float(raw)
    except OverflowError, TypeError, ValueError:
        return default
    if not math.isfinite(value):
        return default
    return max(minimum, min(maximum, value))


def _family_list(
    options: Mapping[str, Any], key: str, choices: tuple[str, ...]
) -> list[str]:
    """Stored choice-list option, filtered to the known families."""
    raw = options.get(key)
    if not isinstance(raw, list):
        return []
    kept = [item for item in raw if isinstance(item, str) and item in choices]
    return kept


def _entity_id_default(options: Mapping[str, Any], key: str) -> str | None:
    """Stored entity id for an EntitySelector prefill (``None`` = empty)."""
    value = options.get(key)
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _optional_number(options: Mapping[str, Any], key: str) -> float | None:
    """Stored optional numeric option (``None`` = empty/garbage/negative)."""
    raw: Any = options.get(key)
    try:
        value = float(raw)
    except OverflowError, TypeError, ValueError:
        return None
    if not math.isfinite(value) or value < 0:
        return None
    return value


def _optional_port(options: Mapping[str, Any], key: str) -> int | None:
    """Stored optional port override (valid int 1-65535, else ``None``).

    Integral floats ride too — the options form validates NumberSelector
    fields as floats and JSON storage keeps them.
    """
    raw = options.get(key)
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        try:
            number = float(raw)
        except OverflowError:
            return None
        if 1 <= number <= 65535 and number.is_integer():
            return int(number)
    return None


def _telemetry_default(options: Mapping[str, Any]) -> list[str]:
    """Stored section selection (filtered), else the contract default."""
    kept = _family_list(options, CONF_TELEMETRY_SECTIONS, TELEMETRY_SECTION_CHOICES)
    return kept or list(DEFAULT_TELEMETRY_SECTIONS)


def _seconds_selector(minimum: float, maximum: float) -> NumberSelector:
    """A box-mode seconds input enforcing the table bounds at validation."""
    return NumberSelector(
        NumberSelectorConfig(
            min=minimum,
            max=maximum,
            step="any",
            mode=NumberSelectorMode.BOX,
            unit_of_measurement="s",
        )
    )


def _litellm_defaults(options: Mapping[str, Any]) -> dict[str, Any]:
    """The form's LiteLLM connection defaults.

    The options flow overrides these with the RESOLVED effective row (the
    global store's host + the effective port/key); this fallback keeps a
    schema-only build honest from the stored options alone.
    """
    return {
        CONF_LITELLM_SOURCE: _choice(
            options, CONF_LITELLM_SOURCE, LITELLM_SOURCES, DEFAULT_LITELLM_SOURCE
        ),
        CONF_LITELLM_HOST: "",
        CONF_LITELLM_PORT: _optional_port(options, CONF_LITELLM_PORT),
        CONF_LITELLM_ADMIN_KEY: str(options.get(CONF_LITELLM_ADMIN_KEY) or ""),
    }


def build_options_schema(
    options: Mapping[str, Any],
    *,
    candidates: Sequence[ClusterCandidate] = (),
    litellm: Mapping[str, Any] | None = None,
) -> vol.Schema:
    """The options tables as one form.

    Five expanded Default sections (telemetry, controls, services, updates,
    cluster) plus ONE collapsed Advanced section (transport mode +
    intervals, request timeouts, the update knobs, logging, control
    overrides, force-solo). Bounds are fixed: stream
    1–60 s (default 2 s), poll floor 2 s, services scan 30–600 s, timeouts
    1–60 s.
    Every default is the CURRENT option value (or the documented default),
    so a no-op save round-trips the entry unchanged.

    Each section marker ALSO carries its fields' defaults as
    the marker ``default`` (the same dict the nested fields render from).
    The HA 2025.1 frontend (20250109.2) computes initial form data from
    TOP-level schema fields only — an optional section without a default
    is skipped before the expandable recursion, leaving every nested
    field empty (selects/multi-selects show nothing; booleans only fake
    it via the placeholder fallback). The marker default rides the
    serializer into the expandable field and seeds the nested form; newer
    frontends read it the same way.
    """
    telemetry_defaults: dict[str, Any] = {
        CONF_TELEMETRY_SECTIONS: _telemetry_default(options),
    }
    telemetry = section(
        vol.Schema(
            {
                vol.Optional(
                    CONF_TELEMETRY_SECTIONS,
                    default=telemetry_defaults[CONF_TELEMETRY_SECTIONS],
                ): SelectSelector(
                    SelectSelectorConfig(
                        options=list(TELEMETRY_SECTION_CHOICES),
                        multiple=True,
                        mode=SelectSelectorMode.LIST,
                    )
                ),
            }
        ),
        {"collapsed": False},
    )

    controls_defaults: dict[str, Any] = {
        CONF_CONTROLS_ENABLE: _boolean(options, CONF_CONTROLS_ENABLE, True),
    }
    controls = section(
        vol.Schema(
            {
                vol.Optional(
                    CONF_CONTROLS_ENABLE,
                    default=controls_defaults[CONF_CONTROLS_ENABLE],
                ): BooleanSelector(),
            }
        ),
        {"collapsed": False},
    )

    services_defaults: dict[str, Any] = {
        CONF_SERVICES_SCAN_ENABLED: _boolean(options, CONF_SERVICES_SCAN_ENABLED, True),
        CONF_SERVICES_SCAN_INTERVAL: _number(
            options,
            CONF_SERVICES_SCAN_INTERVAL,
            DEFAULT_SERVICES_SCAN_INTERVAL,
            MIN_SERVICES_SCAN_INTERVAL,
            MAX_SERVICES_SCAN_INTERVAL,
        ),
        CONF_METRICS_INTERVAL: _number(
            options,
            CONF_METRICS_INTERVAL,
            DEFAULT_METRICS_INTERVAL,
            MIN_METRICS_INTERVAL,
            MAX_METRICS_INTERVAL,
        ),
        CONF_SERVICES_EXTRA_PORTS: str(options.get(CONF_SERVICES_EXTRA_PORTS) or ""),
        # the connection row prefills from the RESOLVED effective
        # config (global store or this entry's device fields).
        **(litellm if litellm is not None else _litellm_defaults(options)),
        CONF_COST_TRACKING_ENABLED: _boolean(
            options, CONF_COST_TRACKING_ENABLED, DEFAULT_COST_TRACKING_ENABLED
        ),
        CONF_FX_ENTITY: _entity_id_default(options, CONF_FX_ENTITY),
        CONF_FX_RATE: _optional_number(options, CONF_FX_RATE),
        CONF_EXTERNAL_ENERGY_ENTITY: _entity_id_default(
            options, CONF_EXTERNAL_ENERGY_ENTITY
        ),
    }
    services = section(
        vol.Schema(
            {
                vol.Optional(
                    CONF_SERVICES_SCAN_ENABLED,
                    default=services_defaults[CONF_SERVICES_SCAN_ENABLED],
                ): BooleanSelector(),
                vol.Optional(
                    CONF_SERVICES_SCAN_INTERVAL,
                    default=services_defaults[CONF_SERVICES_SCAN_INTERVAL],
                ): _seconds_selector(
                    MIN_SERVICES_SCAN_INTERVAL, MAX_SERVICES_SCAN_INTERVAL
                ),
                vol.Optional(
                    CONF_METRICS_INTERVAL,
                    default=services_defaults[CONF_METRICS_INTERVAL],
                ): _seconds_selector(MIN_METRICS_INTERVAL, MAX_METRICS_INTERVAL),
                vol.Optional(
                    CONF_SERVICES_EXTRA_PORTS,
                    default=services_defaults[CONF_SERVICES_EXTRA_PORTS],
                ): TextSelector(),
                vol.Optional(
                    CONF_LITELLM_SOURCE,
                    default=services_defaults[CONF_LITELLM_SOURCE],
                ): SelectSelector(
                    SelectSelectorConfig(
                        options=[
                            SelectOptionDict(
                                value=LITELLM_SOURCE_GLOBAL,
                                label="Global (shared across devices)",
                            ),
                            SelectOptionDict(
                                value=LITELLM_SOURCE_DEVICE,
                                label="This device",
                            ),
                        ]
                    )
                ),
                vol.Optional(
                    CONF_LITELLM_HOST,
                    default=services_defaults[CONF_LITELLM_HOST],
                ): TextSelector(),
                vol.Optional(
                    CONF_LITELLM_PORT,
                    default=services_defaults[CONF_LITELLM_PORT],
                ): vol.Any(
                    None,
                    NumberSelector(
                        NumberSelectorConfig(
                            min=1,
                            max=65535,
                            step=1,
                            mode=NumberSelectorMode.BOX,
                        )
                    ),
                ),
                vol.Optional(
                    CONF_LITELLM_ADMIN_KEY,
                    default=services_defaults[CONF_LITELLM_ADMIN_KEY],
                ): _secret_text(),
                vol.Optional(
                    CONF_COST_TRACKING_ENABLED,
                    default=services_defaults[CONF_COST_TRACKING_ENABLED],
                ): BooleanSelector(),
                vol.Optional(
                    CONF_FX_ENTITY,
                    default=services_defaults[CONF_FX_ENTITY],
                ): vol.Any(None, EntitySelector({"domain": "sensor"})),
                vol.Optional(
                    CONF_FX_RATE,
                    default=services_defaults[CONF_FX_RATE],
                ): vol.Any(
                    None,
                    NumberSelector(
                        NumberSelectorConfig(
                            min=0.0,
                            max=10000.0,
                            step="any",
                            mode=NumberSelectorMode.BOX,
                        )
                    ),
                ),
                vol.Optional(
                    CONF_EXTERNAL_ENERGY_ENTITY,
                    default=services_defaults[CONF_EXTERNAL_ENERGY_ENTITY],
                ): vol.Any(
                    None,
                    EntitySelector({"domain": "sensor", "device_class": ["energy"]}),
                ),
            }
        ),
        {"collapsed": False},
    )

    updates_defaults: dict[str, Any] = {
        CONF_UPDATE_CHANNEL: _choice(
            options, CONF_UPDATE_CHANNEL, UPDATE_CHANNELS, UPDATE_CHANNEL_STABLE
        ),
        CONF_UPDATE_CHECK_INTERVAL: _number(
            options,
            CONF_UPDATE_CHECK_INTERVAL,
            DEFAULT_UPDATE_CHECK_INTERVAL_SECONDS,
            MIN_UPDATE_CHECK_INTERVAL_SECONDS,
            MAX_UPDATE_CHECK_INTERVAL_SECONDS,
        ),
        CONF_UPDATE_MANIFEST_URL: str(
            options.get(CONF_UPDATE_MANIFEST_URL) or DEFAULT_MANIFEST_URL
        ),
    }
    updates = section(
        vol.Schema(
            {
                vol.Optional(
                    CONF_UPDATE_CHANNEL,
                    default=updates_defaults[CONF_UPDATE_CHANNEL],
                ): SelectSelector(SelectSelectorConfig(options=list(UPDATE_CHANNELS))),
                vol.Optional(
                    CONF_UPDATE_CHECK_INTERVAL,
                    default=updates_defaults[CONF_UPDATE_CHECK_INTERVAL],
                ): _seconds_selector(
                    MIN_UPDATE_CHECK_INTERVAL_SECONDS, MAX_UPDATE_CHECK_INTERVAL_SECONDS
                ),
                vol.Optional(
                    CONF_UPDATE_MANIFEST_URL,
                    default=updates_defaults[CONF_UPDATE_MANIFEST_URL],
                ): TextSelector(TextSelectorConfig(type=TextSelectorType.URL)),
            }
        ),
        {"collapsed": False},
    )

    cluster_defaults: dict[str, Any] = {
        CONF_CLUSTER_GROUP: str(options.get(CONF_CLUSTER_GROUP) or ""),
    }
    cluster_fields: dict[Any, Any] = {
        vol.Optional(
            CONF_CLUSTER_GROUP, default=cluster_defaults[CONF_CLUSTER_GROUP]
        ): TextSelector(),
    }
    if candidates:
        cluster_fields[vol.Optional(CLUSTER_CONFIRM_KEY)] = SelectSelector(
            SelectSelectorConfig(
                options=[
                    SelectOptionDict(value=candidate.entry_id, label=candidate.title)
                    for candidate in candidates
                ],
                mode=SelectSelectorMode.DROPDOWN,
            )
        )
    cluster = section(vol.Schema(cluster_fields), {"collapsed": False})

    advanced_defaults: dict[str, Any] = {
        CONF_MODE: _choice(options, CONF_MODE, (MODE_SSE, MODE_POLL), DEFAULT_MODE),
        CONF_INTERVAL: _number(
            options,
            CONF_INTERVAL,
            DEFAULT_INTERVAL_SECONDS,
            MIN_INTERVAL_SECONDS,
            MAX_POLL_INTERVAL_SECONDS,
        ),
        CONF_STREAM_INTERVAL: _number(
            options,
            CONF_STREAM_INTERVAL,
            DEFAULT_STREAM_INTERVAL_SECONDS,
            MIN_STREAM_INTERVAL_SECONDS,
            MAX_STREAM_INTERVAL_SECONDS,
        ),
        CONF_TIMEOUT_CONNECT: _number(
            options,
            CONF_TIMEOUT_CONNECT,
            TIMEOUT_CONNECT_SECONDS,
            MIN_REQUEST_TIMEOUT_SECONDS,
            MAX_REQUEST_TIMEOUT_SECONDS,
        ),
        CONF_TIMEOUT_RESPONSE: _number(
            options,
            CONF_TIMEOUT_RESPONSE,
            TIMEOUT_RESPONSE_SECONDS,
            MIN_REQUEST_TIMEOUT_SECONDS,
            MAX_REQUEST_TIMEOUT_SECONDS,
        ),
        CONF_LOG_LEVEL: _choice(
            options, CONF_LOG_LEVEL, LOG_LEVEL_CHOICES, DEFAULT_LOG_LEVEL
        ),
        CONF_CONTROLS_DISABLED: _family_list(
            options, CONF_CONTROLS_DISABLED, CONTROL_FAMILIES
        ),
        CONF_AUTO_UPDATE: _boolean(options, CONF_AUTO_UPDATE, False),
        CONF_MAINTENANCE_WINDOW: str(options.get(CONF_MAINTENANCE_WINDOW) or ""),
        # The force-solo LEAVE action — never pre-checked, never persisted.
        CONF_CLUSTER_FORCE_SOLO: False,
    }
    advanced_fields: dict[Any, Any] = {
        vol.Optional(CONF_MODE, default=advanced_defaults[CONF_MODE]): SelectSelector(
            SelectSelectorConfig(options=[MODE_SSE, MODE_POLL])
        ),
        vol.Optional(
            CONF_INTERVAL, default=advanced_defaults[CONF_INTERVAL]
        ): _seconds_selector(MIN_INTERVAL_SECONDS, MAX_POLL_INTERVAL_SECONDS),
        vol.Optional(
            CONF_STREAM_INTERVAL, default=advanced_defaults[CONF_STREAM_INTERVAL]
        ): _seconds_selector(MIN_STREAM_INTERVAL_SECONDS, MAX_STREAM_INTERVAL_SECONDS),
        vol.Optional(
            CONF_TIMEOUT_CONNECT, default=advanced_defaults[CONF_TIMEOUT_CONNECT]
        ): _seconds_selector(MIN_REQUEST_TIMEOUT_SECONDS, MAX_REQUEST_TIMEOUT_SECONDS),
        vol.Optional(
            CONF_TIMEOUT_RESPONSE, default=advanced_defaults[CONF_TIMEOUT_RESPONSE]
        ): _seconds_selector(MIN_REQUEST_TIMEOUT_SECONDS, MAX_REQUEST_TIMEOUT_SECONDS),
        vol.Optional(
            CONF_LOG_LEVEL, default=advanced_defaults[CONF_LOG_LEVEL]
        ): SelectSelector(SelectSelectorConfig(options=list(LOG_LEVEL_CHOICES))),
        vol.Optional(
            CONF_CONTROLS_DISABLED, default=advanced_defaults[CONF_CONTROLS_DISABLED]
        ): SelectSelector(
            SelectSelectorConfig(options=list(CONTROL_FAMILIES), multiple=True)
        ),
        vol.Optional(
            CONF_AUTO_UPDATE, default=advanced_defaults[CONF_AUTO_UPDATE]
        ): BooleanSelector(),
        vol.Optional(
            CONF_MAINTENANCE_WINDOW, default=advanced_defaults[CONF_MAINTENANCE_WINDOW]
        ): TextSelector(),
        vol.Optional(
            CONF_CLUSTER_FORCE_SOLO, default=advanced_defaults[CONF_CLUSTER_FORCE_SOLO]
        ): BooleanSelector(),
    }
    advanced = section(vol.Schema(advanced_fields), {"collapsed": True})

    return vol.Schema(
        {
            vol.Optional("telemetry", default=telemetry_defaults): telemetry,
            vol.Optional("controls", default=controls_defaults): controls,
            vol.Optional("services", default=services_defaults): services,
            vol.Optional("updates", default=updates_defaults): updates,
            vol.Optional("cluster", default=cluster_defaults): cluster,
            vol.Optional("advanced", default=advanced_defaults): advanced,
        }
    )


def flatten_sections(user_input: Mapping[str, Any]) -> dict[str, Any]:
    """Unwrap the section wrappers of a submission.

    The frontend may deliver section fields nested under the section keys
    (``data_entry_flow.section``) or flat — both shapes flatten to the
    plain option mapping the save path expects.
    """
    flat: dict[str, Any] = {}
    for key, value in user_input.items():
        if key in OPTION_SECTIONS and isinstance(value, Mapping):
            flat.update(value)
        else:
            flat[key] = value
    return flat


def sanitize_options(
    current: Mapping[str, Any], submitted: Mapping[str, Any]
) -> dict[str, Any]:
    """Merge the form over the stored options (save semantics).

    Merging (instead of replacing) protects keys the form does not manage —
    ``cluster_group`` written by the cluster paths between two form opens.
    Unknown section choices are filtered, an emptied telemetry selection
    falls back to the default set, and the virtual prompt/action keys never
    persist.
    """
    new_options: dict[str, Any] = dict(current)
    new_options.update(submitted)
    new_options.pop(CLUSTER_CONFIRM_KEY, None)
    new_options.pop(CONF_CLUSTER_FORCE_SOLO, None)

    raw_sections = new_options.get(CONF_TELEMETRY_SECTIONS)
    kept_sections = (
        [
            name
            for name in raw_sections
            if isinstance(name, str) and name in TELEMETRY_SECTION_CHOICES
        ]
        if isinstance(raw_sections, list)
        else []
    )
    new_options[CONF_TELEMETRY_SECTIONS] = kept_sections or list(
        DEFAULT_TELEMETRY_SECTIONS
    )

    raw_disabled = new_options.get(CONF_CONTROLS_DISABLED)
    new_options[CONF_CONTROLS_DISABLED] = (
        [
            control
            for control in raw_disabled
            if isinstance(control, str) and control in CONTROL_FAMILIES
        ]
        if isinstance(raw_disabled, list)
        else []
    )

    # Migration: the retired price options (the Energy panel is the
    # single source of truth now) are dropped from stored options silently
    # on the next save — no consumer reads them, the drop just keeps the
    # storage honest. The FX entity picker normalizes like the others:
    # an emptied EntitySelector (None) stores as the empty string.
    for retired in RETIRED_OPTION_KEYS:
        new_options.pop(retired, None)
    entity = new_options.get(CONF_FX_ENTITY)
    new_options[CONF_FX_ENTITY] = entity.strip() if isinstance(entity, str) else ""
    external = new_options.get(CONF_EXTERNAL_ENERGY_ENTITY)
    new_options[CONF_EXTERNAL_ENERGY_ENTITY] = (
        external.strip() if isinstance(external, str) else ""
    )

    # the global proxy host is a FORM-ONLY key (the save path
    # routes it to the shared store — it never persists in entry options);
    # the source selector normalizes to a known choice.
    new_options.pop(CONF_LITELLM_HOST, None)
    source = new_options.get(CONF_LITELLM_SOURCE)
    if not isinstance(source, str) or source not in LITELLM_SOURCES:
        new_options[CONF_LITELLM_SOURCE] = DEFAULT_LITELLM_SOURCE
    return new_options


class JetsonConfigFlow(ConfigFlow, domain=DOMAIN):
    """Manual add, mDNS discovery and reauth for one Jetson / DGX Spark."""

    VERSION = 2

    # Discovery carry-over between the zeroconf step and its confirm form.
    _discovery_host: str = ""
    _discovery_port: int = DEFAULT_PORT
    _discovery_name: str = ""
    _discovery_token: str = ""

    def _entry_from_identity(
        self,
        host: str,
        port: int,
        token: str,
        identity: Mapping[str, Any],
    ) -> ConfigFlowResult:
        """Entry creation shared by the manual and confirm paths."""
        device_id = str(identity[CONF_DEVICE_ID])
        # Race guard: the entry may have appeared while we validated.
        self._abort_if_unique_id_configured()
        return self.async_create_entry(
            title=build_entry_title(identity, device_id),
            data={
                CONF_HOST: host,
                CONF_PORT: port,
                CONF_TOKEN: token,
                CONF_DEVICE_ID: device_id,
            },
        )

    def _async_update_entry_and_abort(
        self,
        entry: ConfigEntry,
        *,
        data_updates: Mapping[str, Any],
        reason: str,
    ) -> ConfigFlowResult:
        """Update entry data and abort — the update listener owns the reload.

        Mirrors HA's ``async_update_reload_and_abort`` without its direct
        ``async_schedule_reload``: a changed entry fires the house update
        listener (one coalesced reload through ``_schedule_entry_reload``).
        When nothing changed (reauth inside the rotation grace window) or the
        entry has no listener (unloaded/retry), request that same coalesced
        reload explicitly — one reload path per accepted flow either way.
        """
        changed = self.hass.config_entries.async_update_entry(
            entry, data={**entry.data, **data_updates}
        )
        if not changed or not entry.update_listeners:
            _schedule_entry_reload(self.hass, entry, force_reload=True)
        return self.async_abort(reason=reason)

    def _async_update_configured_entry_and_abort(
        self,
        *,
        data_updates: Mapping[str, Any],
    ) -> ConfigFlowResult | None:
        """Update the re-announcing entry and abort as ``already_configured``.

        The update listener is the single reload owner: ``async_update_entry``
        fires it (scheduling one coalesced reload) when data changed; a
        discovery re-announce of a SETUP_RETRY entry with unchanged data (or
        without a listener) still requests one coalesced reload.
        """
        unique_id = self.unique_id
        if unique_id is None:
            return None
        entry = self.hass.config_entries.async_entry_for_domain_unique_id(
            self.handler, unique_id
        )
        if entry is None:
            return None
        changed = self.hass.config_entries.async_update_entry(
            entry, data={**entry.data, **data_updates}
        )
        if not changed:
            if (
                self.source in DISCOVERY_SOURCES
                and entry.state is ConfigEntryState.SETUP_RETRY
            ):
                _schedule_entry_reload(self.hass, entry, force_reload=True)
        elif not entry.update_listeners:
            _schedule_entry_reload(self.hass, entry, force_reload=True)
        return self.async_abort(reason="already_configured")

    async def _async_reannounce_existing_entry(
        self,
        *,
        host: str,
        port: int,
    ) -> ConfigFlowResult | None:
        """Authenticate an mDNS re-announcement before moving a configured entry.

        Returns ``None`` when no entry is configured for the announced id or
        when the entry carries no stored token to verify the candidate with —
        the caller falls through to the confirm flow instead of mutating.

        An existing entry is only moved after the candidate ``host:port``
        answers ``/ping`` + ``/identity`` with the stored token and reports
        ``device_id`` equal to the entry's ``unique_id``. Probe failures keep
        the stored host/port untouched and abort ``already_configured`` with
        no reload; verified same-device re-announcements update through
        :meth:`_async_update_configured_entry_and_abort` (single reload owner).
        A same-address re-announcement skips the probe (nothing to move) but
        still requests the coalesced reload when the entry is in SETUP_RETRY.
        """
        unique_id = self.unique_id
        if unique_id is None:
            return None
        entry = self.hass.config_entries.async_entry_for_domain_unique_id(
            self.handler, unique_id
        )
        if entry is None:
            return None
        stored_token = entry.data.get(CONF_TOKEN)
        if not isinstance(stored_token, str) or not stored_token:
            return None
        if host == entry.data.get(CONF_HOST) and port == entry.data.get(CONF_PORT):
            # Same address as the configured entry: nothing to move, so skip
            # the validation probe. Agent restarts re-announce via mDNS while
            # the HTTP listener is briefly down; probing here only produced a
            # spurious "failed cannot_connect; keeping ..." warning. Keep the
            # reload-owner semantics for a SETUP_RETRY entry (no listeners):
            # an mDNS announcement is a fast recovery signal, not a no-op.
            if (
                self.source in DISCOVERY_SOURCES
                and entry.state is ConfigEntryState.SETUP_RETRY
            ):
                _schedule_entry_reload(self.hass, entry, force_reload=True)
            return self.async_abort(reason="already_configured")

        identity, error = await self._async_validate(host, port, stored_token)
        if error is not None:
            _LOGGER.warning(
                "mDNS re-announcement for %s at %s:%s failed %s; keeping %s:%s",
                unique_id,
                host,
                port,
                error,
                entry.data.get(CONF_HOST),
                entry.data.get(CONF_PORT),
            )
            return self.async_abort(reason="already_configured")
        assert identity is not None
        if entry.unique_id is None or str(identity[CONF_DEVICE_ID]) != entry.unique_id:
            _LOGGER.warning(
                "mDNS re-announcement for %s at %s:%s reported %s; keeping %s:%s",
                unique_id,
                host,
                port,
                identity.get(CONF_DEVICE_ID),
                entry.data.get(CONF_HOST),
                entry.data.get(CONF_PORT),
            )
            return self.async_abort(reason="already_configured")
        return self._async_update_configured_entry_and_abort(
            data_updates={CONF_HOST: host, CONF_PORT: port}
        )

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for host/port/token and validate against the agent."""
        errors: dict[str, str] = {}
        if user_input is not None:
            host: str = user_input[CONF_HOST]
            port: int = user_input[CONF_PORT]
            token: str = user_input[CONF_TOKEN]

            identity, error = await self._async_validate(host, port, token)
            if error is not None:
                errors["base"] = error
            else:
                assert identity is not None
                device_id = str(identity[CONF_DEVICE_ID])
                await self.async_set_unique_id(device_id)
                self._abort_if_unique_id_configured()
                return self.async_create_entry(
                    title=build_entry_title(identity, device_id),
                    data={
                        CONF_HOST: host,
                        CONF_PORT: port,
                        CONF_TOKEN: token,
                        CONF_DEVICE_ID: device_id,
                    },
                )

        return self.async_show_form(
            step_id="user", data_schema=USER_SCHEMA, errors=errors
        )

    async def async_step_zeroconf(
        self, discovery_info: ZeroconfServiceInfo
    ) -> ConfigFlowResult:
        """Handle an mDNS announcement.

        The type is imported lazily (TYPE_CHECKING): the ``zeroconf``
        library is an optional runtime dependency and must stay out of the
        module graph — the flow only reads ``host``/``port``/``properties``.

        The TXT ``id`` is the device identity: it becomes the unique_id, an
        already-configured id re-announcing elsewhere takes the IP-change
        update path, and a second in-progress flow for the same id (re-
        announce or clone) dedupes through :meth:`is_matching`.
        """
        properties = discovery_info.properties or {}
        raw_id = properties.get(TXT_KEY_ID)
        device_id = raw_id.strip() if isinstance(raw_id, str) else ""
        if not device_id:
            return self.async_abort(reason="mdns_invalid")

        host = discovery_info.host
        port = _discovery_port(discovery_info, properties)

        # raise_on_progress=False: the explicit is_matching check below owns
        # the dedupe (tplink pattern), covering same-id flows from ANY source.
        await self.async_set_unique_id(device_id, raise_on_progress=False)
        # IP-change path: a configured id re-announcing from a new address
        # moves the entry (ESPHome/Synology pattern) instead of stacking a
        # duplicate — only after probing the candidate with the stored token
        # and matching its identity to the entry unique_id. The entry update
        # listener is the single reload owner (one coalesced reload).
        reannounce_abort = await self._async_reannounce_existing_entry(
            host=host, port=port
        )
        if reannounce_abort is not None:
            return reannounce_abort
        if self.hass.config_entries.flow.async_has_matching_flow(self):
            return self.async_abort(reason="already_in_progress")

        # Always show the confirm step before creating a discovered entry:
        # an mDNS announcement is unauthenticated network input, so it must
        # never auto-create a config entry (and receive stored LiteLLM
        # credentials) without the user accepting it. Keep an announced
        # ``tk`` token in the flow and prefill the secret field — the user
        # confirms the discovered card with one click instead of pasting it.
        raw_token = properties.get(TXT_KEY_TOKEN)
        announce_token = raw_token.strip() if isinstance(raw_token, str) else ""
        self._discovery_token = announce_token
        self._set_confirm_only()
        # The discovered card names the real device: model + host label from
        # the announcement (title_placeholders), echoed on the confirm form.
        name = _discovery_name(properties, discovery_info)
        self._discovery_name = name
        self.context["title_placeholders"] = {"name": name}
        self._discovery_host = host
        self._discovery_port = port
        return await self.async_step_zeroconf_confirm()

    async def async_step_zeroconf_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Confirm form: host/port prefilled, token pasted.

        Validation is the user flow's, verbatim; the unique_id stays the TXT
        ``id`` while ``data[device_id]`` carries the canonical identity value
        (both come from the same device-id chain,  — they only diverge
        on a tampered/stale announcement).
        """
        errors: dict[str, str] = {}
        host_default = self._discovery_host
        port_default = self._discovery_port
        token_default = self._discovery_token
        if user_input is not None:
            host = str(user_input[CONF_HOST])
            port = int(user_input[CONF_PORT])
            token = str(user_input[CONF_TOKEN])
            host_default, port_default = host, port
            token_default = token

            identity, error = await self._async_validate(host, port, token)
            if error is not None:
                errors["base"] = error
            else:
                assert identity is not None
                return self._entry_from_identity(host, port, token, identity)

        return self.async_show_form(
            step_id="zeroconf_confirm",
            data_schema=_zeroconf_schema(host_default, port_default, token_default),
            errors=errors,
            description_placeholders={"name": self._discovery_name},
        )

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Token rejected or rotated — reauth from the entry's own data."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Token-only form; host/port come from the entry.

               Triggered by the 401 hook and by rotation-grace expiry
        : inside the grace window the agent still accepts the OLD
               token, so a reauth submitted with it simply re-validates and the
               entry data stays intact.
        """
        errors: dict[str, str] = {}
        entry = self._get_reauth_entry()
        if user_input is not None:
            token = str(user_input[CONF_TOKEN])
            identity, error = await self._async_validate(
                str(entry.data[CONF_HOST]), int(entry.data[CONF_PORT]), token
            )
            if error is not None:
                errors["base"] = error
            else:
                assert identity is not None
                return self._async_update_entry_and_abort(
                    entry,
                    data_updates={
                        CONF_TOKEN: token,
                        CONF_DEVICE_ID: str(identity[CONF_DEVICE_ID]),
                    },
                    reason="reauth_successful",
                )

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=REAUTH_SCHEMA,
            description_placeholders={"name": entry.title},
            errors=errors,
        )

    def is_matching(self, other_flow: Self) -> bool:
        """True when two flows handle the SAME device (HA 2025.1 signature).

        The flow manager consults this through ``async_has_matching_flow``
        so a re-announce — IP change, clone, or a second discovery source —
        never stacks a duplicate confirm form on the first. Comparison rides
        the context unique_id: every flow that has identified its device
        carries it there, whatever its source.
        """
        mine = self.unique_id
        return mine is not None and mine == other_flow.unique_id

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """The Gold reconfiguration entry — new host/port/token, same device.

        The form prefills the stored connection; the token field stays
        empty-optional (secrets never prefill) and falls back to the
        stored one. The agent behind the new address must be the SAME
        device (the unique id anchors the registry) — a different id is a
        remove-and-re-add, not a reconfigure, and errors as such.
        """
        entry = self._get_reconfigure_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            host: str = user_input[CONF_HOST]
            port: int = user_input[CONF_PORT]
            token: str = user_input.get(CONF_TOKEN) or str(entry.data[CONF_TOKEN])

            identity, error = await self._async_validate(host, port, token)
            if error is not None:
                errors["base"] = error
            else:
                assert identity is not None
                device_id = str(identity[CONF_DEVICE_ID])
                if device_id != entry.unique_id:
                    errors["base"] = "different_device"
                else:
                    return self._async_update_entry_and_abort(
                        entry,
                        data_updates={
                            CONF_HOST: host,
                            CONF_PORT: port,
                            CONF_TOKEN: token,
                            CONF_DEVICE_ID: device_id,
                        },
                        reason="reconfigure_successful",
                    )

        return self.async_show_form(
            step_id="reconfigure",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_HOST, default=entry.data[CONF_HOST]): str,
                    vol.Required(CONF_PORT, default=entry.data[CONF_PORT]): vol.Coerce(
                        int
                    ),
                    vol.Optional(CONF_TOKEN): _secret_text(),
                }
            ),
            errors=errors,
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> JetsonOptionsFlowHandler:
        """The per-entry options flow."""
        return JetsonOptionsFlowHandler()

    async def _async_validate(
        self, host: str, port: int, token: str
    ) -> tuple[dict[str, Any] | None, str | None]:
        """Return ``(identity, error_key)`` after ping + identity checks.

        The identity payload is the full ``/api/v1/identity`` mapping — the
        entry-creation path names itself from it (``build_entry_title``),
        the reauth path only reads ``device_id``.
        """
        base_url = f"http://{host}:{port}"
        headers = {"Authorization": f"Bearer {token}"}
        timeout = aiohttp.ClientTimeout(total=PING_TIMEOUT_SECONDS)

        session = async_create_clientsession(self.hass, auto_cleanup=False)
        try:
            async with session.get(
                f"{base_url}{PING_ENDPOINT}",
                headers=headers,
                timeout=timeout,
            ) as resp:
                if resp.status == 401:
                    return None, "invalid_auth"
                if resp.status != 200:
                    return None, "cannot_connect"

            async with session.get(
                f"{base_url}{IDENTITY_ENDPOINT}",
                headers=headers,
                timeout=timeout,
            ) as resp:
                if resp.status == 401:
                    return None, "invalid_auth"
                if resp.status != 200:
                    return None, "cannot_connect"
                try:
                    identity = await resp.json()
                except ValueError:
                    # Malformed/truncated JSON (JSONDecodeError), bad encoding
                    # or a non-JSON body — an invalid agent response is never
                    # allowed to escape the config flow.
                    return None, "cannot_connect"

            if not isinstance(identity, dict) or not identity.get(CONF_DEVICE_ID):
                return None, "cannot_connect"
            return identity, None
        except TimeoutError, aiohttp.ClientError, ValueError:
            return None, "cannot_connect"
        finally:
            # Not tied to a config entry — detach() is the sanctioned cleanup
            # (frame helper guards close(); the connector belongs to HA's
            # shared pool and must not be closed here — core august/octoprint
            # config flows use the same pattern).
            session.detach()


class JetsonOptionsFlowHandler(OptionsFlow):
    """Per-entry tunables — the contract tables.

    One form: the Default groups expanded, Advanced collapsed. Saving
    merges over the stored options (keys the form does not manage survive),
    and the entry reloads through the house update listener — a mode switch
    rebuilds the transport on the next setup.
    """

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Show the options form; a submission persists it and reloads.

        the LiteLLM connection fields prefill from the RESOLVED
        effective row — the global store when the entry inherits, the
        entry's own device fields when it overrides.
        """
        if user_input is not None:
            return await self._async_save(flatten_sections(user_input))

        entry = self.config_entry
        settings = LitellmSettings.get(self.hass)
        await settings.async_load()
        effective = effective_for_entry(entry, settings)
        return self.async_show_form(
            step_id="init",
            description_placeholders=self._identity_placeholders(),
            data_schema=build_options_schema(
                entry.options,
                candidates=ClusterHub.get(self.hass).candidates_for(entry.entry_id),
                litellm={
                    CONF_LITELLM_SOURCE: effective.source,
                    CONF_LITELLM_HOST: str(settings.data.get("host") or ""),
                    CONF_LITELLM_PORT: effective.port,
                    CONF_LITELLM_ADMIN_KEY: effective.key,
                },
            ),
        )

    def _identity_placeholders(self) -> dict[str, str]:
        """The which-device-am-I-editing header: name (model) / host (ip).

        Every value degrades independently — a missing registry device or
        an unloaded runtime renders a dash, never blocks the form (the
        identity line is cosmetic; the options are the point).
        """
        entry = self.config_entry
        name = model = host = None
        try:
            dev_reg = dr.async_get(self.hass)
            device = next(
                (
                    device
                    for device in dev_reg.devices
                    if entry.entry_id in device.config_entries
                    and any(
                        identifiers[0] == DOMAIN
                        for identifiers in device.identifiers
                        if len(identifiers) > 0
                    )
                ),
                None,
            )
            if device is not None:
                name = device.name_by_user or device.name
                model = device.model
        except HomeAssistantError:
            pass
        try:
            runtime = get_runtime_data(entry)
        except KeyError, AttributeError:
            runtime = None  # not yet loaded / a bare test entry
        if runtime is not None:
            host = (runtime.identity or {}).get("hostname") or None
        ip = entry.data.get(CONF_HOST) if entry.data else None
        return {
            "device_name": name or entry.title,
            "device_model": model or "unknown device",
            "device_host": host or "hostname unknown",
            "device_ip": str(ip) if ip else "ip unknown",
        }

    async def _async_save(self, user_input: dict[str, Any]) -> ConfigFlowResult:
        """Persist the form; cluster actions run through the cluster paths.

        LiteLLM routing: the SELECTED source decides where the
        connection fields persist — ``global`` writes the SHARED store
        (editing from ANY entry writes it; the entry keeps its stored
        device overrides untouched), ``device`` writes the entry options.
        The host field is global-only and always routes to the store.
        """
        entry = self.config_entry
        new_options = sanitize_options(entry.options, user_input)

        settings = LitellmSettings.get(self.hass)
        await settings.async_load()
        source = new_options.get(CONF_LITELLM_SOURCE, DEFAULT_LITELLM_SOURCE)
        updates: dict[str, Any] = {}
        host = user_input.get(CONF_LITELLM_HOST)
        if isinstance(host, str):
            updates["host"] = host.strip()
        if source == LITELLM_SOURCE_GLOBAL:
            # The form's NumberSelector validates ports as FLOATS — accept
            # integral floats and store them normalized as ints.
            port = user_input.get(CONF_LITELLM_PORT)
            if port is None:
                updates["port"] = None
            elif isinstance(port, (int, float)) and not isinstance(port, bool):
                try:
                    port_number = float(port)
                except OverflowError:
                    port_number = None
                if port_number is not None and 1 <= port_number <= 65535:
                    updates["port"] = int(port_number)
            key = user_input.get(CONF_LITELLM_ADMIN_KEY)
            if isinstance(key, str):
                updates["key"] = key.strip()
            # The form's global values never leak into the entry options —
            # the stored device overrides ride through untouched.
            for stale in (CONF_LITELLM_PORT, CONF_LITELLM_ADMIN_KEY):
                if stale in entry.options:
                    new_options[stale] = entry.options[stale]
                else:
                    new_options.pop(stale, None)
        if updates:
            await settings.async_update(**updates)

        confirm_target = user_input.get(CLUSTER_CONFIRM_KEY)
        if confirm_target:
            peer = next(
                (
                    candidate
                    for candidate in self.hass.config_entries.async_entries(DOMAIN)
                    if candidate.entry_id == confirm_target
                ),
                None,
            )
            if peer is not None:
                # Confirm writes the shared uuid on BOTH entries (each
                # reloads through the house listener); persist the same uuid
                # here so this form's options stay consistent.
                new_options[CONF_CLUSTER_GROUP] = async_confirm_cluster(
                    self.hass, entry, peer
                )
        if user_input.get(CONF_CLUSTER_FORCE_SOLO):
            # Leave action: disband clears the group on every member (never
            # deletes entries); sanitize already dropped the flag itself.
            async_disband_cluster(self.hass, entry)
            new_options.pop(CONF_CLUSTER_GROUP, None)

        return self.async_create_entry(title="", data=new_options)
