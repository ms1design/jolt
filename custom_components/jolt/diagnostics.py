"""Integration diagnostics — the entry context, secrets redacted.

Platinum-scale criterion: ``diagnostics`` support via the standard
``async_get_config_entry_diagnostics`` hook. The payload carries the
identity/coordinator snapshot the support flow needs and NOTHING
credential-bearing: every section is recursively redacted with normalized
key matching so the JSON is safe to paste publicly.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any, cast

from homeassistant.components.diagnostics import REDACTED
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .const import CONF_LITELLM_ADMIN_KEY

# Explicit keys kept in addition to normalized token matching below.
REDACT_KEYS = {
    "token",
    "password",
    "passwd",
    "key",
    "api_key",
    "apikey",
    "secret",
    "auth",
    "authorization",
    "credential",
    "credentials",
    "private_key",
    "passphrase",
    "serial",
    "serial_number",
    "hostname",
    "host",
    "ip",
    CONF_LITELLM_ADMIN_KEY,
}

# Normalized key tokens that mark a value as sensitive. Token matching covers
# variants such as ``access_token``, ``client_secret``, ``apiKey`` or ``bearer``
# without redacting unrelated fields (``system``, ``total``, ``user``, ...).
_SENSITIVE_TOKENS = frozenset(
    {
        "token",
        "tokens",
        "secret",
        "secrets",
        "password",
        "passwords",
        "passwd",
        "passphrase",
        "pwd",
        "pass",
        "key",
        "keys",
        "apikey",
        "credential",
        "credentials",
        "auth",
        "authorization",
        "bearer",
        "serial",
        "hostname",
        "host",
        "ip",
    }
)


def _should_redact(key: Any) -> bool:
    """True when a payload key names a credential or identity field."""
    if not isinstance(key, str):
        return False
    if key in REDACT_KEYS:
        return True
    normalized = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", key).lower()
    return bool(set(re.split(r"[^a-z0-9]+", normalized)) & _SENSITIVE_TOKENS)


def _redact(value: Any) -> Any:
    """Recursively mask sensitive keys using normalized key matching."""
    if isinstance(value, Mapping):
        redacted: dict[Any, Any] = {}
        for key, item in value.items():
            if item is None or (isinstance(item, str) and not item):
                redacted[key] = item
            elif _should_redact(key):
                redacted[key] = REDACTED
            elif isinstance(item, Mapping | list | tuple):
                redacted[key] = _redact(item)
            else:
                redacted[key] = item
        return redacted
    if isinstance(value, list | tuple):
        return [_redact(item) for item in value]
    return value


def _runtime_snapshot(entry: ConfigEntry) -> dict[str, Any]:
    """The coordinator payload, {} when the entry is not loaded."""
    runtime = getattr(entry, "runtime_data", None)
    coordinator = getattr(runtime, "coordinator", None) if runtime else None
    data = getattr(coordinator, "data", None)
    if data is None:
        return {}
    if hasattr(data, "__dataclass_fields__"):
        from dataclasses import asdict

        dumped: dict[str, Any] = asdict(data)
        return dumped
    return dict(data)


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: ConfigEntry
) -> dict[str, Any]:
    """The standard diagnostics hook (support flows / the UI's download).

    Every section — including the live identity and the coordinator snapshot
    — is recursively redacted with exact and normalized key matching, so
    credentials or identity fields are never emitted verbatim.
    """
    runtime = getattr(entry, "runtime_data", None)
    identity_raw = getattr(runtime, "identity", None) if runtime else None
    identity = dict(identity_raw) if isinstance(identity_raw, Mapping) else {}
    payload: dict[str, Any] = {
        "entry": {
            "entry_id": entry.entry_id,
            "title": entry.title,
            "domain": entry.domain,
            "version": entry.version,
            "data": dict(entry.data),
            "options": dict(entry.options),
            "state": entry.state.value,
        },
        "runtime": {
            "host": getattr(runtime, "host", None) if runtime else None,
            "port": getattr(runtime, "port", None) if runtime else None,
            "device_id": getattr(runtime, "device_id", None) if runtime else None,
        },
        "identity": identity,
        "coordinator": _runtime_snapshot(entry),
    }
    return cast(dict[str, Any], _redact(payload))
