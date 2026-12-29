#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Mieszko Syty
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# This file is part of jolt-agent, free software: you can redistribute
# it and/or modify it under the terms of the GNU Affero General Public
# License as published by the Free Software Foundation, either version 3
# of the License, or (at your option) any later version.

"""Zero-click preparation of the disposable HA dev stack.

Runs against ``docker compose -f dev/docker-compose.yml`` (see
dev/docker-compose.yml). Two invocations:

1. ``prepare.py --fresh``  — wipe ``dev/ha-config`` and seed it BEFORE the
   first boot (``configuration.yaml`` + the ``.storage/onboarding`` v2 trick
   that auto-marks core_config/analytics done). Run this while the stack is
   DOWN; it also wipes the stored Playwright auth state.
2. ``prepare.py``          — orchestrate a booted stack:
     wait  GET /manifest.json == 200                      (stage 1 readiness)
     POST  /api/onboarding/users                         (fresh config only)
     POST  /auth/token (form-urlencoded) -> access token
     POST  /api/onboarding/integration                   (marks last step)
     WS    config/get_config -> state == RUNNING          (stage 2 readiness)
     WS    auth/long_lived_access_token                  (stable UI auth)
     REST  /api/config/config_entries/flow (handler jolt; jetson legacy
     fallback while a legacy container is still up), flat body
     wait  entities present (coordinator poll against the agent succeeded)
     WS    lovelace/resources/create + dashboards/create + config/save
     write e2e/playwright/.auth/hass.json (storageState, localStorage
           hassTokens, exact origin) + stack.json (ids for the tests)

Idempotent: a warm re-run (existing .storage) skips onboarding (reuses the
stored long-lived token), skips the config entry if one exists, updates the
Lovelace resource URL in place when the bundle version changed (cache
busting), and regenerates the dashboard views over the same url_path. Auth
codes are single-use and live 10 minutes — always minted fresh, never
cached.

Stdlib-only on purpose (no pip install in the loop): the WebSocket client is
a minimal RFC 6455 implementation sufficient for the HA websocket API
(text frames, ping/pong, one command at a time).

API shapes are source-verified against home-assistant/core; the onboarding
contract is identical 2025.1 -> current. Username MUST be lowercase.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import shutil
import socket
import struct
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent

DEFAULT_USERNAME = "dev"
DEFAULT_PASSWORD = "dev-pass-12345"
DEFAULT_AGENT_HOST = "agent"  # compose service name
DEFAULT_AGENT_PORT = 8720
DEFAULT_DASHBOARD_PATH = "jetson-e2e"
# The integration serves its own card bundle (BYO-frontend) from
# custom_components/jolt/www/ at /jolt/jolt-ha-card.js.
CARD_RESOURCE_PATH = "/jolt/jolt-ha-card.js"
LEGACY_CARD_URL_PREFIX = "/local/jetson"
CARD_RESOURCE_FILENAME = "jolt-ha-card.js"


def _dev_env_value(key: str) -> str | None:
    """Read a key from the environment or dev/.env (compose's env file)."""
    if os.environ.get(key):
        return os.environ[key]
    try:
        lines = (REPO_ROOT / "dev" / ".env").read_text(encoding="utf-8").splitlines()
    except OSError:
        return None
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        name, _, value = line.partition("=")
        name = name.strip()
        if name.startswith("export "):
            name = name[len("export ") :].strip()
        if name == key:
            return value.strip().strip('"').strip("'") or None
    return None


# The extra view rendering BOTH custom card types with real registry data
# (one view for the whole dashboard, not one per device — the native
# per-device views stay the native-card validation surface untouched).
CUSTOM_VIEW_TITLE = "Custom cards"
LLAT_CLIENT_NAME = "jetson-e2e"
LLAT_LIFESPAN_DAYS = 1

CONFIGURATION_YAML = """\
# Minimal dev-stack config (taste-test pattern). frontend pulls in auth,
# onboarding, config entries, lovelace and the websocket API; `config:`
# registers the config/get_config websocket command used as the fully-booted
# (WS RUNNING) readiness gate.
frontend:
config:
energy:
logger:
  default: error
"""

# The v2 storage envelope migrates (v2->v4) with core_config + analytics
# pre-marked done, killing the demo-integration noise on boot.
ONBOARDING_SEED = {
    "version": 2,
    "minor_version": 1,
    "key": "onboarding",
    "data": {"done": []},
}

# ------------------------------------------------------- dev-only energy fixture

# DEV-ONLY virtual house meter (dev-stack packages; NEVER ships in the
# integration): sums every energy sensor the jolt integration exposes, so
# the Energy panel's grid section has an entity to tariff — no physical
# meter needed. Re-evaluates as devices come and go; a temporarily
# unavailable device counts 0 until back (dev-acceptable; the panel's
# untracked bucket absorbs the dip).
DEV_METER_UNIQUE_ID = "jolt_house_energy_dev"
DEV_METER_ENTITY = "sensor.jolt_house_energy_dev"
DEV_METER_PRICE = 1.0  # dev tariff: PLN/kWh, trivial mental math
JOLT_DEV_PACKAGE_YAML = """\
# DEV-ONLY (jolt dev stack, seeded by prepare.py): virtual house meter for
# Energy-panel experiments — the sum of every energy sensor the jolt
# integration exposes. Not part of the integration; lives only in the
# dev config dir. Requires an HA (re)start after first seeding.
template:
  - sensor:
      - name: Jolt house energy dev
        unique_id: jolt_house_energy_dev
        device_class: energy
        state_class: total_increasing
        unit_of_measurement: "kWh"
        state: >
          {{ integration_entities('jolt')
             | select('match', '^sensor\\..*_energy$')
             | map('states') | map('float', 0) | sum | round(3) }}
"""


# ------------------------------------------------------- resource URL / version


def card_bundle_version(repo_root: Path = REPO_ROOT) -> str | None:
    """Version stamped into the card-resource URL (cache busting).

    HA serves ``/local`` with ``Cache-Control: public, max-age=2678400``
    (31 days) and the resource URL carries no version by default — a
    browser that ever fetched an older bundle keeps it for a month
    (dynamic ``import()`` of the same URL never revalidates inside
    max-age). The key is ``<pkg version>-<bundle md5[:8]>``: the version
    from ``frontend/package.json`` (fallback: the integration manifest)
    plus the CONTENT hash of the built bundle, so every rebuild — not
    only release version bumps — rotates the cache key. A missing
    bundle degrades to the bare version; neither present, ``None``.
    """
    version: str | None = None
    for rel in ("custom_components/jolt/manifest.json", "frontend/package.json"):
        try:
            data = json.loads((repo_root / rel).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        version = data.get("version")
        if version:
            version = str(version)
            break
    digest = _card_bundle_digest(repo_root)
    if version and digest:
        return f"{version}-{digest[:8]}"
    return version


def _card_bundle_digest(repo_root: Path = REPO_ROOT) -> str | None:
    """md5 of the served bundle — ``None`` when it is absent."""
    for rel in (
        Path("custom_components") / "jolt" / "www" / "jolt-ha-card.js",
        Path("frontend") / "dist" / "jolt-ha-card.js",
    ):
        bundle = repo_root / rel
        try:
            return hashlib.md5(bundle.read_bytes()).hexdigest()
        except OSError:
            continue
    return None


def card_resource_url(repo_root: Path = REPO_ROOT) -> str:
    """The resource URL with the ``?v=`` cache-busting query (bare path
    when no version is discoverable)."""
    version = card_bundle_version(repo_root)
    return f"{CARD_RESOURCE_PATH}?v={version}" if version else CARD_RESOURCE_PATH


def resolve_card_url(base: str, token: str, repo_root: Path = REPO_ROOT) -> str:
    """The card module URL the RUNNING container can actually serve.

    The canonical ``/jolt/`` prefix is the integration-served static path
    (BYO-frontend); the legacy ``/local/jolt/`` and ``/local/jetson/``
    prefixes remain probed for stale dev stacks. Probe (HTTP GET on the
    versioned URL) — canonical wins when reachable.
    """
    version = card_bundle_version(repo_root)
    query = f"?v={version}" if version else ""
    for prefix in ("/jolt", "/local/jolt", "/local/jetson"):
        url = f"{prefix}/{CARD_RESOURCE_FILENAME}{query}"
        status, _body = _request("GET", f"{base}{url}", bearer=token)
        if status == 200:
            if prefix != "/jolt":
                print(
                    "[prepare] NOTE /jolt not served yet — the running "
                    "container predates the integration-served card; the "
                    "legacy prefix serves the bundle until the stack is recreated"
                )
            return url
    # neither reachable: canonical anyway (registration is the truth the
    # browser retries against)
    return f"{CARD_RESOURCE_PATH}{query}"


class PrepareError(RuntimeError):
    """Fatal, user-facing preparation failure."""


# ------------------------------------------------------------------ HTTP helpers


def _request(
    method: str,
    url: str,
    *,
    bearer: str | None = None,
    json_body: Any | None = None,
    form_body: dict[str, str] | None = None,
    timeout: float = 30.0,
) -> tuple[int, Any]:
    """One HTTP request; returns (status, parsed-body-or-text). Never raises
    for HTTP error statuses — the caller decides what is acceptable."""
    data: bytes | None = None
    headers = {"Accept": "application/json"}
    if bearer:
        headers["Authorization"] = f"Bearer {bearer}"
    if json_body is not None:
        data = json.dumps(json_body).encode()
        headers["Content-Type"] = "application/json"
    elif form_body is not None:
        data = urllib.parse.urlencode(form_body).encode()
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            status = resp.status
    except urllib.error.HTTPError as exc:  # error statuses are data here
        raw = exc.read()
        status = exc.code
    except (urllib.error.URLError, OSError) as exc:
        # Connection resets during HA's boot transitions are retryable —
        # status 0 is never an acceptable HTTP result for any caller.
        return 0, f"<connection error: {exc}>"
    body: Any = raw.decode(errors="replace")
    if raw[:1] in (b"{", b"["):
        try:
            body = json.loads(raw)
        except json.JSONDecodeError:
            pass
    return status, body


def get_json(url: str, *, bearer: str | None = None) -> tuple[int, Any]:
    return _request("GET", url, bearer=bearer)


def wait_for(
    description: str,
    probe: Any,
    *,
    timeout: float,
    interval: float = 2.0,
) -> Any:
    """Poll ``probe()`` until truthy; return its value or raise PrepareError."""
    deadline = time.monotonic() + timeout
    last: Any = None
    while time.monotonic() < deadline:
        try:
            last = probe()
        except Exception as exc:  # noqa: BLE001 — probe errors are retryable
            last = f"<error: {exc}>"
        if last:
            return last
        time.sleep(interval)
    raise PrepareError(
        f"timed out after {timeout:.0f}s waiting for {description} (last: {last})"
    )


# ------------------------------------------------------- minimal WebSocket client


class WebSocketError(RuntimeError):
    """WebSocket handshake/protocol/close failure."""


class MiniWebSocket:
    """Minimal RFC 6455 client: text frames + ping/pong, one command at a time.

    Enough for the HA websocket API (auth + small JSON results); not a general
    client (no extensions, no fragmentation abuse — continuations are handled).
    """

    def __init__(
        self, host: str, port: int, path: str = "/api/websocket", timeout: float = 15.0
    ):
        self._sock = socket.create_connection((host, port), timeout=timeout)
        self._sock.settimeout(timeout)
        self._buf = b""
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        handshake = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: {host}:{port}\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            "Sec-WebSocket-Version: 13\r\n\r\n"
        )
        self._sock.sendall(handshake.encode("ascii"))
        # _read_until leaves any post-header bytes in self._buf for the
        # frame stream — do NOT reassign it here.
        head = self._read_until(b"\r\n\r\n")
        status_line = head.split(b"\r\n", 1)[0].decode("ascii", "replace")
        if "101" not in status_line:
            raise WebSocketError(f"handshake failed: {status_line!r}")

    # -- framing

    def _recv_exact(self, count: int) -> bytes:
        while len(self._buf) < count:
            chunk = self._sock.recv(65536)
            if not chunk:
                raise WebSocketError("connection closed by server")
            self._buf += chunk
        out, self._buf = self._buf[:count], self._buf[count:]
        return out

    def _read_until(self, marker: bytes) -> bytes:
        while marker not in self._buf:
            chunk = self._sock.recv(65536)
            if not chunk:
                raise WebSocketError("connection closed during handshake")
            self._buf += chunk
        idx = self._buf.index(marker) + len(marker)
        out, self._buf = self._buf[:idx], self._buf[idx:]
        return out

    def _recv_frame(self) -> tuple[bool, int, bytes]:
        head = self._recv_exact(2)
        fin = bool(head[0] & 0x80)
        opcode = head[0] & 0x0F
        masked = bool(head[1] & 0x80)
        length = head[1] & 0x7F
        if length == 126:
            length = struct.unpack("!H", self._recv_exact(2))[0]
        elif length == 127:
            length = struct.unpack("!Q", self._recv_exact(8))[0]
        mask = self._recv_exact(4) if masked else b""
        payload = self._recv_exact(length) if length else b""
        if mask:
            payload = bytes(byte ^ mask[i % 4] for i, byte in enumerate(payload))
        return fin, opcode, payload

    def _send_frame(self, opcode: int, payload: bytes) -> None:
        mask = os.urandom(4)
        length = len(payload)
        # RFC 6455 §5.2: byte 2 carries the MASK bit AND the length flag
        # together (0x80 | flag) — never as separate bytes.
        header = bytearray([0x80 | opcode])
        if length < 126:
            header.append(0x80 | length)
        elif length < 65536:
            header.append(0x80 | 126)
            header.extend(struct.pack("!H", length))
        else:
            header.append(0x80 | 127)
            header.extend(struct.pack("!Q", length))
        header.extend(mask)
        masked = bytes(byte ^ mask[i % 4] for i, byte in enumerate(payload))
        self._sock.sendall(bytes(header) + masked)

    def send_text(self, text: str) -> None:
        self._send_frame(0x1, text.encode("utf-8"))

    def recv_text(self) -> str:
        """One logical message (continuation frames joined)."""
        chunks: list[bytes] = []
        while True:
            fin, opcode, payload = self._recv_frame()
            if opcode == 0x9:  # ping -> pong
                self._send_frame(0xA, payload)
                continue
            if opcode == 0x8:  # close
                raise WebSocketError("server closed the connection")
            if opcode in (0x0, 0x1):
                chunks.append(payload)
            if fin:
                break
        return b"".join(chunks).decode("utf-8", "replace")

    def close(self) -> None:
        try:
            self._send_frame(0x8, b"")
        except OSError:
            pass
        self._sock.close()


class HassWebSocket:
    """Authenticated HA websocket session: auth handshake + command calls."""

    def __init__(self, host: str, port: int, token: str, timeout: float = 15.0):
        self._ws = MiniWebSocket(host, port, timeout=timeout)
        hello = json.loads(self._ws.recv_text())
        if hello.get("type") != "auth_required":
            raise WebSocketError(f"expected auth_required, got {hello!r}")
        self._ws.send_text(json.dumps({"type": "auth", "access_token": token}))
        result = json.loads(self._ws.recv_text())
        if result.get("type") != "auth_ok":
            raise WebSocketError(f"auth failed: {result!r}")
        self._next_id = 0

    def call(self, msg_type: str, /, **params: Any) -> Any:
        """Send one command; return its ``result`` (raises on ``success: false``)."""
        self._next_id += 1
        msg_id = self._next_id
        self._ws.send_text(json.dumps({"id": msg_id, "type": msg_type, **params}))
        while True:
            message = json.loads(self._ws.recv_text())
            if message.get("id") == msg_id and message.get("type") == "result":
                if not message.get("success"):
                    raise WebSocketError(f"{msg_type} failed: {message.get('error')!r}")
                return message.get("result")

    def close(self) -> None:
        self._ws.close()


# ------------------------------------------------------------------ seeding / fresh


def seed_config(config_dir: Path) -> None:
    """Ensure the minimal config + onboarding seed exist (idempotent)."""
    config_dir.mkdir(parents=True, exist_ok=True)
    configuration = config_dir / "configuration.yaml"
    if not configuration.exists():
        configuration.write_text(CONFIGURATION_YAML, encoding="utf-8")
    # DEV-ONLY energy fixture: the virtual house meter package + its include.
    # Rewritten on every seed so the constant stays the source of truth; the
    # include is appended once (idempotent marker check).
    packages_dir = config_dir / "packages"
    packages_dir.mkdir(exist_ok=True)
    dev_pkg = packages_dir / "jolt_dev.yaml"
    if (
        not dev_pkg.exists()
        or dev_pkg.read_text(encoding="utf-8") != JOLT_DEV_PACKAGE_YAML
    ):
        dev_pkg.write_text(JOLT_DEV_PACKAGE_YAML, encoding="utf-8")
    current = configuration.read_text(encoding="utf-8")
    if "include_dir_named packages" not in current:
        configuration.write_text(
            current.rstrip("\n")
            + "\n\n# DEV-ONLY: jolt dev fixtures (virtual house meter et al.).\n"
            "homeassistant:\n  packages: !include_dir_named packages\n",
            encoding="utf-8",
        )
    storage_dir = config_dir / ".storage"
    storage_dir.mkdir(exist_ok=True)
    onboarding = storage_dir / "onboarding"
    if not onboarding.exists():
        onboarding.write_text(json.dumps(ONBOARDING_SEED), encoding="utf-8")


def wipe(dir_path: Path) -> None:
    if not dir_path.exists():
        return
    try:
        shutil.rmtree(dir_path)
    except PermissionError as exc:
        # The HA container writes as root; a user-level wipe then hits
        # root-owned files. Fall back to a throwaway root container (the
        # e2e flow always has docker available).
        import subprocess

        docker = shutil.which("docker")
        if docker:
            proc = subprocess.run(
                [
                    docker,
                    "run",
                    "--rm",
                    "-v",
                    f"{dir_path}:/wipe",
                    "python:3.13-slim",
                    "sh",
                    "-c",
                    "find /wipe -mindepth 1 -delete",
                ],
                capture_output=True,
                text=True,
            )
            if proc.returncode == 0:
                return
        raise PrepareError(
            f"cannot wipe {dir_path}: {exc}. Root-owned files (written by the "
            "HA container) block the wipe; remove them with "
            f"`sudo rm -rf {dir_path}` or the docker fallback, then re-run."
        ) from exc


# ------------------------------------------------------------------ onboarding


def create_owner(base: str, username: str, password: str, timeout: float) -> str:
    """POST /api/onboarding/users (lowercase username!) -> auth_code."""
    client_id = f"{base}/"
    body = {
        "name": "Jetson Dev",
        "username": username,
        "password": password,
        "client_id": client_id,
        "language": "en",
    }
    # taste-test retries this call: the view can answer 5xx briefly while
    # the instance finishes booting.
    deadline = time.monotonic() + timeout
    attempt = 0
    while time.monotonic() < deadline:
        attempt += 1
        status, payload = _request(
            "POST", f"{base}/api/onboarding/users", json_body=body
        )
        if status == 200 or status == 201:
            auth_code = (
                (payload or {}).get("auth_code") if isinstance(payload, dict) else None
            )
            if auth_code:
                return str(auth_code)
        if status == 400 and isinstance(payload, dict):
            raise PrepareError(f"onboarding/users rejected: {payload!r}")
        time.sleep(0.5)
    raise PrepareError(
        f"onboarding/users never yielded an auth_code ({attempt} attempts)"
    )


def exchange_auth_code(base: str, auth_code: str) -> dict[str, Any]:
    """/auth/token is form-urlencoded (NOT JSON) — the view does request.post()."""
    status, payload = _request(
        "POST",
        f"{base}/auth/token",
        form_body={
            "client_id": f"{base}/",
            "grant_type": "authorization_code",
            "code": auth_code,
        },
    )
    if status != 200 or not isinstance(payload, dict) or "access_token" not in payload:
        raise PrepareError(f"/auth/token failed: HTTP {status} {payload!r}")
    return payload


def login_password(base: str, username: str, password: str) -> str:
    """Interactive-auth re-login: the stored LLAT went stale (HA restarts
    regenerate the session binding) but the credentials in stack.json are
    canonical. The legacy auth-provider flow: login_form -> token exchange.
    """
    client_id = f"{base}/"
    status, flow = _request(
        "POST",
        f"{base}/auth/login_flow",
        json_body={
            "client_id": client_id,
            "handler": ["homeassistant", None],
            "redirect_uri": client_id,
        },
    )
    if status != 200 or not isinstance(flow, dict) or flow.get("type") != "form":
        raise PrepareError(f"/auth/login_form failed: HTTP {status} {flow!r}")
    flow_id = flow.get("flow_id")
    if not flow_id:
        raise PrepareError(f"login flow has no id: {flow!r}")
    status, result = _request(
        "POST",
        f"{base}/auth/login_flow/{flow_id}",
        # the step POST re-carries client_id — the flow view validates it on
        # every hop, not only the entry
        json_body={
            "client_id": client_id,
            "username": username,
            "password": password,
        },
    )
    if status != 200 or not isinstance(result, dict):
        raise PrepareError(f"credential login failed: HTTP {status} {result!r}")
    if result.get("type") != "create_entry":
        raise PrepareError(f"credential login did not complete: {result!s}")
    auth_code = str(result["result"])
    tokens = exchange_auth_code(base, auth_code)
    return str(tokens["access_token"])


def finish_onboarding(base: str, access_token: str) -> None:
    """Mark the last onboarding step (integration) done via the API."""
    client_id = f"{base}/"
    status, payload = _request(
        "POST",
        f"{base}/api/onboarding/integration",
        bearer=access_token,
        json_body={"client_id": client_id, "redirect_uri": client_id},
    )
    if status != 200 and status != 201:
        raise PrepareError(f"onboarding/integration failed: HTTP {status} {payload!r}")


# ------------------------------------------------------------------ stack orchestration


def create_entry_full(
    base: str, token: str, agent_host: str, agent_port: int, agent_token: str
) -> None:
    """Manual-add flow over REST. The whole JSON body IS the user_input
    (flat fields — data_entry_flow passes it verbatim), verified in-repo by
    scripts/e2e_lan.sh against 2025.1.4. Idempotent: an existing entry
    short-circuits. The domain is jolt — a jolt entry wins; a legacy
    jetson entry is KEPT (the running container serves the legacy code)
    with a transition note, and the flow handler tries jolt then falls
    back to jetson for the not-yet-recreated container."""
    bearer = token
    for domain in ("jolt", "jetson"):
        status, entries = get_json(
            f"{base}/api/config/config_entries/entry?domain={domain}",
            bearer=bearer,
        )
        if status == 200 and isinstance(entries, list) and entries:
            print(
                f"[prepare] config entry already present "
                f"({entries[0].get('title', '?')}, domain {domain}) — skip"
            )
            if domain == "jetson":
                print(
                    "[prepare] NOTE legacy jetson entry active — the container "
                    "still runs the legacy integration; recreate the stack "
                    "(docker compose down/up) to load domain jolt"
                )
            return
    status, form = _request(
        "POST",
        f"{base}/api/config/config_entries/flow",
        bearer=bearer,
        json_body={"handler": "jolt"},
    )
    if (status != 200 or not isinstance(form, dict)) or not form.get("flow_id"):
        status, form = _request(
            "POST",
            f"{base}/api/config/config_entries/flow",
            bearer=bearer,
            json_body={"handler": "jetson"},
        )
    if status != 200 or not isinstance(form, dict) or not form.get("flow_id"):
        raise PrepareError(f"config flow init failed: HTTP {status} {form!r}")
    status, result = _request(
        "POST",
        f"{base}/api/config/config_entries/flow/{form['flow_id']}",
        bearer=bearer,
        json_body={"host": agent_host, "port": agent_port, "token": agent_token},
    )
    if not isinstance(result, dict):
        raise PrepareError(f"config flow submit failed: HTTP {status} {result!r}")
    flow_type = result.get("type")
    if flow_type == "create_entry":
        entry_id = (result.get("result") or {}).get("entry_id", "?")
        print(f"[prepare] config entry created (entry_id={entry_id})")
    elif flow_type in ("form", "abort", "external"):
        # "abort ... already_configured" races a concurrent creation — acceptable.
        print(
            f"[prepare] flow ended as {flow_type!r} ({result.get('reason', '')}) — assuming OK"
        )
    else:
        raise PrepareError(f"unexpected flow result type {flow_type!r}: {result!r}")


def wait_for_entities(base: str, token: str, timeout: float) -> None:
    """Wait until the coordinator's first poll against the agent produced
    entities (the entry is fully loaded)."""

    def probe() -> str | None:
        status, states = get_json(f"{base}/api/states", bearer=token)
        if status != 200 or not isinstance(states, list):
            return None
        for state in states:
            if str(state.get("entity_id", "")).endswith("_cpu_utilization"):
                return str(state["entity_id"])
        return None

    try:
        wait_for("a jolt sensor entity", probe, timeout=timeout, interval=2.0)
    except PrepareError as exc:
        raise PrepareError(
            f"{exc} — check `docker compose -f dev/docker-compose.yml logs ha` "
            "(the entry may sit in SETUP_RETRY if the agent token/host is wrong)"
        ) from exc


def registry_ids(ws: HassWebSocket) -> tuple[str, str, dict[str, str]]:
    """Resolve (device_id, device_registry_id, entityId map) from the registries."""
    devices = ws.call("config/device_registry/list") or []
    device_id = ""
    registry_id = ""
    for device in devices:
        for identifier in device.get("identifiers", []):
            if isinstance(identifier, list) and len(identifier) == 2:
                domain, value = identifier
                if domain in ("jolt", "jetson"):
                    device_id = str(value)
                    registry_id = str(device.get("id", ""))
    entities = ws.call("config/entity_registry/list") or []
    entity_map: dict[str, str] = {}
    for entity in entities:
        unique = str(entity.get("unique_id", ""))
        entity_id = str(entity.get("entity_id", ""))
        domain = entity_id.split(".", 1)[0]
        if unique.endswith("-cpu_utilization") and domain == "sensor":
            entity_map["cpu"] = entity_id
        elif unique.endswith("-agent_connected"):
            entity_map["agentConnected"] = entity_id
        elif unique.endswith("-agent") and domain == "update":
            entity_map["update"] = entity_id
    if not entity_map:
        raise PrepareError(
            "entity registry has no integration entities — entry not loaded?"
        )
    return device_id, registry_id, entity_map


# ------------------------------------------------------------ device views --


def _slugify(title: str, used: set[str]) -> str:
    """URL-safe unique lovelace view path from a device title."""
    base = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-") or "device"
    slug, n = base, 2
    while slug in used:
        slug = f"{base}-{n}"
        n += 1
    used.add(slug)
    return slug


# Cluster-device entities carry stable unique ids ``cluster-<uuid4>-<suffix>``
# (cluster.py ``ClusterEntity``); the positional check mirrors the card's own
# resolver (frontend ``ha-data.ts`` ``clusterSuffix``) exactly, so prepare and
# card agree on what "a cluster device exists" means.
CLUSTER_UNIQUE_PREFIX = "cluster-"
CLUSTER_UUID_LENGTH = 36  # canonical uuid4 str length (8-4-4-4-12 + hyphens)


def _is_cluster_entity(entity: dict[str, Any]) -> bool:
    unique_id = str(entity.get("unique_id") or "")
    if not unique_id.startswith(CLUSTER_UNIQUE_PREFIX):
        return False
    rest = unique_id[len(CLUSTER_UNIQUE_PREFIX) :]
    return len(rest) > CLUSTER_UUID_LENGTH and rest[CLUSTER_UUID_LENGTH] == "-"


def _gauge_worthy(state: dict[str, Any] | None) -> bool:
    """Percent / temperature sensors render as gauges (0-100 arc envelope)."""
    attrs = (state or {}).get("attributes") or {}
    unit = str(attrs.get("unit_of_measurement") or "")
    return bool(
        unit == "%"
        or attrs.get("device_class") == "temperature"
        or unit in ("°C", "°F")
    )


def _device_cards(
    entities: list[dict[str, Any]], states: dict[str, dict[str, Any]]
) -> list[dict[str, Any]]:
    """Domain→native-card mapping for one device's entities.

    Validated against the pinned frontend (20250109.2): gauges for percent /
    temperature sensors; passive state in entities cards; control domains as
    tiles — native toggle/press, plus the card features the frontend ships
    (`fan-speed`, `select-options`, `numeric-input`, `update-actions`);
    unknown domains fall back to a plain tile. Every entity lands in exactly
    one card — nothing dropped, nothing duplicated.
    """
    buckets: dict[str, list[str]] = {}
    for entity in sorted(entities, key=lambda e: str(e.get("entity_id", ""))):
        entity_id = str(entity.get("entity_id") or "")
        if entity_id:
            buckets.setdefault(entity_id.split(".", 1)[0], []).append(entity_id)

    cards: list[dict[str, Any]] = []
    gauges: list[str] = []
    sensors: list[str] = []
    for entity_id in buckets.get("sensor", []):
        (gauges if _gauge_worthy(states.get(entity_id)) else sensors).append(entity_id)
    for entity_id in gauges:
        cards.append({"type": "gauge", "entity": entity_id, "min": 0, "max": 100})
    if sensors:
        cards.append({"type": "entities", "title": "Sensors", "entities": sensors})
    if buckets.get("binary_sensor"):
        cards.append(
            {
                "type": "entities",
                "title": "Binary sensors",
                "entities": buckets["binary_sensor"],
            }
        )
    for domain, feature in (
        ("switch", None),
        ("fan", [{"type": "fan-speed"}]),
        ("button", None),
        ("select", [{"type": "select-options"}]),
        ("number", [{"type": "numeric-input"}]),
        ("update", [{"type": "update-actions"}]),
    ):
        for entity_id in buckets.get(domain, []):
            card: dict[str, Any] = {"type": "tile", "entity": entity_id}
            if feature:
                card["features"] = [dict(f) for f in feature]
            cards.append(card)
    handled = {
        "sensor",
        "binary_sensor",
        "switch",
        "fan",
        "button",
        "select",
        "number",
        "update",
    }
    for domain, entity_ids in sorted(buckets.items()):
        if domain in handled:
            continue
        for entity_id in entity_ids:
            # Unknown domain: plain tile still renders state + more-info.
            cards.append({"type": "tile", "entity": entity_id})
    return cards


def jolt_dashboard_views(ws: HassWebSocket) -> list[dict[str, Any]]:
    """The dashboard view set: per-device native views + custom-cards view.

    Enumeration is registry truth (`config/entity_registry/list`, platform
    ``jolt``) — covers the primary device and any cluster/secondary
    devices alike. View title = device name (name_by_user first); path =
    slugified title, deduped. The per-device tab set doubles as the
    manual+automated validation surface: every entity of the device is
    rendered exactly once on NATIVE cards.

    The trailing "Custom cards" view is the dedicated custom-card surface
    (design call: ONE extra view for the whole dashboard, not one per
    device — it keeps the native validation views untouched and gives the
    custom cards a single place to be seen):

    - one `custom:jolt-device-card` per device (bound via `device:`),
    - one `custom:jolt-cluster-card` per cluster device — gated on the
      registry actually hosting `cluster-<uuid>-…` entities (none in the
      dev stack today, so the card is simply absent there).
    """
    devices = ws.call("config/device_registry/list") or []
    entities = ws.call("config/entity_registry/list") or []
    states = {str(s.get("entity_id")): s for s in (ws.call("get_states") or [])}

    titles = {
        str(d["id"]): str(d.get("name_by_user") or d.get("name") or d["id"])
        for d in devices
        if d.get("id")
    }
    by_device: dict[str, list[dict[str, Any]]] = {}
    for entity in entities:
        if str(entity.get("platform") or "") not in ("jolt", "jetson"):
            continue
        if entity.get("disabled_by"):
            # Integration-disabled entities have no runtime state — a card
            # referencing one renders as a permanent lovelace "Entity not
            # found" error. The enabled set is the renderable contract.
            continue
        device_id = entity.get("device_id")
        if not device_id or not entity.get("entity_id"):
            continue
        by_device.setdefault(str(device_id), []).append(entity)

    if not by_device:
        raise PrepareError("no integration devices with entities — entry not loaded?")

    ordered = sorted(
        by_device.items(), key=lambda item: titles.get(item[0], item[0]).lower()
    )

    views: list[dict[str, Any]] = []
    used_paths: set[str] = set()
    for device_id, device_entities in ordered:
        title = titles.get(device_id, device_id)
        views.append(
            {
                "path": _slugify(title, used_paths),
                "title": title,
                "cards": _device_cards(device_entities, states),
            }
        )

    cards: list[dict[str, Any]] = [
        {"type": "custom:jolt-device-card", "device": device_id}
        for device_id, _ in ordered
    ]
    cards.extend(
        {"type": "custom:jolt-cluster-card", "cluster": device_id}
        for device_id, device_entities in ordered
        if any(_is_cluster_entity(entity) for entity in device_entities)
    )
    views.append(
        {
            "path": _slugify(CUSTOM_VIEW_TITLE, used_paths),
            "title": CUSTOM_VIEW_TITLE,
            "cards": cards,
        }
    )
    return views


def ensure_lovelace(ws: HassWebSocket, resource_url: str) -> str:
    """Register the card resource + upsert the dashboard.

    Idempotent: the resource entry is matched by PATH (the ``?v=`` query
    ignored) and updated IN PLACE when the URL changes (versioned
    cache-busting) — never duplicated; the dashboard is created only when
    missing and its config is REGENERATED from the live entity registry on
    every run, saved over the same url_path (views replaced, never
    duplicated). The dashboard carries the per-device native-card views
    plus the dedicated "Custom cards" view.
    Returns the dashboard URL path."""
    resources = ws.call("lovelace/resources/list") or []
    # match ANY registered URL carrying the bundle filename — the
    # transition re-points the entry in place instead of duplicating
    existing = next(
        (
            resource
            for resource in resources
            if str(resource.get("url") or "")
            .split("?", 1)[0]
            .endswith(f"/{CARD_RESOURCE_FILENAME}")
        ),
        None,
    )
    if existing is None:
        ws.call("lovelace/resources/create", res_type="module", url=resource_url)
        print(f"[prepare] lovelace resource created ({resource_url})")
    elif existing.get("url") != resource_url:
        ws.call(
            "lovelace/resources/update",
            resource_id=existing["id"],
            url=resource_url,
        )
        print(
            f"[prepare] lovelace resource updated "
            f"({existing.get('url')} -> {resource_url})"
        )
    # Retire the legacy jetson resource path (best-effort — a missing
    # entry or an old HA shape must never fail the run)
    legacy_path = f"{LEGACY_CARD_URL_PREFIX}/jetson-ha-card.js"
    if True:
        legacy = next(
            (
                resource
                for resource in resources
                if str(resource.get("url") or "").split("?", 1)[0] == legacy_path
            ),
            None,
        )
        if legacy is not None:
            try:
                ws.call(
                    "lovelace/resources/delete",
                    resource_id=legacy["id"],
                )
                print(f"[prepare] legacy resource removed ({legacy_path})")
            except Exception as exc:  # noqa: BLE001 — best-effort by contract
                print(
                    f"[prepare] legacy resource delete failed ({exc}) — "
                    "remove it manually under Settings > Dashboards"
                )
    dashboards = ws.call("lovelace/dashboards/list") or []
    existing = next(
        (d for d in dashboards if d.get("url_path") == DEFAULT_DASHBOARD_PATH), None
    )
    if existing is None:
        ws.call(
            "lovelace/dashboards/create",
            url_path=DEFAULT_DASHBOARD_PATH,
            title="Jetson E2E",
            mode="storage",
            require_admin=False,
            show_in_sidebar=True,
        )
        print(f"[prepare] dashboard created (/{DEFAULT_DASHBOARD_PATH})")
    views = jolt_dashboard_views(ws)
    print(
        f"[prepare] dashboard views: "
        + ", ".join(f"{v['title']} ({len(v['cards'])} cards)" for v in views)
    )
    ws.call(
        "lovelace/config/save",
        url_path=DEFAULT_DASHBOARD_PATH,
        config={"title": "Jetson E2E", "views": views},
    )
    return DEFAULT_DASHBOARD_PATH


def ensure_dev_energy_source(ws: HassWebSocket) -> bool:
    """DEV-ONLY: point the Energy panel's grid section at the dev meter.

    Idempotent: appends a grid source priced from the virtual house meter
    only when no source references it yet; user edits to other sources and
    legs are preserved verbatim (read-modify-write of the whole prefs).
    Returns True when a change was saved.
    """
    try:
        prefs = ws.call("energy/get_prefs") or {}
    except WebSocketError as err:
        if "No prefs" not in str(err):
            raise
        prefs = {}
    sources = [s for s in prefs.get("energy_sources") or [] if isinstance(s, dict)]
    for source in sources:
        if source.get("type") != "grid":
            continue
        # 2026.12 unified grid shape: the import meter sits flat on the
        # source (the legacy flow_from arrays are migrated on read)
        if source.get("stat_energy_from") == DEV_METER_ENTITY:
            #        already wired — warm re-run
            return False
    sources.append(
        {
            "type": "grid",
            "stat_energy_from": DEV_METER_ENTITY,
            "stat_cost": None,
            "entity_energy_price": None,
            "number_energy_price": DEV_METER_PRICE,
        }
    )
    ws.call("energy/save_prefs", energy_sources=sources)
    return True


def write_auth_state(auth_dir: Path, base: str, llat: str) -> None:
    """Playwright storageState: localStorage hassTokens = LLAT AuthData
    (createLongLivedTokenAuth shape) at the EXACT origin — a mismatched
    origin makes the frontend treat the token as foreign and log out."""
    auth_data = {
        "hassUrl": base,
        "clientId": None,
        "expires": int(time.time() * 1000) + 10**11,
        "refresh_token": "",
        "access_token": llat,
    }
    storage = {
        "cookies": [],
        "origins": [
            {
                "origin": base,
                "localStorage": [
                    {"name": "hassTokens", "value": json.dumps(auth_data)},
                ],
            }
        ],
    }
    auth_dir.mkdir(parents=True, exist_ok=True)
    (auth_dir / "hass.json").write_text(json.dumps(storage, indent=2), encoding="utf-8")


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--base-url", default=os.environ.get("E2E_HA_BASE", "http://localhost:8123")
    )
    parser.add_argument(
        "--config-dir", type=Path, default=REPO_ROOT / "dev" / "ha-config"
    )
    parser.add_argument(
        "--auth-dir", type=Path, default=REPO_ROOT / "e2e" / "playwright" / ".auth"
    )
    parser.add_argument("--username", default=DEFAULT_USERNAME)
    parser.add_argument("--password", default=DEFAULT_PASSWORD)
    parser.add_argument("--agent-host", default=DEFAULT_AGENT_HOST)
    parser.add_argument("--agent-port", type=int, default=DEFAULT_AGENT_PORT)
    parser.add_argument(
        "--agent-token",
        default=_dev_env_value("JOLT_AGENT_TOKEN"),
        help="must equal the agent container's JOLT_AGENT_TOKEN (required)",
    )
    parser.add_argument("--boot-timeout", type=float, default=300.0)
    parser.add_argument("--entity-timeout", type=float, default=180.0)
    parser.add_argument(
        "--fresh",
        action="store_true",
        help="wipe config + auth state and seed for a cold boot (run with the stack DOWN)",
    )
    args = parser.parse_args(argv)
    if not args.fresh and not args.agent_token:
        parser.error(
            "--agent-token is required (set JOLT_AGENT_TOKEN or put it in dev/.env)"
        )
    return args


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    base = args.base_url.rstrip("/")
    parsed = urllib.parse.urlsplit(base)
    host = parsed.hostname or "localhost"
    port = parsed.port or 80

    if args.fresh:
        wipe(args.config_dir)
        wipe(args.auth_dir)
        seed_config(args.config_dir)
        print(f"[prepare] fresh: seeded {args.config_dir} (stack must be DOWN)")
        return 0

    seed_config(args.config_dir)

    print(f"[prepare] waiting for {base} (manifest.json) ...")
    wait_for(
        "GET /manifest.json == 200",
        lambda: get_json(f"{base}/manifest.json")[0] == 200 or None,
        timeout=args.boot_timeout,
        interval=3.0,
    )

    # Fresh config => at least one onboarding step pending. Warm config =>
    # all steps done (2025.1.x still answers 200; newer cores unregister the
    # views entirely => 404). Both mean "don't run the user-creation chain".
    def onboarding_probe() -> tuple[int, Any] | None:
        answer = get_json(f"{base}/api/onboarding")
        return None if answer[0] == 0 else answer

    status, steps = wait_for(
        "an HTTP answer from /api/onboarding",
        onboarding_probe,
        timeout=120.0,
        interval=2.0,
    )
    if status != 200 or not isinstance(steps, list):
        fresh = False  # views unregistered => fully onboarded
    else:
        fresh = any(not step.get("done") for step in steps)
    if fresh:
        print("[prepare] onboarding pending — running the API chain")
        auth_code = create_owner(
            base, args.username.lower(), args.password, args.boot_timeout
        )
        tokens = exchange_auth_code(base, auth_code)
        access_token = str(tokens["access_token"])
        finish_onboarding(base, access_token)
        session_token = access_token
    else:
        print("[prepare] onboarding already done — reusing stored token")
        stack_path = args.auth_dir / "stack.json"
        if not stack_path.is_file():
            raise PrepareError(
                "warm stack but no stored auth state — re-run with --fresh "
                "(stack DOWN) or wipe dev/ha-config"
            )
        stack = json.loads(stack_path.read_text(encoding="utf-8"))
        status_check, _ = get_json(f"{base}/api/", bearer=str(stack.get("llat", "")))
        if status_check == 200:
            session_token = str(stack["llat"])
        else:
            # transparent re-auth — the credentials in stack.json are canon
            print("[prepare] stored token stale — re-login with stored credentials")
            session_token = login_password(
                base, str(stack["username"]), str(stack["password"])
            )
            write_auth_state(args.auth_dir, base, session_token)

    print("[prepare] websocket: waiting for RUNNING state ...")
    ws = HassWebSocket(host, port, session_token)
    try:
        wait_for(
            "config/get_config state == RUNNING",
            lambda: (
                "RUNNING"
                if str((ws.call("config/get_config") or {}).get("state", ""))
                == "RUNNING"
                else None
            ),
            timeout=args.boot_timeout,
            interval=3.0,
        )
        # HA refuses duplicate refresh-token client_names ("already
        # exists") — a unique suffix keeps every mint safe, including
        # warm re-runs against a stored token.
        llat = str(
            ws.call(
                "auth/long_lived_access_token",
                client_name=f"{LLAT_CLIENT_NAME}-{uuid.uuid4().hex[:8]}",
                lifespan=LLAT_LIFESPAN_DAYS,
            )
        )
    finally:
        ws.close()
    print("[prepare] long-lived token minted")

    create_entry_full(base, llat, args.agent_host, args.agent_port, args.agent_token)
    wait_for_entities(base, llat, args.entity_timeout)
    print("[prepare] integration entities present")

    ws = HassWebSocket(host, port, llat)
    try:
        _device_id, _registry_id, entity_map = registry_ids(ws)
        dashboard_path = ensure_lovelace(ws, resolve_card_url(base, llat))
        # DEV-ONLY: the virtual house meter must exist as a state first
        # (packages load on HA start — after seeding, restart HA once and
        # re-run prepare; this no-ops with a hint until then).
        meter_states = ws.call("get_states") or []
        meter_live = any(
            str(s.get("entity_id")) == DEV_METER_ENTITY
            and s.get("state") not in (None, "unavailable", "unknown")
            for s in meter_states
        )
        if meter_live:
            if ensure_dev_energy_source(ws):
                print(f"[prepare] dev energy: grid source wired to {DEV_METER_ENTITY}")
            else:
                print("[prepare] dev energy: grid source already wired")
        else:
            print(
                f"[prepare] dev energy: {DEV_METER_ENTITY} not live yet — "
                "restart HA once (packages seed) and re-run prepare to wire it"
            )
    finally:
        ws.close()

    write_auth_state(args.auth_dir, base, llat)
    stack = {
        "hassUrl": base,
        "username": args.username,
        "password": args.password,
        "llat": llat,
        "entityIds": entity_map,
        "dashboardUrl": f"{base}/{dashboard_path}",
        # The RESOLVED url (transition-aware prefix) — the e2e mounts
        # through it verbatim; a stale/unreachable URL 404s every mount
        "cardResourceUrl": resolve_card_url(base, llat),
    }
    args.auth_dir.mkdir(parents=True, exist_ok=True)
    (args.auth_dir / "stack.json").write_text(
        json.dumps(stack, indent=2), encoding="utf-8"
    )
    print(f"[prepare] done — auth state in {args.auth_dir} (hass.json + stack.json)")
    print(f"[prepare] dashboard: {stack['dashboardUrl']}")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except PrepareError as exc:
        print(f"[prepare] FATAL: {exc}", file=sys.stderr)
        sys.exit(2)
