"""Constants for the Jetson integration."""

DOMAIN = "jolt"

# Config-entry data keys(connection + secret live in `data`, never options).
CONF_DEVICE_ID = "device_id"

# Agent defaults — installer publishes the API on port 8720.
DEFAULT_PORT = 8720

# API v1 contract. Ping also requires the bearer token.
API_V1_PREFIX = "/api/v1"
PING_ENDPOINT = f"{API_V1_PREFIX}/ping"
IDENTITY_ENDPOINT = f"{API_V1_PREFIX}/identity"
STATUS_ENDPOINT = f"{API_V1_PREFIX}/status"
EVENTS_ENDPOINT = f"{API_V1_PREFIX}/events"  # SSE telemetry stream (v1 primary)
# Agent self-upgrade: POST accepts a staged upgrade, GET stays
# reachable while the agent answers 503 ``upgrading`` on every other v1 route.
UPGRADE_ENDPOINT = f"{API_V1_PREFIX}/upgrade"
UPGRADE_STATUS_ENDPOINT = f"{UPGRADE_ENDPOINT}/status"

# Validation timeout for the config-flow ping (step 5).
PING_TIMEOUT_SECONDS = 2.0

# Timeout contract for entry client sessions (connect 5 s / response 10 s).
TIMEOUT_CONNECT_SECONDS = 5.0
TIMEOUT_RESPONSE_SECONDS = 10.0

# Options. The options UI is optional — options may be
# absent entirely; these defaults must hold without it.
CONF_MODE = "mode"
MODE_SSE = "sse"
MODE_POLL = "poll"
DEFAULT_MODE = MODE_SSE

CONF_INTERVAL = "interval"
DEFAULT_INTERVAL_SECONDS = 5.0
MIN_INTERVAL_SECONDS = 2.0

CONF_STREAM_INTERVAL = "stream_interval"
DEFAULT_STREAM_INTERVAL_SECONDS = 2.0
# Stream-interval bounds: 1 s floor keeps the default light on recorder rows
# while still allowing a 1 s real-time opt-in; 60 s ceiling matches jtop's
# upper ``interval_user`` bound.
MIN_STREAM_INTERVAL_SECONDS = 1.0
MAX_STREAM_INTERVAL_SECONDS = 60.0

# Inference services: the second slow coordinator polls
# /api/v1/services; it never blocks the telemetry cadence.
SERVICES_ENDPOINT = f"{API_V1_PREFIX}/services"
# the agent's options-push route — the integration merges its
# stored extra scan ports into the agent probe matrix through it.
SERVICES_OPTIONS_ENDPOINT = f"{API_V1_PREFIX}/services/options"
CONF_SERVICES_SCAN_INTERVAL = "services_scan_interval"
DEFAULT_SERVICES_SCAN_INTERVAL = 60.0
MIN_SERVICES_SCAN_INTERVAL = 30.0
MAX_SERVICES_SCAN_INTERVAL = 600.0
# Server appear/disappear grace against port-flap.
SERVICES_GRACE_SECONDS = 30.0

# inference telemetry + token economics ------------------------------
# Extra loopback scan ports the agent should fingerprint (comma list string;
# pushed to the agent via SERVICES_OPTIONS_ENDPOINT at setup).
CONF_SERVICES_EXTRA_PORTS = "services_extra_ports"
# Optional LiteLLM admin key — opens the authed litellm routes (model list +
# prometheus /metrics) for the detected proxy. Pushed to the agent as
# ``litellm_key``; absent/empty => the cloud row stays auth-gated.
CONF_LITELLM_ADMIN_KEY = "litellm_admin_key"
# the proxy's port when it is NOT on a default-matrix port — pushed
# to the agent as an extra litellm-kind scan target AND used as the pricing
# probe target. Optional; the detected record's port is the default.
CONF_LITELLM_PORT = "litellm_port"
# the agent's dedicated counter-scrape cadence (seconds) — the
# services scan keeps its own slow cadence. Pushed to the agent as
# ``metrics_interval``; the fast HA-side metrics feed mirrors it.
# 5 s default keeps live tok/s, J/t and local cost populated while a
# model is generating at a light request/parse load; 1 s is the opt-in
# floor, 60 s the ceiling.
CONF_METRICS_INTERVAL = "metrics_interval"
DEFAULT_METRICS_INTERVAL = 5.0
MIN_METRICS_INTERVAL = 1.0
MAX_METRICS_INTERVAL = 60.0
# cost-tracking master toggle (default on): gates the money sensors
# only — energy, joules-per-token and tokens/s stay regardless.
CONF_COST_TRACKING_ENABLED = "cost_tracking_enabled"
DEFAULT_COST_TRACKING_ENABLED = True
# price + currency come from the Home Assistant ENERGY PANEL (the
# single source of truth — the old energy_price_kwh / token_price_entity
# options are gone; stale stored keys are ignored silently). The FX chain
# converts the litellm USD prices into that display currency: an optional
# FX-rate entity (state = USD->display rate) wins, then the built-in ECB
# daily fetch, then the manual rate below.
CONF_FX_ENTITY = "fx_entity"
CONF_FX_RATE = "fx_rate"
# Optional per-device external energy meter entity (sensor, device_class
# energy) reporting the device's total (wall) usage. When set the
# integration exposes its reading as `external_energy` and prices total
# usage in `total_energy_cost`; token-marginal cost stays onboard-energy
# based. Empty/absent = not configured.
CONF_EXTERNAL_ENERGY_ENTITY = "external_energy_entity"
# ECB eurofxref daily XML — the keyless built-in FX source (EUR-based rates;
# USD->X = rate_X / rate_USD). 24 h cache; offline keeps the stale rate.
ECB_FX_URL = "https://www.ecb.europa.eu/stats/eurofxref/eurofxref-daily.xml"
FX_CACHE_TTL_SECONDS = 24 * 3600.0
# Repair issue raised while cost tracking is ON but the Energy panel carries
# no price for this device's energy entity (issue registry id == translation
# key; strings.json owns the wording).
ISSUE_ENERGY_PRICE = "energy_price_not_configured"
# Retired option keys — kept ONLY so the options-flow migration
# drops them from stored options silently (no consumer reads them again).
RETIRED_OPTION_KEYS: tuple[str, ...] = ("energy_price_kwh", "token_price_entity")

# GLOBAL LiteLLM connection settings -------------------------------
# The proxy is deployment-wide infrastructure: one shared store per HA
# instance (host/port/key, domain storage) that every entry inherits by
# default. The per-entry source selector picks which side the port/key
# fields apply from — the device fields only apply when "device" is chosen.
CONF_LITELLM_SOURCE = "litellm_source"
LITELLM_SOURCE_GLOBAL = "global"
LITELLM_SOURCE_DEVICE = "device"
LITELLM_SOURCES: tuple[str, ...] = (LITELLM_SOURCE_GLOBAL, LITELLM_SOURCE_DEVICE)
DEFAULT_LITELLM_SOURCE = LITELLM_SOURCE_GLOBAL
# The global store's host field. Form-only key: the options flow routes it
# to the shared store and it NEVER persists in entry options.
CONF_LITELLM_HOST = "litellm_host"
# The shared store's identity under hass.data + storage (version 1).
LITELLM_SETTINGS_KEY = "litellm_settings"
LITELLM_STORE_VERSION = 1

# 1 kWh = 3.6 MJ — the energy<->tokens conversion constant (physics, not a
# tunable). Integration gaps beyond this many seconds are skipped (a suspend
# or a long agent outage must not integrate a phantom interval).
JOULES_PER_KWH = 3_600_000.0
MAX_INTEGRATION_GAP_SECONDS = 3600.0

# Cluster grouping: the uuid shared by the ``options`` of
# every member entry of a confirmed cluster; disband = the key removed.
CONF_CLUSTER_GROUP = "cluster_group"
# Device-registry identifier prefix of the cluster device:
# ``(DOMAIN, f"{CLUSTER_DEVICE_PREFIX}<uuid>")``.
CLUSTER_DEVICE_PREFIX = "jolt_cluster_"

# Zeroconf discovery + options-flow keys -------------------
# Every option key round-tripping through the options form is consumed:
# transport mode/intervals, request timeouts, logging verbosity, telemetry
# sections, services scan/cadence/ports, LiteLLM connection, cost/FX/energy,
# updates, cluster membership and the control exposure filters.

# mDNS TXT keys the agent publishes: ``id`` is the discovery
# identity (unique_id); ``api`` mirrors the SRV port; ``board`` is the
# device model string for the discovery card; ``tk`` is the bearer token
# prefilled into the confirm form (absent ⇒ token required in the form).
TXT_KEY_ID = "id"
TXT_KEY_API = "api"
TXT_KEY_BOARD = "board"
TXT_KEY_TOKEN = "tk"

# Telemetry sections — the integration's mirror of the agent's canonical
# SECTIONS (client providers/base.py): the options-flow multiselect and the
# options sanitizer key off this tuple, and ``create_transport`` comma-joins
# the selection into the ``?sections=`` query of both transports (the agent
# narrows its snapshot to the named sections; absent option => no param =>
# the full canonical set, so existing entries keep legacy engine coverage).
# The options form's default selection is all but ``engines`` (OFF list at
# section granularity — per-core/EMC are entity-level Ⓓ via the registry).
CONF_TELEMETRY_SECTIONS = "telemetry_sections"
TELEMETRY_SECTION_CHOICES: tuple[str, ...] = (
    "stats",
    "cpu",
    "gpu",
    "memory",
    "temperature",
    "power",
    "fan",
    "health",
    "engines",
    "disk",
    "board",
)
DEFAULT_TELEMETRY_SECTIONS: tuple[str, ...] = tuple(
    name for name in TELEMETRY_SECTION_CHOICES if name != "engines"
)

# Controls — consumer: the control platforms' expose
# gate). Families mirror ``control.offered_controls`` names plus the writable
# ``gpu_scaling_3d`` number control; the live capability gate stays
# authoritative.
CONF_CONTROLS_ENABLE = "controls_enable"
CONF_CONTROLS_DISABLED = "controls_disabled"
CONTROL_FAMILIES: tuple[str, ...] = (
    "power",
    "drop_caches",
    "nvpmodel",
    "jetson_clocks",
    "fan",
    "suspend",
    "gpu_clock",
    "gpu_scaling_3d",
)

# Services scan: the on/off switch — consumed by ``__init__``: a
# disabled scan creates no ServicesCoordinator at all. The interval key is
# ``CONF_SERVICES_SCAN_INTERVAL`` — reused unchanged
# (one name, one clamp).
CONF_SERVICES_SCAN_ENABLED = "services_scan_enabled"

# Updates: the update-entity channel + the Ⓓ auto-update/maintenance-window knobs.
CONF_UPDATE_CHANNEL = "update_channel"
UPDATE_CHANNEL_STABLE = "stable"
UPDATE_CHANNEL_BETA = "beta"
UPDATE_CHANNELS: tuple[str, ...] = (UPDATE_CHANNEL_STABLE, UPDATE_CHANNEL_BETA)
CONF_AUTO_UPDATE = "auto_update"
CONF_MAINTENANCE_WINDOW = "maintenance_window"

# Update-entity knobs (): manifest poll cadence and the
# manifest source. The default URL is the project's GitHub releases —
# ``latest/download`` always resolves to the newest release's channel
# aggregate; a private deployment serves its own and points the options
# override at that URL.
CONF_UPDATE_CHECK_INTERVAL = "update_check_interval"
DEFAULT_UPDATE_CHECK_INTERVAL_SECONDS = 6 * 3600.0
MIN_UPDATE_CHECK_INTERVAL_SECONDS = 300.0
MAX_UPDATE_CHECK_INTERVAL_SECONDS = 7 * 24 * 3600.0
CONF_UPDATE_MANIFEST_URL = "update_manifest_url"
DEFAULT_MANIFEST_URL = (
    "https://github.com/ms1design/jolt/releases/latest/download/agent-manifest.json"
)

# Cluster: the "force solo" leave ACTION (Advanced) — the
# options flow runs it through ``cluster.async_disband_cluster`` and never
# persists the flag. The join key is ``CONF_CLUSTER_GROUP``.
CONF_CLUSTER_FORCE_SOLO = "cluster_force_solo"

# Transport advanced — consumed by api.resolve_request_timeout() for the
# agent session/LiteLLM requests and by the SSE connect timeout. UI bounds:
# 1–60 s each.
CONF_TIMEOUT_CONNECT = "timeout_connect"
CONF_TIMEOUT_RESPONSE = "timeout_response"
MIN_REQUEST_TIMEOUT_SECONDS = 1.0
MAX_REQUEST_TIMEOUT_SECONDS = 60.0

# Poll-interval UI ceiling — the 2 s floor stays authoritative
# (the coordinator clamps the floor; the form only caps absurd values).
MAX_POLL_INTERVAL_SECONDS = 3600.0

# Logging verbosity knob — applied to the ``custom_components.jolt`` logger
# when explicitly stored in the entry options (absent leaves HA logging alone).
CONF_LOG_LEVEL = "log_level"
LOG_LEVEL_CHOICES: tuple[str, ...] = (
    "debug",
    "info",
    "warning",
    "error",
    "critical",
)
DEFAULT_LOG_LEVEL = "info"
