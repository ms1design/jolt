# SPDX-FileCopyrightText: 2026 Mieszko Syty
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# This file is part of jolt-agent, free software: you can redistribute
# it and/or modify it under the terms of the GNU Affero General Public
# License as published by the Free Software Foundation, either version 3
# of the License, or (at your option) any later version.

"""mDNS advertisement with a single stack per host (RFC 6762 §15).

``avahi-daemon`` binary present ⇒ write the static avahi service file
(``/etc/avahi/services/jolt.service`` — same path *and* content as the
installer's, so the agent write is an idempotent overwrite) + best-effort
SIGHUP reload. Absent ⇒ in-process python-zeroconf (optional extra; a
missing package disables advertisement with a warning — never a crash).
The two stacks never run side by side.

Health is exposed via :func:`mdns_health` (a module-level getter); wiring it
into the status payload is the status-section's concern.
"""

from __future__ import annotations

import asyncio
import contextlib
import fcntl
import logging
import shutil
import socket
import struct
from importlib import import_module
from pathlib import Path
from types import ModuleType
from typing import Any

from jolt_agent import __version__
from jolt_agent.binaries import SUDO_BIN, SYSTEMCTL_BIN

MDNS_SERVICE_TYPE = "_jolt._tcp"
MDNS_SERVICE_TYPE_FQDN = "_jolt._tcp.local."
DEFAULT_PORT = 8720
TXT_VERSION = "1"
TXT_MAX_BYTES = 200
TXT_MAX_RECORD_BYTES = 255  # RFC 6763 TXT string payload limit

# Same destination as install.sh ``AVAHI_DST`` — idempotent same-content overwrite.
AVAHI_SERVICE_DIR = Path("/etc/avahi/services")
AVAHI_SERVICE_FILE = AVAHI_SERVICE_DIR / "jolt.service"

BOARD_PATHS: tuple[str, ...] = (
    "/proc/device-tree/model",
    "/sys/devices/virtual/dmi/id/product_name",
)

WATCHDOG_INTERVAL_S = 60.0
AVAHI_TIMEOUT = 5.0

LOGGER = logging.getLogger("jolt_agent.mdns")

_health: dict[str, Any] = {"backend": None, "enabled": False, "detail": ""}


def mdns_health() -> dict[str, Any]:
    """Snapshot of the advertisement backend state (diagnostics)."""
    return dict(_health)


def _set_health(**fields: object) -> None:
    _health.update(fields)


# ---------------------------------------------------------------- TXT schema


def sanitize_txt_value(raw: str) -> str:
    """Make a value TXT-safe: no control characters, no ``=`` (parser splits on it)."""
    cleaned = raw.replace("=", " ")
    cleaned = "".join(char for char in cleaned if char.isprintable())
    return " ".join(cleaned.split())


def sanitize_txt_token(raw: str) -> str:
    """Token variant: urlsafe-b64/url-token chars only, spacing collapsed.

    The generated tokens are ``secrets.token_urlsafe`` (``[A-Za-z0-9_-]``),
    which is already TXT-clean; this guards BYO tokens with ``=`` padding
    or whitespace without silently truncating them.
    """
    return sanitize_txt_value(raw).replace(" ", "")


def _wire_len(record: str) -> int:
    """Wire size of one TXT record: 1-byte length prefix + UTF-8 payload."""
    return 1 + len(record.encode("utf-8"))


def build_txt_records(
    *, device_id: str, api_port: int, board: str, fw: str, token: str = ""
) -> list[str]:
    """TXT records: ``id= v=1 api= board= fw= auth=token [tk=]``.

    Total wire length (1-byte length prefix per record) never exceeds
    ``TXT_MAX_BYTES`` and no record exceeds ``TXT_MAX_RECORD_BYTES``; an
    oversized ``board`` is truncated to fit. ``tk`` (discovery confirmation)
    carries the bearer token when provided — the announcement is LAN-local
    by nature, and the token gates a monitoring API on the same segment. A
    token too long to fit beside the pairing-critical records even with
    ``board``/``fw`` emptied is dropped with a warning rather than emitting
    an oversized or truncated credential; ``auth=token`` stays as the method
    flag (ESPHome pattern) for consumers that must not rely on ``tk``.
    """
    board = sanitize_txt_value(board)
    records = [
        f"id={sanitize_txt_value(device_id)}",
        f"v={TXT_VERSION}",
        f"api={api_port}",
        f"board={board}",
        f"fw={sanitize_txt_value(fw)}",
        "auth=token",
    ]
    if token:
        token_record = f"tk={sanitize_txt_token(token)}"
        minimal_wire = (
            sum(_wire_len(record) for record in records if not record.startswith(("board=", "fw=")))
            + _wire_len("board=")
            + _wire_len("fw=")
        )
        candidate_wire = minimal_wire + _wire_len(token_record)
        if (
            len(token_record.encode("utf-8")) > TXT_MAX_RECORD_BYTES
            or candidate_wire > TXT_MAX_BYTES
        ):
            LOGGER.warning(
                "mDNS TXT token record over budget (%d > %d bytes) — dropping tk",
                candidate_wire,
                TXT_MAX_BYTES,
            )
        else:
            records.append(token_record)
    # Budget the board record so the total always fits: fixed records + the
    # per-record length byte.
    fixed_wire = sum(_wire_len(record) for record in records if not record.startswith("board="))
    budget = TXT_MAX_BYTES - fixed_wire - 1 - len("board=")
    if budget < 0:
        budget = 0
    # UTF-8-safe byte truncation — never cuts a multibyte character
    # mid-sequence. Textually parallel to the installer's ``txt_fit_board``
    # (client/install.sh): a CHAR slice here would encode to more bytes
    # than ``budget`` (bytes), breaking the same-content-implies-identical-
    # file invariant AND tripping the assert below on a legitimate
    # non-ASCII board model — which ``MdnsAdvertiser.start``'s blanket
    # guard would turn into mDNS entirely disabled.
    encoded = board.encode("utf-8")
    if len(encoded) > budget:
        board = encoded[:budget].decode("utf-8", errors="ignore")
    records[3] = f"board={board}"
    total = sum(_wire_len(record) for record in records)
    if total > TXT_MAX_BYTES:
        # Degradation, not an assert (asserts vanish under -O and an
        # oversized record would silently ship): shed the least-important
        # records — board first, then fw — and say so. id/v/api/auth(/tk)
        # are the pairing-critical minimum and always stay.
        for index in (3, 4):
            if total <= TXT_MAX_BYTES:
                break
            dropped = records[index].partition("=")[0]
            LOGGER.warning(
                "mDNS TXT record over budget (%d > %d) — dropping %s",
                total,
                TXT_MAX_BYTES,
                dropped,
            )
            records[index] = f"{dropped}="
            total = sum(_wire_len(r) for r in records)
    return records


def txt_properties(records: list[str]) -> dict[str, str]:
    """Split TXT records into the ``key=value`` dict python-zeroconf expects."""
    properties: dict[str, str] = {}
    for record in records:
        key, _, value = record.partition("=")
        properties[key] = value
    return properties


def short_id(device_id: str) -> str:
    """The first 8 characters — the instance-name suffix (id8)."""
    return device_id[:8]


def instance_name(device_id: str, hostname: str | None = None) -> str:
    """``<hostname>-<id8>`` — cosmetic rename (-2) on conflict is avahi/zeroconf's job."""
    return f"{hostname or socket.gethostname()}-{short_id(device_id)}"


def read_board_name() -> str:
    """Board/model string for the TXT ``board=`` field (installer parity)."""
    for path in BOARD_PATHS:
        try:
            text = Path(path).read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        cleaned = text.replace("\x00", "").strip()
        if cleaned:
            return cleaned.splitlines()[0].strip()
    return "unknown"


# ---------------------------------------------------------------- avahi stack


def _xml_escape(raw: str) -> str:
    for char, entity in (
        ("&", "&amp;"),
        ("<", "&lt;"),
        (">", "&gt;"),
        ('"', "&quot;"),
        ("'", "&apos;"),
    ):
        raw = raw.replace(char, entity)
    return raw


def render_avahi_service(
    *, device_id: str, api_port: int, board: str, fw: str, token: str = ""
) -> str:
    """The avahi static service file content (mirrors install.sh ``render_avahi``).

    Same path and same content ⇒ the agent write is an idempotent overwrite of
    what the installer placed.

    Security note: the ``tk=`` record carries the bearer token and the file
    is mode 0644 because ``avahi-daemon`` (which may drop to an unprivileged
    user) must read it; local unprivileged users can therefore read the
    advertised token too. The canonical token file stays 0600; rotate with
    ``jolt-agent token --rotate`` (and restart the agent to refresh the mDNS
    announcement) if local readability is unacceptable. The LAN mDNS
    announcement itself is inherently visible on the same segment by design.
    """
    records = build_txt_records(
        device_id=device_id, api_port=api_port, board=board, fw=fw, token=token
    )
    lines = [
        "<?xml version=\"1.0\" standalone='no'?>",
        '<!DOCTYPE service-group SYSTEM "avahi-service.dtd">',
        "<service-group>",
        f'  <name replace-wildcards="yes">{_xml_escape(f"%h-{short_id(device_id)}")}</name>',
        "  <service>",
        f"    <type>{MDNS_SERVICE_TYPE}</type>",
        f"    <port>{api_port}</port>",
    ]
    for record in records:
        lines.append(f"    <txt-record>{_xml_escape(record)}</txt-record>")
    lines += ["  </service>", "</service-group>", ""]
    return "\n".join(lines)


def write_avahi_service_file(path: Path, content: str) -> bool:
    """Write the avahi service file (0644). True on write, or when an existing
    file already holds identical content; False when unwritable and different
    (e.g. root-owned ``/etc`` without elevation) — the caller degrades.

    0644 is required for ``avahi-daemon`` readability on platforms where it
    drops privileges to the unprivileged ``avahi`` user; consequently any
    ``tk=`` bearer token in the file is readable by local users as well (see
    :func:`render_avahi_service`).
    """
    try:
        existing = path.read_text(encoding="utf-8") if path.is_file() else None
    except OSError:
        existing = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        if existing == content:
            if path.stat().st_mode & 0o777 != 0o644:
                path.chmod(0o644)
            return True
        path.write_text(content, encoding="utf-8")
        path.chmod(0o644)
    except OSError as exc:
        try:
            if path.read_text(encoding="utf-8") == content:
                return True
        except OSError:
            pass
        LOGGER.warning(
            "avahi service file not writable",
            extra={"path": str(path), "error": str(exc)},
        )
        return False
    return True


def avahi_binary_present() -> bool:
    """True when the ``avahi-daemon`` binary exists (stack choice).

    PATH lookup is intentional: distro install locations differ
    (``/usr/sbin`` vs ``/usr/local/sbin``).
    """
    return shutil.which("avahi-daemon") is not None


async def _wait_for_process(proc: asyncio.subprocess.Process, timeout: float) -> bool:
    """Wait for *proc* within *timeout*; kill it on expiry.

    Returns True when the process exited within the budget, False on timeout.
    """
    try:
        await asyncio.wait_for(proc.wait(), timeout=timeout)
        return True
    except (TimeoutError, asyncio.TimeoutError):  # distinct classes on py3.10
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
        with contextlib.suppress(TimeoutError, asyncio.TimeoutError, ProcessLookupError):
            await asyncio.wait_for(proc.wait(), timeout=timeout)
        LOGGER.warning("avahi subprocess timed out after %gs", timeout)
        return False


async def avahi_active() -> bool:
    """True when avahi-daemon is running (systemd check; False elsewhere)."""
    if not avahi_binary_present():
        return False
    try:
        proc = await asyncio.create_subprocess_exec(
            SYSTEMCTL_BIN,
            "is-active",
            "--quiet",
            "avahi-daemon",
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
    except OSError:
        return False
    if not await _wait_for_process(proc, AVAHI_TIMEOUT):
        return False
    return proc.returncode == 0


async def reload_avahi() -> bool:
    """Best-effort reload via the privileged sudoers rule, then SIGHUP.

    The agent runs as the unprivileged ``jolt-agent`` user, so a bare
    ``systemctl reload avahi-daemon`` can require interactive polkit auth and
    fail in a systemd unit. The installer's sudoers allowlist grants the
    argument-exact reload; the direct systemctl and ``killall`` attempts stay
    as non-systemd/root fallbacks. Returns True on a successful reload.
    """
    # `killall` stays PATH-resolved (psmisc install location varies) as the
    # non-systemd SIGHUP fallback.
    for command in (
        [SUDO_BIN, "-n", SYSTEMCTL_BIN, "reload", "avahi-daemon"],
        [SYSTEMCTL_BIN, "reload", "avahi-daemon"],
        ["killall", "-HUP", "avahi-daemon"],
    ):
        try:
            proc = await asyncio.create_subprocess_exec(
                *command,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
        except OSError:
            continue
        if not await _wait_for_process(proc, AVAHI_TIMEOUT):
            continue
        if proc.returncode == 0:
            return True
    LOGGER.warning("avahi-daemon reload failed — service file takes effect on next restart")
    return False


# ---------------------------------------------------------------- LAN networking


_SIOCGIFFLAGS = 0x8913
_SIOCGIFADDR = 0x8915
_IFF_UP = 0x1
_IFF_LOOPBACK = 0x8
# struct ifreq is 40 bytes on 64-bit Linux (16-byte name + 24-byte union);
# 256 bytes leaves headroom across Linux ABIs so the kernel never writes past
# the Python buffer. Empty bytes are zero-initialized by bytearray.
_IFREQ_SIZE = 256


def lan_interfaces() -> list[str]:
    """Names of all UP, non-loopback interfaces holding an IPv4 address.

    Empty list when enumeration is unavailable — the caller then lets
    zeroconf pick its default interface set.
    """
    names: list[str] = []
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    except OSError:
        return names
    try:
        for _index, name in socket.if_nameindex():  # (index, name) pairs
            if name == "lo":
                continue
            ifreq = bytearray(_IFREQ_SIZE)
            encoded_name = name.encode("ascii", "ignore")[:15]
            ifreq[: len(encoded_name)] = encoded_name
            try:
                fcntl.ioctl(sock.fileno(), _SIOCGIFFLAGS, ifreq)
                flags = struct.unpack_from("H", ifreq, 16)[0]
            except OSError:
                continue
            if not flags & _IFF_UP or flags & _IFF_LOOPBACK:
                continue
            try:
                fcntl.ioctl(sock.fileno(), _SIOCGIFADDR, ifreq)
            except OSError:
                continue  # no IPv4 address on this interface
            names.append(name)
    finally:
        sock.close()
    return names


def default_route_ip() -> str | None:
    """The local IPv4 the kernel picks for the default route (None when offline)."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        # A UDP connect only selects the route — no packet is sent.
        sock.connect(("203.0.113.1", 9))
        return str(sock.getsockname()[0])
    except OSError:
        return None
    finally:
        sock.close()


# ---------------------------------------------------------------- zeroconf stack


def _import_zeroconf() -> ModuleType | None:
    """Guarded import of the optional zeroconf extra (None ⇒ mDNS disabled)."""
    try:
        return import_module("zeroconf")
    except ImportError:
        return None


# ---------------------------------------------------------------- advertiser


class MdnsAdvertiser:
    """Owns one mDNS backend for the process lifetime (never both stacks).

    ``start``/``stop`` are best-effort: they never raise, and every failure
    mode is reflected in :func:`mdns_health`. The avahi watchdog re-checks
    daemon activity every ``watchdog_interval`` seconds and flips the health
    flag.
    """

    def __init__(
        self,
        *,
        device_id: str,
        api_port: int = DEFAULT_PORT,
        board: str = "unknown",
        fw: str = __version__,
        hostname: str | None = None,
        token: str = "",
        avahi_file: Path = AVAHI_SERVICE_FILE,
        watchdog_interval: float = WATCHDOG_INTERVAL_S,
    ) -> None:
        self._device_id = device_id
        self._api_port = api_port
        self._board = board
        self._fw = fw
        self._hostname = hostname
        self._token = token
        self._avahi_file = avahi_file
        self._watchdog_interval = watchdog_interval
        self._backend = ""
        self._zeroconf: Any = None
        self._info: Any = None
        self._stop = asyncio.Event()
        self._watchdog_task: asyncio.Task[None] | None = None

    async def start(self) -> None:
        """Pick and bring up the backend; never raises."""
        try:
            if avahi_binary_present():
                await self._start_avahi()
            else:
                await self._start_zeroconf()
        except Exception:
            LOGGER.exception("mDNS advertisement failed to start")
            _set_health(backend=self._backend or None, enabled=False, detail="startup failed")

    async def stop(self) -> None:
        """Unregister cleanly and stop the watchdog; never raises."""
        self._stop.set()
        if self._watchdog_task is not None:
            self._watchdog_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._watchdog_task
            self._watchdog_task = None
        if self._backend == "zeroconf":
            await self._stop_zeroconf()
        self._backend = ""
        _set_health(enabled=False, detail="stopped")

    def _render(self) -> str:
        return render_avahi_service(
            device_id=self._device_id,
            api_port=self._api_port,
            board=self._board,
            fw=self._fw,
            token=self._token,
        )

    async def _start_avahi(self) -> None:
        self._backend = "avahi"
        content = self._render()
        written = await asyncio.to_thread(write_avahi_service_file, self._avahi_file, content)
        active = await avahi_active()
        reloaded = await reload_avahi()
        if not active:
            _set_health(backend="avahi", enabled=False, detail="avahi-daemon not active")
            LOGGER.warning(
                "avahi-daemon inactive — service file written; publishes on next avahi start"
            )
        elif not written:
            _set_health(backend="avahi", enabled=False, detail="service file not writable")
        elif not reloaded:
            _set_health(backend="avahi", enabled=False, detail="avahi-daemon reload failed")
        else:
            _set_health(backend="avahi", enabled=True, detail="")
        # The watchdog starts UNCONDITIONALLY on
        # the avahi path — inactive-at-start must not leave the health flag
        # stuck negative after avahi recovers, until an agent restart.
        self._watchdog_task = asyncio.create_task(self._avahi_watchdog(start_active=active))

    async def _avahi_watchdog(self, *, start_active: bool = True) -> None:
        """: avahi going inactive flips the health flag and logs.

        ``start_active`` seeds the edge detector with the state observed at
        startup, so a daemon that was down all along recovers the flag (and
        logs) the moment it comes up — no restart needed.
        """
        last_active = start_active
        while True:
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=self._watchdog_interval)
                return  # stop requested
            except (TimeoutError, asyncio.TimeoutError):
                pass
            active = await avahi_active()
            if active == last_active:
                continue
            last_active = active
            if active:
                _set_health(enabled=True, detail="")
                LOGGER.info("avahi-daemon active — static service file in effect")
            else:
                _set_health(enabled=False, detail="avahi-daemon inactive")
                LOGGER.warning("avahi-daemon inactive — mDNS not advertised")

    async def _start_zeroconf(self) -> None:
        self._backend = "zeroconf"
        zc_module = _import_zeroconf()
        if zc_module is None:
            _set_health(backend=None, enabled=False, detail="zeroconf extra not installed")
            LOGGER.warning("avahi absent; zeroconf extra missing — mDNS disabled")
            return
        ip = await asyncio.to_thread(default_route_ip)
        if ip is None:
            _set_health(enabled=False, detail="no default-route IPv4")
            LOGGER.warning("no default-route IPv4 — mDNS disabled")
            return
        interfaces = await asyncio.to_thread(lan_interfaces)
        self._zeroconf = await asyncio.to_thread(self._new_zeroconf, zc_module, interfaces)
        properties = txt_properties(
            build_txt_records(
                device_id=self._device_id,
                api_port=self._api_port,
                board=self._board,
                fw=self._fw,
                token=self._token,
            )
        )
        name = f"{instance_name(self._device_id, self._hostname)}.{MDNS_SERVICE_TYPE_FQDN}"
        self._info = zc_module.ServiceInfo(
            MDNS_SERVICE_TYPE_FQDN,
            name,
            addresses=[socket.inet_aton(ip)],
            port=self._api_port,
            properties=properties,
            server=f"{self._hostname or socket.gethostname()}.local.",
        )
        # allow_name_change: a forced conflict renames the instance (-2), which
        # is cosmetic — identity is the ``id`` TXT record.
        await asyncio.to_thread(self._zeroconf.register_service, self._info, allow_name_change=True)
        _set_health(backend="zeroconf", enabled=True, detail="")

    @staticmethod
    def _new_zeroconf(zc_module: ModuleType, interfaces: list[str]) -> object:
        kwargs: dict[str, object] = {"interfaces": interfaces} if interfaces else {}
        instance: object = zc_module.Zeroconf(**kwargs)
        return instance

    async def _stop_zeroconf(self) -> None:
        zc = self._zeroconf
        info = self._info
        if zc is None or info is None:
            return
        try:
            await asyncio.to_thread(zc.unregister_service, info)
        except Exception:
            LOGGER.warning("zeroconf unregister failed", exc_info=True)
        finally:
            with contextlib.suppress(Exception):
                await asyncio.to_thread(zc.close)
            self._zeroconf = None
            self._info = None
