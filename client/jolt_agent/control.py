# SPDX-FileCopyrightText: 2026 Mieszko Syty
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# This file is part of jolt-agent, free software: you can redistribute
# it and/or modify it under the terms of the GNU Affero General Public
# License as published by the Free Software Foundation, either version 3
# of the License, or (at your option) any later version.

"""Control plane: ``POST /api/v1/control/{name}``.

Six families — ``nvpmodel``, ``jetson_clocks``, ``fan``, ``power``,
``drop_caches``, ``gpu_clock`` — with the semantics as normative:

- **nvpmodel**: jtop-service-equivalent bounce (jc restore -> mode -> jc
  start, only while jetson_clocks is active and a baseline is stored),
  ``nvpmodel -m <id>`` with the ``YES`` reboot-prompt pipe, amber
  ``requires_reboot`` flag returned (the integration surfaces it; the agent
  never reboots on its own initiative).
- **jetson_clocks**: enable = store baseline (once) + max clocks; disable =
  ``--restore``; boot persistence via an agent state file carrying
  ``applies_after_s=60`` (jtop ``CONFIG_DEFAULT_DELAY``) — the agent
  re-applies the stored state once per boot from its startup hook, stamped
  so restarts within one boot do not loop.
- **fan**: a two-rung ladder. Rung (a) — the connected jtop
  service: the client ``Fan`` API only queues the command; the host-side root
  ``JtopServer`` runs the real ``FanService`` mechanism, so profile/speed
  apply without systemctl/sudo in the agent's own environment. Rung (b) —
  the local systemd path (production): stop ``nvfancontrol`` -> thermal
  ``policy`` -> ``user_space`` (zones whose cooling devices are exclusively
  ``pwm-fan``, jtop fan.py matching) -> PWM duty; profile changes reverse
  that (governor restored, config default rewritten, service started). Every
  privileged write climbs root-direct -> ``sudo -n tee``; ``systemctl``
  absent means the service rungs are skipped honestly. With no rung
  available the control answers a typed 503 ``fan_unavailable`` listing every
  rung's reason — never the generic ``exec_unavailable``.
- **power**: polkit-protected ``systemctl`` commands (never a logind D-Bus
  client): ``pkcheck`` precheck of the ``org.freedesktop.login1`` actions
  (``-multiple-sessions`` variants mandatory), suspend gated on the
  ``/sys/power/mem_sleep`` probe. Missing ``pkcheck`` degrades to a clean
  503, never a crash.
- **drop_caches**: execution ladder — root-direct (``sync`` +
  ``3`` to ``/proc/sys/vm/drop_caches`` while euid is 0), then the root-owned
  argument-free helper ``/usr/local/sbin/jolt-drop-caches`` via the sudoers
  NOPASSWD rule, then a typed 503 ``drop_caches_unavailable`` carrying every
  rung's reason; reclaimed KiB best-effort plus the page-cache-only honesty
  note. The ack names the mechanism used (``helper``).
- **gpu_clock**: the GPU max-clock ceiling (the heat-governor adoption).
  The UI offers curated presets per device family — never the raw devfreq
  ladder — with the power mode's own GPU *default* on top: restoring it
  rewrites the learned mode max, NOT unlimited. Jetson families clamp a
  request to the current mode default (a lower nvpmodel mode caps the GPU
  max), snap it down to the GPU devfreq ladder (``available_frequencies``)
  and write the realized frequency to every ``*gpu*`` node's ``max_freq``
  via ``sudo -n tee``; ``{"mhz": null}`` restores the mode default; an ack
  carries ``mode_limited: true`` when the mode cap forced the realized
  value below the request. DGX Spark locks via ``nvidia-smi -lgc
  0,<mhz>`` / restores via ``-rgc`` (the driver default). The applied
  ceiling and the learned mode default persist in ``gpu_clock.json`` (boot
  re-apply, uptime-guarded like the jc flag) and ride the status ``stats``
  section as ``gpu_clock_mhz`` (int ceiling, null = at default) — the
  integration's pending-confirm reads it back. Every jetson_clocks/nvpmodel
  exec that rewrites the devfreq re-learns the mode default first and
  re-asserts the ceiling after (capture-then-cap).

Cross-cutting contract: every success is a 202 ack envelope
``{accepted, control, request_id, journal_id, ...}``; a client-supplied
``X-Request-Id`` is deduped for 10 s (replay returns the original result;
only successful completions are stored); a transition in progress answers
409 ``state_conflict``; every failure is problem+json
``{code, message, retryable}``. Capability gating reads the registry
capabilities live: unknown board => power + drop_caches only.

All execution goes through the :class:`Executor` seam — argument lists via
``asyncio.create_subprocess_exec``, timeouts, stdin pipes; never a shell
string (hardening: no shell interpretation anywhere).
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shutil
import time
import uuid
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from aiohttp import web

from jolt_agent.binaries import PKCHECK_BIN, SUDO_BIN, SYSTEMCTL_BIN
from jolt_agent.fsatomic import atomic_write_text
from jolt_agent.gpu_clock import (
    AVAILABLE_FREQUENCIES_FILE,
    DEVFREQ_DIR,
    MAX_FREQ_FILE,
    MECHANISM_DEVFREQ,
    MECHANISM_SMI,
    devfreq_gpu_nodes,
    hz_to_mhz,
    mhz_to_hz,
    parse_available_frequencies,
    resolve_mode_capped,
)
from jolt_agent.kernelfs import parse_mem_sleep_states, parse_meminfo
from jolt_agent.problem import problem_response
from jolt_agent.sysio import read_text_file_raw as read_text_file
from jolt_agent.timeutil import now_iso

# HTTP constants. Mirrored locally on purpose: ``app.py`` imports this
# module, so importing back would be a cycle. Values must stay in sync.
API_PREFIX = "/api/v1"
REQUEST_ID_HEADER = "X-Request-Id"

LOGGER = logging.getLogger("jolt_agent.control")

# --------------------------------------------------------------------------
# Constants
# --------------------------------------------------------------------------

CONTROL_NAMES: tuple[str, ...] = (
    "nvpmodel",
    "jetson_clocks",
    "fan",
    "power",
    "drop_caches",
    "gpu_clock",
)

# Dedupe window for client-supplied X-Request-Id.
DEDUPE_WINDOW_SECONDS = 10.0
# A "running" dedupe entry older than this is pruned (crashed-handler safety).
DEDUPE_RUNNING_GRACE_SECONDS = 120.0

EXEC_TIMEOUT = 10.0  # privileged control commands
COMMAND_TIMEOUT = 4.0  # cheap probes (pkcheck, systemctl is-active)
DROP_CACHES_TIMEOUT = 30.0  # sync + drop can take a while on loaded hosts

# Board families and the contract capability matrix.
JETSON_FAMILIES: frozenset[str] = frozenset({"p3767", "p3701", "p3834"})
FAMILY_DGX_SPARK = "dgx-spark"
BASELINE_CONTROLS: frozenset[str] = frozenset({"power", "drop_caches"})
JETSON_CONTROLS: frozenset[str] = frozenset({"nvpmodel", "jetson_clocks", "fan", "gpu_clock"})

# Power actions -> logind polkit action ids(the
# ``-multiple-sessions`` variants are mandatory, silent-fail otherwise).
LOGIN1_ACTIONS: dict[str, str] = {
    "poweroff": "org.freedesktop.login1.power-off",
    "reboot": "org.freedesktop.login1.reboot",
    "suspend": "org.freedesktop.login1.suspend",
}
POWER_ACTIONS: tuple[str, ...] = tuple(LOGIN1_ACTIONS)

# Privileged binaries/paths — installer-owned; the agent only invokes.
NVPMODEL_BIN = "/usr/sbin/nvpmodel"
JETSON_CLOCKS_BIN = "/usr/bin/jetson_clocks"
TEE_BIN = "/usr/bin/tee"
RM_BIN = "/usr/bin/rm"
# The sudoers asset is path-exact (sudoers(5) string matching): the smi
# control invokes the absolute path, which is the DGX OS standard location.
NVIDIA_SMI_BIN = "/usr/bin/nvidia-smi"
DROP_CACHES_HELPER = "/usr/local/sbin/jolt-drop-caches"
NVFANCONTROL_UNIT = "nvfancontrol"

# jtop ``Command.run_command(..., input='YES')`` answers the nvpmodel
# reboot-confirmation prompt ("NVPM WARN: Reboot required... DO YOU WANT TO
# REBOOT NOW?"); the newline keeps line-based prompt readers happy.
REBOOT_PROMPT_ANSWER = "YES\n"
NVPM_ERROR_MARK = "NVPM ERROR"

# Persistence (agent state dir). The boot flag is written by the jc control
# and consumed by :meth:`ControlService.apply_jetson_clocks_boot` at agent
# startup; jtop applies its own equivalent 60 s after boot
# (``CONFIG_DEFAULT_DELAY`` in jetson_clocks.py).
JC_BOOT_FILENAME = "jetson_clocks_boot.json"
JC_STORE_FILENAME = "l4t_dfs.conf"
FAN_STATE_FILENAME = "fan.json"
# The GPU ceiling law: {"mhz": requested|null, "applied_mhz": realized|null,
# "default_mhz": the learned mode default|null, "updated": iso} — written on
# every successful gpu_clock apply, re-applied at boot by
# :meth:`ControlService.apply_gpu_clock_boot` (uptime-guarded), and served as
# ``stats.gpu_clock_mhz`` (the applied ceiling; null = at default — the
# integration's default-confirm reads it back).
GPU_CLOCK_STATE_FILENAME = "gpu_clock.json"
JC_BOOT_APPLIES_AFTER_S = 60

# Fan sysfs constants (jtop fan.py semantics).
HWMON_DIR = "/sys/class/hwmon"
THERMAL_DIR = "/sys/class/thermal"
MEM_SLEEP_PATH = "/sys/power/mem_sleep"
NVFANCONTROL_CONF = "/etc/nvfancontrol.conf"
NVFANCONTROL_STATUS = "/var/lib/nvfancontrol/status"
BOOT_UPTIME_PATH = "/proc/uptime"
FAN_PWM_CAP = 255
FAN_MANUAL_PROFILE = "manual"
THERMAL_USER_SPACE = "user_space"
THERMAL_DEFAULT_POLICY = "step_wise"
FAN_CDEV_TYPES: frozenset[str] = frozenset({"pwm-fan"})

# Honesty note shipped with every drop_caches result.
DROP_CACHES_NOTE = (
    "Page cache (clean) and reclaimable slab only — GPU-locked/pinned memory "
    "and driver buffers are NOT freed by dropping caches; they end with the process."
)

# drop_caches ladder paths. The proc path is the kernel switch the
# shipped helper writes; meminfo feeds the reclaimed-KiB metric (Cached +
# SReclaimable — the helper's own arithmetic).
DROP_CACHES_PROC_PATH = "/proc/sys/vm/drop_caches"
MEMINFO_PATH = "/proc/meminfo"
# sudo's own rejection wording when ``-n`` meets a password prompt or a
# command outside the NOPASSWD allowlist — a missing mechanism, not an exec
# failure (sudo(1) phrasing; the sudoers asset allows only specific commands,
# so a generic probe like ``sudo -n true`` would false-negative).
SUDO_AUTH_MARKERS: tuple[str, ...] = (
    "password is required",
    "not allowed",
    "not in the sudoers",
    "may not run sudo",
)

_PWM_NAME_RE = re.compile(r"pwm\d+")
_THERMAL_ZONE_RE = re.compile(r"thermal_zone\d+")
_CDEV_RE = re.compile(r"cdev\d+")
_FAN_PROFILE_RE = re.compile(r"^\s*FAN_PROFILE\s+(?P<name>\w+)\s*\{")
_FAN_DEFAULT_PROFILE_RE = re.compile(r"^(\s*FAN_DEFAULT_PROFILE\s+)(?P<name>\w+)")
_FAN_PROFILE_NAME_RE = re.compile(r"^[A-Za-z0-9_]+$")

# --------------------------------------------------------------------------
# Seams (dependency inversion — defaults hit the real system, tests inject)
# --------------------------------------------------------------------------

FileReader = Callable[[str], Awaitable[str | None]]
Clock = Callable[[], float]
#: Seconds since boot (first field of ``/proc/uptime``); injectable for tests.
UptimeReader = Callable[[], float]
#: ``shutil.which``-shaped binary lookup; injectable for tests.
WhichChecker = Callable[[str], str | None]
#: ``/proc/meminfo`` text reader; injectable for tests.
MeminfoReader = Callable[[], str | None]


@dataclass(frozen=True)
class ExecResult:
    """Outcome of one executed command."""

    returncode: int
    stdout: str = ""
    stderr: str = ""


class Executor(Protocol):
    """The single execution seam: arg-lists, stdin pipe, timeout — never shell."""

    async def run(
        self, command: Sequence[str], *, stdin: str | None = None, timeout: float = EXEC_TIMEOUT
    ) -> ExecResult: ...


class CapabilitySource(Protocol):
    """Read surface of the provider registry that capability gating consumes."""

    @property
    def capabilities(self) -> dict[str, Any]: ...


class ControlError(Exception):
    """A control request failed; maps 1:1 to problem+json."""

    def __init__(self, status: int, code: str, message: str, *, retryable: bool = False) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.retryable = retryable


def read_boot_uptime() -> float:
    """Seconds since boot; 0.0 when ``/proc/uptime`` is unreadable."""
    try:
        return float(Path(BOOT_UPTIME_PATH).read_text(encoding="ascii").split()[0])
    except (OSError, ValueError, IndexError):
        return 0.0


class SubprocessExecutor:
    """Default :class:`Executor`: ``asyncio.create_subprocess_exec``.

    Argument lists only — no shell, ever. Timeouts
    kill the process; a missing binary degrades to a clean 503
    ``exec_unavailable`` instead of crashing the request.
    """

    async def run(
        self, command: Sequence[str], *, stdin: str | None = None, timeout: float = EXEC_TIMEOUT
    ) -> ExecResult:
        if not command:
            raise ControlError(400, "bad_request", "empty command")
        try:
            proc = await asyncio.create_subprocess_exec(
                *command,
                stdin=asyncio.subprocess.PIPE if stdin is not None else asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
        except OSError as exc:
            raise ControlError(
                503, "exec_unavailable", f"command unavailable: {command[0]}"
            ) from exc
        LOGGER.debug("exec", extra={"command": list(command), "timeout": timeout})
        encoded = stdin.encode("utf-8") if stdin is not None else None
        try:
            stdout_raw, stderr_raw = await asyncio.wait_for(
                proc.communicate(input=encoded), timeout=timeout
            )
        except (TimeoutError, asyncio.TimeoutError):  # distinct classes on py3.10
            proc.kill()
            await proc.wait()
            raise ControlError(
                504, "exec_timeout", f"{command[0]} timed out after {timeout:g}s", retryable=True
            ) from None
        stdout = stdout_raw.decode("utf-8", errors="replace") if stdout_raw else ""
        stderr = stderr_raw.decode("utf-8", errors="replace") if stderr_raw else ""
        returncode = proc.returncode if proc.returncode is not None else -1
        return ExecResult(returncode=returncode, stdout=stdout, stderr=stderr)


# --------------------------------------------------------------------------
# Idempotency (X-Request-Id)
# --------------------------------------------------------------------------


@dataclass
class DedupeEntry:
    """One idempotency record: ``running`` -> ``done`` (replayable)."""

    phase: str
    status: int = 202
    payload: dict[str, Any] = field(default_factory=dict)
    started_at: float = 0.0
    finished_at: float = 0.0


class IdempotencyCache:
    """10 s dedupe window keyed ``(control, client_request_id)``.

    Only successful completions are stored — a failed request is discarded
    so a retry can succeed. ``running`` entries older than the grace window
    are pruned (a crashed handler must not pin an id forever).
    """

    def __init__(
        self,
        window: float = DEDUPE_WINDOW_SECONDS,
        clock: Clock = time.monotonic,
        grace: float = DEDUPE_RUNNING_GRACE_SECONDS,
    ) -> None:
        self._window = window
        self._clock = clock
        self._grace = grace
        self._entries: dict[tuple[str, str], DedupeEntry] = {}

    def lookup(self, control: str, request_id: str) -> DedupeEntry | None:
        self._prune()
        return self._entries.get((control, request_id))

    def begin(self, control: str, request_id: str) -> None:
        self._entries[(control, request_id)] = DedupeEntry(
            phase="running", started_at=self._clock()
        )

    def complete(self, control: str, request_id: str, status: int, payload: dict[str, Any]) -> None:
        previous = self._entries.get((control, request_id))
        started_at = previous.started_at if previous is not None else self._clock()
        self._entries[(control, request_id)] = DedupeEntry(
            phase="done",
            status=status,
            payload=payload,
            started_at=started_at,
            finished_at=self._clock(),
        )

    def discard(self, control: str, request_id: str) -> None:
        self._entries.pop((control, request_id), None)

    def _prune(self) -> None:
        now = self._clock()
        expired = [
            key
            for key, entry in self._entries.items()
            if (entry.phase == "done" and now - entry.finished_at > self._window)
            or (entry.phase == "running" and now - entry.started_at > self._grace)
        ]
        for key in expired:
            del self._entries[key]


# --------------------------------------------------------------------------
# Pure helpers
# --------------------------------------------------------------------------


def allowed_controls(capabilities: Mapping[str, Any]) -> frozenset[str]:
    """Control surface offered for the resolved board family.

    - Jetson families (``p3767``/``p3701``/``p3834``): the probed L4T
      controls (incl. the probed ``gpu_clock`` devfreq ceiling) plus
      ``suspend`` (runtime-gated on the mem_sleep probe).
    - DGX Spark: ``power`` + ``drop_caches`` always; ``suspend`` and the
      ``gpu_clock`` smi ceiling only when the provider's probe claimed them.
      Fan stays EC-owned.
    - Unknown board: power + drop_caches only (unverified path).
    """
    probed = {c for c in capabilities.get("controls") or [] if isinstance(c, str)}
    family = capabilities.get("family")
    if family in JETSON_FAMILIES:
        return BASELINE_CONTROLS | (probed & JETSON_CONTROLS) | {"suspend"}
    if family == FAMILY_DGX_SPARK:
        suspended = {"suspend"} if "suspend" in probed else frozenset[str]()
        ceiling = {"gpu_clock"} if "gpu_clock" in probed else frozenset[str]()
        return BASELINE_CONTROLS | suspended | ceiling
    return frozenset(BASELINE_CONTROLS)


def decode_nvfan_profiles(text: str) -> list[str]:
    """Profile names declared in an ``/etc/nvfancontrol.conf`` (jtop fan.py)."""
    profiles: list[str] = []
    for line in text.splitlines():
        match = _FAN_PROFILE_RE.match(line)
        if match:
            profiles.append(match.group("name"))
    return profiles


def decode_nvfan_default_profile(text: str) -> str | None:
    """The ``FAN_DEFAULT_PROFILE`` name declared in an nvfancontrol conf."""
    for line in text.splitlines():
        match = _FAN_DEFAULT_PROFILE_RE.match(line)
        if match:
            return match.group("name")
    return None


def apply_nvfan_default_profile(text: str, profile: str) -> tuple[str, bool]:
    """Rewrite the ``FAN_DEFAULT_PROFILE`` value; returns ``(new_text, replaced)``."""
    lines: list[str] = []
    replaced = False
    for line in text.splitlines():
        match = _FAN_DEFAULT_PROFILE_RE.match(line)
        if match and not replaced:
            lines.append(f"{match.group(1)}{profile}")
            replaced = True
            continue
        lines.append(line)
    suffix = "\n" if text.endswith("\n") else ""
    return "\n".join(lines) + suffix, replaced


def parse_reclaimed_kib(stdout: str) -> int | None:
    """Best-effort parse of the drop-caches helper's reclaimed-KiB line."""
    for line in stdout.splitlines():
        token = line.strip()
        if token.isdigit():
            return int(token)
    return None


def _string_map(value: object) -> dict[str, str]:
    if not isinstance(value, dict):
        return {}
    return {str(key): str(item) for key, item in value.items()}


def _as_number(value: object) -> float | None:
    """Coerce a JSON scalar to ``float``; bools and junk become ``None``."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


# --------------------------------------------------------------------------
# drop_caches execution ladder
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class DropCachesOutcome:
    """One successful drop: the mechanism used + reclaimed KiB (best-effort)."""

    helper: str  # "direct" (root) or "sudo" (helper via the sudoers rule)
    reclaimed_kib: int | None


class DropCachesRunner:
    """The drop_caches ladder: root-direct → sudo helper → typed unavailable.

    1. **root-direct** — while the agent runs as root (hardened unit, dev
       container), ``sync`` + ``3`` into ``/proc/sys/vm/drop_caches``: the
       very operation the shipped helper performs, with the reclaimed KiB
       computed from the ``Cached``+``SReclaimable`` meminfo delta.
    2. **sudo helper** — the production install path: the root-owned
       argument-free ``jolt-drop-caches`` via the NOPASSWD sudoers rule.
       sudo's own auth rejection degrades to rung 3 — never the generic
       ``exec_unavailable`` of a missing probe binary.
    3. **typed unavailable** — 503 ``drop_caches_unavailable`` listing every
       rung's honest reason plus the install hint.

    All execution goes through the :class:`Executor` seam; the euid/which/
    meminfo seams keep every rung unit-testable off a real device.
    """

    def __init__(
        self,
        executor: Executor,
        *,
        euid: Callable[[], int] | None = None,
        which: WhichChecker | None = None,
        drop_path: str = DROP_CACHES_PROC_PATH,
        meminfo_path: str = MEMINFO_PATH,
        meminfo_reader: MeminfoReader | None = None,
        helper_path: str = DROP_CACHES_HELPER,
    ) -> None:
        self._executor = executor
        self._euid = euid if euid is not None else os.geteuid
        self._which = which if which is not None else shutil.which
        self._drop_path = drop_path
        self._meminfo_path = meminfo_path
        self._meminfo_reader = meminfo_reader
        self._helper_path = helper_path

    async def run(self) -> DropCachesOutcome:
        """Climb the ladder; raises :class:`ControlError` when no rung exists."""
        reasons: list[str] = []
        if self._euid() == 0:
            try:
                reclaimed = await asyncio.to_thread(self._drop_direct)
            except OSError as exc:
                reasons.append(
                    f"direct root write to {self._drop_path} failed ({exc.strerror or exc.errno})"
                )
            else:
                return DropCachesOutcome(helper="direct", reclaimed_kib=reclaimed)
        if self._which(SUDO_BIN) is None:
            reasons.append(f"{Path(SUDO_BIN).name} is not installed")
        else:
            result = await self._executor.run(
                [SUDO_BIN, "-n", self._helper_path], timeout=DROP_CACHES_TIMEOUT
            )
            if result.returncode == 0:
                return DropCachesOutcome(
                    helper="sudo", reclaimed_kib=parse_reclaimed_kib(result.stdout)
                )
            detail = (result.stderr or result.stdout).strip()
            if any(marker in detail.lower() for marker in SUDO_AUTH_MARKERS):
                excerpt = (detail.splitlines() or [f"exit {result.returncode}"])[0][:120]
                reasons.append(
                    f"sudo not authorized for {self._helper_path} ({excerpt}) — "
                    "the NOPASSWD sudoers rule is required"
                )
            else:
                excerpt = detail[:200] if detail else f"exit {result.returncode}"
                raise ControlError(502, "exec_failed", f"jolt-drop-caches failed: {excerpt}")
        raise ControlError(
            503,
            "drop_caches_unavailable",
            "drop_caches unavailable: "
            + "; ".join(reasons)
            + " — run the agent as root, or install via client/install.sh "
            "(NOPASSWD sudoers rule + /usr/local/sbin/jolt-drop-caches)",
        )

    def _drop_direct(self) -> int | None:
        """``sync`` + ``3`` to the proc switch; reclaimed KiB best-effort.

        Blocking syscalls — runs in a worker thread. ``OSError`` (read-only
        mount, absent file) propagates: the ladder then falls to the sudo rung.
        """
        before = self._reclaimable_kib()
        os.sync()
        Path(self._drop_path).write_text("3\n", encoding="ascii")
        after = self._reclaimable_kib()
        if before is None or after is None:
            return None
        return max(before - after, 0)

    def _reclaimable_kib(self) -> int | None:
        """``Cached`` + ``SReclaimable`` KiB — the shipped helper's metric."""
        if self._meminfo_reader is not None:
            text = self._meminfo_reader()
        else:
            try:
                text = Path(self._meminfo_path).read_text(encoding="utf-8", errors="replace")
            except OSError:
                return None
        if text is None:
            return None
        info = parse_meminfo(text)
        return (info.get("Cached") or 0) + (info.get("SReclaimable") or 0)


# --------------------------------------------------------------------------
# Fan control ladder (QA follow-up): the jtop-service rung protocol
# --------------------------------------------------------------------------


@runtime_checkable
class FanRungProvider(Protocol):
    """The jtop-service rung: a connected provider commands the host service.

    jetson-stats' client ``Fan`` API only *queues* commands — the host-side
    root ``JtopServer`` consumes them and runs the real ``FanService``
    mechanism (conf write, ``nvfancontrol`` restart, hwmon PWM). An agent
    whose provider implements this protocol therefore applies fan profiles
    and speeds **without** systemctl/sudo in its own environment (dev
    containers, hardened units) — the very mechanism the device ships.

    Implementations raise on an unavailable/dead service or a rejected
    command; the control service then falls through to the local rung.
    """

    async def set_fan_profile(self, profile: str) -> None:
        """Queue a named-profile switch for the board's fan controller."""

    async def set_fan_speed(self, speed_percent: float) -> None:
        """Queue a manual speed (0-100) for the board's fan controller."""


# --------------------------------------------------------------------------
# Control service
# --------------------------------------------------------------------------

_SUDOERS_DEFAULT_STATE_DIR = Path("/var/lib/jolt-agent")
_warned_state_dirs: set[str] = set()  # once-per-path sudoers mismatch notes


class ControlService:
    """Applies control requests for the six families.

    One responsibility: turn a validated request into privileged device
    actions through the :class:`Executor` seam, with capability gating,
    per-family transition locks (409), the nvpmodel/jetson_clocks bounce,
    and persistence of the jc boot flag + fan state + GPU ceiling. HTTP
    concerns (idempotency replay, problem+json envelope) live in the
    handlers at the bottom of this module.
    """

    def __init__(
        self,
        registry: CapabilitySource,
        state_dir: Path,
        *,
        executor: Executor | None = None,
        clock: Clock = time.monotonic,
        dedupe_window: float = DEDUPE_WINDOW_SECONDS,
        hwmon_dir: str = HWMON_DIR,
        thermal_dir: str = THERMAL_DIR,
        mem_sleep_path: str = MEM_SLEEP_PATH,
        nvfancontrol_conf: str = NVFANCONTROL_CONF,
        nvfancontrol_status: str | None = None,
        devfreq_dir: str = DEVFREQ_DIR,
        uptime_reader: UptimeReader | None = None,
        pid: int | None = None,
        drop_runner: DropCachesRunner | None = None,
        fan_rung: FanRungProvider | None = None,
        euid: Callable[[], int] | None = None,
        which: WhichChecker | None = None,
    ) -> None:
        self._registry = registry
        self._state_dir = Path(state_dir)
        self._executor: Executor = executor if executor is not None else SubprocessExecutor()
        self._read_file: FileReader = read_text_file
        self._hwmon_dir = hwmon_dir
        self._thermal_dir = thermal_dir
        self._mem_sleep_path = mem_sleep_path
        self._nvfancontrol_conf = nvfancontrol_conf
        self._nvfancontrol_status = (
            nvfancontrol_status if nvfancontrol_status is not None else NVFANCONTROL_STATUS
        )
        self._devfreq_dir = devfreq_dir
        self._uptime_reader: UptimeReader = (
            uptime_reader if uptime_reader is not None else read_boot_uptime
        )
        self._pid = pid if pid is not None else os.getpid()
        self._drop_caches = (
            drop_runner if drop_runner is not None else DropCachesRunner(self._executor)
        )
        # Fan ladder seams (QA follow-up): the jtop-service rung + the
        # root-direct/sudo write ladder's euid/which probes (injectable, the
        # DropCachesRunner pattern — every rung stays unit-testable).
        self._fan_rung = fan_rung
        self._euid: Callable[[], int] = euid if euid is not None else os.geteuid
        self._which: WhichChecker = which if which is not None else shutil.which
        self._locks: dict[str, asyncio.Lock] = {name: asyncio.Lock() for name in CONTROL_NAMES}
        self._state_locks: dict[Path, asyncio.Lock] = {}
        self.idempotency = IdempotencyCache(dedupe_window, clock)
        self._fan_state_path = self._state_dir / FAN_STATE_FILENAME
        self._gpu_clock_state_path = self._state_dir / GPU_CLOCK_STATE_FILENAME
        # In-memory mirror of the applied GPU ceiling (the stats.gpu_clock_mhz
        # serve key). Status frames hit this every tick; the state file is
        # only re-read when its stat token changes (agent write or external
        # edit/delete), never parsed on every frame.
        self._gpu_clock_applied: int | None = None
        self._gpu_clock_loaded = False
        self._gpu_clock_token: tuple[int, int, int, int] | None = None
        self._gpu_clock_rev = 0
        # The shipped sudoers asset hardcodes /var/lib/jolt-agent for
        # the jc baseline + tee targets — a non-default state dir silently
        # 502s jc/fan controls. Warn loudly ONCE per path (every app build
        # constructs a ControlService; per-build logging is test noise);
        # the installer must keep these aligned (or regenerate sudoers).
        if (
            self._state_dir != _SUDOERS_DEFAULT_STATE_DIR
            and str(self._state_dir) not in _warned_state_dirs
        ):
            _warned_state_dirs.add(str(self._state_dir))
            LOGGER.warning(
                "state_dir %s differs from the sudoers asset default "
                "/var/lib/jolt-agent — jetson_clocks/fan controls need "
                "matching sudoers entries",
                self._state_dir,
            )

    def _state_lock_for(self, path: Path) -> asyncio.Lock:
        """Dedicated per-file lock for read-modify-write state serialization."""
        return self._state_locks.setdefault(path, asyncio.Lock())

    # -- entry point ---------------------------------------------------------

    async def execute(
        self, control: str, request: dict[str, Any], *, request_id: str | None = None
    ) -> dict[str, Any]:
        """Validate, gate, execute under the family lock; return the ack payload.

        Raises :class:`ControlError` for every failure mode (gate, conflict,
        bad request, exec failure). Success is always a 202-shaped payload.
        """
        if control not in CONTROL_NAMES:
            raise ControlError(404, "not_found", f"unknown control '{control}'")
        capabilities = self._registry.capabilities
        family = capabilities.get("family")
        if control not in allowed_controls(capabilities):
            raise ControlError(
                403,
                "capability_not_supported",
                f"control '{control}' is not offered for this board (family: {family!r})",
            )
        lock = self._locks[control]
        if lock.locked():
            raise ControlError(
                409, "state_conflict", f"{control} transition already in progress", retryable=True
            )
        async with lock:
            journal_id = uuid.uuid4().hex
            payload = await self._dispatch(control, request, journal_id, request_id)
        LOGGER.info(
            "control accepted",
            extra={
                "control": control,
                "journal_id": journal_id,
                "request_id": request_id,
                "family": family,
            },
        )
        return payload

    async def _dispatch(
        self, control: str, request: dict[str, Any], journal_id: str, request_id: str | None
    ) -> dict[str, Any]:
        match control:
            case "nvpmodel":
                return await self._apply_nvpmodel(request, journal_id, request_id)
            case "jetson_clocks":
                return await self._apply_jetson_clocks(request, journal_id, request_id)
            case "fan":
                return await self._apply_fan(request, journal_id, request_id)
            case "power":
                return await self._apply_power(request, journal_id, request_id)
            case "drop_caches":
                return await self._apply_drop_caches(journal_id, request_id)
            case "gpu_clock":
                return await self._apply_gpu_clock(request, journal_id, request_id)
            case _:  # unreachable: execute() validates the name first
                raise ControlError(404, "not_found", f"unknown control '{control}'")

    def _ack(
        self, control: str, journal_id: str, request_id: str | None, **fields: object
    ) -> dict[str, Any]:
        ack: dict[str, Any] = {
            "accepted": True,
            "control": control,
            "request_id": request_id,
            "journal_id": journal_id,
        }
        ack.update(fields)
        return ack

    # -- nvpmodel -------------------------------------------------------------

    def _resolve_nvpmodel_mode(self, request: dict[str, Any]) -> dict[str, Any]:
        """Resolve ``{id}``/``{name}`` against the probed model list (400 otherwise)."""
        raw_models = self._registry.capabilities.get("nvpmodel_models") or []
        models: list[dict[str, Any]] = []
        for candidate in raw_models:
            if isinstance(candidate, dict):
                models.append({str(key): value for key, value in candidate.items()})
        mode_id = request.get("id")
        mode_name = request.get("name")
        if mode_id is None and mode_name is None:
            raise ControlError(
                400, "bad_request", "nvpmodel requires {'id': <int>} or {'name': <str>}"
            )
        selected: dict[str, Any] | None = None
        if mode_id is not None:
            if isinstance(mode_id, bool) or not isinstance(mode_id, int):
                raise ControlError(400, "bad_request", "nvpmodel 'id' must be an integer")
            selected = next((m for m in models if m.get("id") == mode_id), None)
        else:
            if not isinstance(mode_name, str):
                raise ControlError(400, "bad_request", "nvpmodel 'name' must be a string")
            selected = next((m for m in models if m.get("name") == mode_name), None)
        if selected is None:
            raise ControlError(
                400,
                "bad_request",
                f"unknown nvpmodel mode {mode_id if mode_id is not None else mode_name!r}",
            )
        return selected

    async def _apply_nvpmodel(
        self, request: dict[str, Any], journal_id: str, request_id: str | None
    ) -> dict[str, Any]:
        mode = self._resolve_nvpmodel_mode(request)
        capabilities = self._registry.capabilities
        store_path = self._state_dir / JC_STORE_FILENAME
        # jtop-service bounce: while jetson_clocks is active (and a baseline
        # is stored) the clocks come off for the mode switch, then back on.
        bounce = bool(capabilities.get("jetson_clocks")) and store_path.is_file()
        if bounce:
            jc_lock = self._locks["jetson_clocks"]
            if jc_lock.locked():
                raise ControlError(
                    409,
                    "state_conflict",
                    "jetson_clocks transition already in progress",
                    retryable=True,
                )
            async with jc_lock:
                await self._exec_jc_restore(store_path)
                await self._exec_nvpmodel(int(mode["id"]))
                # Capture the new mode default AFTER nvpmodel -m and BEFORE
                # jc start lifts max_freq to the ladder top.
                await self._gpu_clock_refresh_default(force=True)
                await self._exec_jc_start()
        else:
            await self._exec_nvpmodel(int(mode["id"]))
            # Ordering: the mode switch rewrites the devfreq max_freq — the
            # same capture-then-cap rule as the jc paths: the new mode
            # default is learned first, then the persisted ceiling goes
            # back on (clamped to it).
            await self._reassert_gpu_clock(force=True)
        return self._ack(
            "nvpmodel",
            journal_id,
            request_id,
            id=mode["id"],
            name=mode["name"],
            requires_reboot=bool(mode.get("requires_reboot")),
            jetson_clocks_bounced=bounce,
        )

    async def _exec_nvpmodel(self, mode_id: int) -> None:
        result = await self._run_checked(
            [SUDO_BIN, "-n", NVPMODEL_BIN, "-m", str(mode_id)],
            stdin=REBOOT_PROMPT_ANSWER,
            what="nvpmodel",
        )
        if NVPM_ERROR_MARK in result.stdout:
            raise ControlError(
                502, "exec_failed", f"{NVPM_ERROR_MARK} reported by nvpmodel (see agent journal)"
            )

    async def _exec_jc_restore(self, store_path: Path) -> None:
        await self._run_checked(
            [SUDO_BIN, "-n", JETSON_CLOCKS_BIN, "--restore", str(store_path)],
            what="jetson_clocks --restore",
        )
        # Ordering: the restore rewrites the GPU devfreq max_freq from the
        # stored baseline — capture-then-cap: re-learn the mode default,
        # then the persisted ceiling goes back on.
        await self._reassert_gpu_clock()

    async def _exec_jc_start(self) -> None:
        await self._run_checked([SUDO_BIN, "-n", JETSON_CLOCKS_BIN], what="jetson_clocks")
        # Ordering: the mode default was captured BEFORE jc start; jc rewrites
        # max_freq to the ladder top, so do NOT re-learn from sysfs here.
        await self._reassert_gpu_clock(refresh=False)

    # -- jetson_clocks ----------------------------------------------------------

    async def _apply_jetson_clocks(
        self, request: dict[str, Any], journal_id: str, request_id: str | None
    ) -> dict[str, Any]:
        enabled = request.get("enabled")
        if not isinstance(enabled, bool):
            raise ControlError(400, "bad_request", "jetson_clocks requires boolean 'enabled'")
        boot = request.get("boot")
        if boot is not None and not isinstance(boot, bool):
            raise ControlError(400, "bad_request", "jetson_clocks 'boot' must be a boolean")
        boot_flag = await self._boot_flag()
        if boot is not None and boot != boot_flag:
            await self._write_boot_flag(boot)
            boot_flag = boot
        store_path = self._state_dir / JC_STORE_FILENAME
        if enabled:
            # Baseline stored once (never overwriting a stored one), then max clocks.
            if not store_path.is_file():
                await self._run_checked(
                    [SUDO_BIN, "-n", JETSON_CLOCKS_BIN, "--store", str(store_path)],
                    what="jetson_clocks --store",
                )
                # Ordering: the ceiling is re-asserted after EVERY jc exec
                # (uniform rule — store itself never lifts clocks, but the
                # rule stays exception-free).
                await self._reassert_gpu_clock()
            # Capture the mode default BEFORE jc start: jc rewrites max_freq
            # to the ladder top, which must not be learned as the mode default.
            await self._gpu_clock_refresh_default()
            await self._exec_jc_start()
        else:
            if not store_path.is_file():
                raise ControlError(
                    409,
                    "state_conflict",
                    "jetson_clocks baseline not stored — refusing to restore an uncontrolled state",
                )
            await self._exec_jc_restore(store_path)
        return self._ack(
            "jetson_clocks",
            journal_id,
            request_id,
            enabled=enabled,
            boot=boot_flag,
            applies_after_s=JC_BOOT_APPLIES_AFTER_S,
        )

    async def _boot_flag(self) -> bool:
        state = await self._read_state(self._state_dir / JC_BOOT_FILENAME)
        return state.get("enabled") is True

    async def boot_state(self) -> dict[str, Any]:
        """The persisted boot flag + apply window (consolidation item 4).

        The read-back behind ``GET /api/v1/control/jetson_clocks`` — the
        integration seeds the on-boot switch from this at setup instead of
        holding Unknown until the first command.
        """
        return {"boot": await self._boot_flag(), "applies_after_s": JC_BOOT_APPLIES_AFTER_S}

    async def _write_boot_flag(self, enabled: bool) -> None:
        await self._write_state(
            self._state_dir / JC_BOOT_FILENAME,
            {
                "enabled": enabled,
                "applies_after_s": JC_BOOT_APPLIES_AFTER_S,
                "updated": now_iso(),
            },
        )

    async def apply_jetson_clocks_boot(self) -> bool:
        """Re-apply the persisted jetson_clocks boot flag once per boot.

        Startup hook: when ``jetson_clocks_boot.json`` carries ``enabled:
        true``, the max-clock state goes back on through the normal control
        path after the ``applies_after_s`` window since boot. The applied
        boot is stamped with the uptime at application time — an agent
        restart within the same boot skips re-application, while a real
        reboot (uptime reset) applies again. Best-effort: every failure is
        logged and swallowed, never raised. Returns whether it applied.
        """
        boot_path = self._state_dir / JC_BOOT_FILENAME
        state = await self._read_state(boot_path)
        if state.get("enabled") is not True:
            return False
        uptime = await asyncio.to_thread(self._uptime_reader)
        applied_uptime = _as_number(state.get("applied_uptime"))
        if applied_uptime is not None and uptime > applied_uptime:
            return False  # already applied within this boot
        applies_after = _as_number(state.get("applies_after_s"))
        wait = (
            applies_after if applies_after is not None else float(JC_BOOT_APPLIES_AFTER_S)
        ) - uptime
        if wait > 0:
            await asyncio.sleep(wait)
            uptime = await asyncio.to_thread(self._uptime_reader)
        try:
            await self.execute("jetson_clocks", {"enabled": True})
        except Exception:
            LOGGER.warning("jetson_clocks boot persistence failed to apply", exc_info=True)
            return False
        state["applied_uptime"] = round(uptime, 3)
        await self._write_state(boot_path, state)
        LOGGER.info(
            "jetson_clocks boot state applied", extra={"applied_uptime": state["applied_uptime"]}
        )
        return True

    # -- fan ----------------------------------------------------------------------

    async def _apply_fan(
        self, request: dict[str, Any], journal_id: str, request_id: str | None
    ) -> dict[str, Any]:
        mode = request.get("mode")
        value = request.get("value")
        if mode == "speed":
            if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 100:
                raise ControlError(
                    400, "bad_request", "fan speed requires integer 'value' in 0..100"
                )
            await self._fan_manual(value)
            return self._ack("fan", journal_id, request_id, mode="speed", value=value)
        if mode == "profile":
            if not isinstance(value, str) or not value.strip():
                raise ControlError(
                    400, "bad_request", "fan profile requires non-empty string 'value'"
                )
            profile = value.strip()
            if not _FAN_PROFILE_NAME_RE.fullmatch(profile) or any(
                ord(char) < 0x20 or ord(char) == 0x7F for char in value
            ):
                raise ControlError(
                    400,
                    "bad_request",
                    "fan profile must match ^[A-Za-z0-9_]+$ (no whitespace or control characters)",
                )
            await self._fan_profile(profile)
            return self._ack("fan", journal_id, request_id, mode="profile", value=profile)
        if mode == "default":
            await self._fan_default()
            return self._ack("fan", journal_id, request_id, mode="default")
        raise ControlError(
            400,
            "bad_request",
            "fan requires {'mode': 'profile'|'speed'|'default', 'value': ...}",
        )

    async def _fan_default(self) -> None:
        """Revert to the device default profile (fan-off semantics).

        HA's fan domain always offers turn-off and a stopped fan is a
        hardware hazard, so the integration's ``turn_off`` routes here
        instead of a 0% write. The default name is resolved from
        ``/etc/nvfancontrol.conf`` at runtime (jtop ``decode_nvfancontrol``
        semantics) — never hardcoded, never a guess.
        """
        conf_text = await self._read_file(self._nvfancontrol_conf)
        if conf_text is None:
            raise ControlError(
                409,
                "state_conflict",
                "nvfancontrol config absent — cannot resolve the device default profile",
            )
        default = decode_nvfan_default_profile(conf_text)
        if default is None:
            raise ControlError(
                409,
                "state_conflict",
                "nvfancontrol config has no FAN_DEFAULT_PROFILE — "
                "cannot resolve the device default profile",
            )
        await self._fan_profile(default)

    async def _fan_manual(self, percent: int) -> None:
        """Manual speed: jtop-service rung first, local ladder as fallback."""
        reasons: list[str] = []
        if self._fan_rung is not None:
            try:
                await self._fan_rung.set_fan_speed(float(percent))
            except Exception as exc:  # dead service / rejected command — climb down
                reasons.append(f"jtop service rung failed: {exc}")
            else:
                state = await self._read_state(self._fan_state_path)
                await self._write_state(
                    self._fan_state_path,
                    {
                        "profile": FAN_MANUAL_PROFILE,
                        "speed": percent,
                        "zones": _string_map(state.get("zones")),
                        "updated": now_iso(),
                    },
                )
                return
        else:
            reasons.append("no jtop service provider registered")
        await self._fan_manual_local(percent, reasons)

    async def _fan_manual_local(self, percent: int, reasons: list[str]) -> None:
        """Rung (b): stop nvfancontrol -> user_space governor -> PWM write."""
        channels = await self._pwm_channels()
        if not channels:
            raise ControlError(
                503,
                "service_unavailable",
                "no PWM fan channels discovered — fan control unavailable",
            )
        await self._stop_nvfancontrol_if_active(reasons)
        try:
            state = await self._read_state(self._fan_state_path)
            saved_zones = _string_map(state.get("zones"))
            duty = percent * FAN_PWM_CAP // 100
            for zone in await self._fan_thermal_zones():
                current = await self._read_policy(zone)
                if current == THERMAL_USER_SPACE:
                    continue  # already manual: keep the saved original policy
                saved_zones.setdefault(zone, current)
                await self._fan_write(f"{zone}/policy", THERMAL_USER_SPACE, reasons)
            for channel in channels:
                await self._fan_write(channel, str(duty), reasons)
        except ControlError:
            # Mid-sequence failure: the daemon is stopped and policies are
            # half-flipped. Best-effort restore so a 503 never leaves the
            # box air-cooling-less until the next request or reboot.
            await self._restore_nvfancontrol_best_effort(reasons)
            raise
        await self._write_state(
            self._fan_state_path,
            {
                "profile": FAN_MANUAL_PROFILE,
                "speed": percent,
                "zones": saved_zones,
                "updated": now_iso(),
            },
        )

    async def _restore_nvfancontrol_best_effort(self, reasons: list[str]) -> None:
        """``systemctl start nvfancontrol`` after a failed manual rung."""
        if self._which(SYSTEMCTL_BIN) is None:
            return
        try:
            await self._run_checked(
                [SYSTEMCTL_BIN, "start", NVFANCONTROL_UNIT],
                what="systemctl start nvfancontrol (failure restore)",
            )
        except ControlError as exc:
            reasons.append(f"nvfancontrol restore failed: {exc.message}")
            LOGGER.warning(
                "nvfancontrol restore after failed fan control failed too: %s",
                exc.message,
            )

    async def _fan_profile(self, profile: str) -> None:
        """Auto profile: jtop-service rung first, local systemd path as fallback."""
        if not _FAN_PROFILE_NAME_RE.fullmatch(profile):
            raise ControlError(
                400,
                "bad_request",
                "fan profile must match ^[A-Za-z0-9_]+$ (no whitespace or control characters)",
            )
        conf_text = await self._read_file(self._nvfancontrol_conf)
        if conf_text is None:
            raise ControlError(
                409, "state_conflict", "nvfancontrol config absent — profile control unavailable"
            )
        available = decode_nvfan_profiles(conf_text)
        if available and profile not in available:
            raise ControlError(
                400,
                "bad_request",
                f"unknown fan profile '{profile}' (available: {', '.join(available)})",
            )
        reasons: list[str] = []
        if self._fan_rung is not None:
            try:
                await self._fan_rung.set_fan_profile(profile)
            except Exception as exc:  # dead service / rejected command — climb down
                reasons.append(f"jtop service rung failed: {exc}")
            else:
                await self._record_profile_state(profile)
                return
        else:
            reasons.append("no jtop service provider registered")
        await self._fan_profile_local(conf_text, profile, reasons)

    async def _fan_profile_local(self, conf_text: str, profile: str, reasons: list[str]) -> None:
        """Rung (b): governor restored, config default rewritten, service started."""
        new_conf, replaced = apply_nvfan_default_profile(conf_text, profile)
        if not replaced:
            raise ControlError(
                409, "state_conflict", "nvfancontrol config has no FAN_DEFAULT_PROFILE line"
            )
        await self._stop_nvfancontrol_if_active(reasons)
        state = await self._read_state(self._fan_state_path)
        saved_zones = _string_map(state.get("zones"))
        for zone in await self._fan_thermal_zones():
            target = saved_zones.get(zone, THERMAL_DEFAULT_POLICY)
            if await self._read_policy(zone) != target:
                await self._fan_write(f"{zone}/policy", target, reasons)
        await self._fan_write(self._nvfancontrol_conf, new_conf, reasons)
        if self._which(SYSTEMCTL_BIN) is not None:
            # Mirror jtop FanService.set_profile: clear the cached status file
            # so the new FAN_DEFAULT_PROFILE takes effect on restart.
            if not await self._remove_root_or_sudo(self._nvfancontrol_status, reasons):
                raise ControlError(503, "fan_unavailable", self._fan_unavailable_message(reasons))
            await self._run_checked(
                [SYSTEMCTL_BIN, "start", NVFANCONTROL_UNIT],
                what="systemctl start nvfancontrol",
            )
        await self._record_profile_state(profile, saved_zones)

    async def _record_profile_state(
        self, profile: str, saved_zones: dict[str, str] | None = None
    ) -> None:
        if saved_zones is None:
            state = await self._read_state(self._fan_state_path)
            saved_zones = _string_map(state.get("zones"))
        await self._write_state(
            self._fan_state_path,
            {"profile": profile, "speed": None, "zones": saved_zones, "updated": now_iso()},
        )

    async def _stop_nvfancontrol_if_active(self, reasons: list[str] | None = None) -> None:
        if self._which(SYSTEMCTL_BIN) is None:
            # No systemd in this environment (container): the service is not
            # managed here — skipping the stop/start rungs IS the honest
            # outcome, never a generic exec_unavailable.
            if reasons is not None:
                reasons.append("systemctl not installed — nvfancontrol is not service-managed here")
            return
        probe = await self._executor.run(
            [SYSTEMCTL_BIN, "is-active", f"{NVFANCONTROL_UNIT}.service"], timeout=COMMAND_TIMEOUT
        )
        if probe.returncode != 0:
            return  # inactive or unknown unit — nothing to stop
        await self._run_checked(
            [SYSTEMCTL_BIN, "stop", NVFANCONTROL_UNIT], what="systemctl stop nvfancontrol"
        )

    async def _fan_write(self, path: str, value: str, reasons: list[str]) -> None:
        """One privileged write of the local rung; the typed 503 on failure."""
        if not await self._write_root_or_sudo(path, value, reasons):
            raise ControlError(503, "fan_unavailable", self._fan_unavailable_message(reasons))

    def _fan_unavailable_message(self, reasons: Sequence[str]) -> str:
        return (
            "fan control unavailable: "
            + "; ".join(reasons)
            + " — start the jtop service on the host (it runs as root), "
            "or run the agent as root with sudo and systemctl installed"
        )

    async def _write_root_or_sudo(self, path: str, value: str, reasons: list[str]) -> bool:
        """The write ladder: root-direct -> ``sudo -n tee``; False when no rung worked.

        Mirrors :class:`DropCachesRunner`: a root agent writes directly (the
        dev container, a hardened unit); the production install path keeps
        the NOPASSWD sudoers rule. sudo's own auth rejection degrades to a
        listed reason; a genuine write failure stays a 502.
        """
        if self._euid() == 0:
            try:
                await asyncio.to_thread(Path(path).write_text, value, encoding="utf-8")
            except OSError as exc:
                reasons.append(f"direct root write to {path} failed ({exc.strerror or exc.errno})")
            else:
                return True
        if self._which(SUDO_BIN) is None:
            reasons.append(f"{Path(SUDO_BIN).name} is not installed")
        else:
            result = await self._executor.run(
                [SUDO_BIN, "-n", TEE_BIN, path], stdin=value, timeout=EXEC_TIMEOUT
            )
            if result.returncode == 0:
                return True
            detail = (result.stderr or result.stdout).strip()
            if any(marker in detail.lower() for marker in SUDO_AUTH_MARKERS):
                excerpt = (detail.splitlines() or [f"exit {result.returncode}"])[0][:120]
                reasons.append(
                    f"sudo not authorized for {TEE_BIN} ({excerpt}) — "
                    "the NOPASSWD sudoers rule is required"
                )
            else:
                excerpt = detail[:200] if detail else f"exit {result.returncode}"
                raise ControlError(502, "exec_failed", f"write {path} failed: {excerpt}")
        return False

    async def _remove_root_or_sudo(self, path: str, reasons: list[str]) -> bool:
        """Remove a root-owned file: root-direct → ``sudo -n rm -f`` ladder."""
        if self._euid() == 0:
            try:
                await asyncio.to_thread(Path(path).unlink, missing_ok=True)
            except OSError as exc:
                reasons.append(
                    f"direct root removal of {path} failed ({exc.strerror or exc.errno})"
                )
            else:
                return True
        if self._which(SUDO_BIN) is None:
            reasons.append(f"{Path(SUDO_BIN).name} is not installed")
        else:
            result = await self._executor.run(
                [SUDO_BIN, "-n", RM_BIN, "-f", path], timeout=EXEC_TIMEOUT
            )
            if result.returncode == 0:
                return True
            detail = (result.stderr or result.stdout).strip()
            if any(marker in detail.lower() for marker in SUDO_AUTH_MARKERS):
                excerpt = (detail.splitlines() or [f"exit {result.returncode}"])[0][:120]
                reasons.append(
                    f"sudo not authorized for {RM_BIN} ({excerpt}) — "
                    "the NOPASSWD sudoers rule is required"
                )
            else:
                excerpt = detail[:200] if detail else f"exit {result.returncode}"
                raise ControlError(502, "exec_failed", f"remove {path} failed: {excerpt}")
        return False

    async def _read_policy(self, zone: str) -> str:
        text = await self._read_file(f"{zone}/policy")
        cleaned = (text or "").strip()
        return cleaned or THERMAL_DEFAULT_POLICY

    async def _pwm_channels(self) -> list[str]:
        """hwmon ``pwm<N>`` channels (``pwm<N>_enable`` never matches)."""

        def _scan() -> list[str]:
            channels: list[str] = []
            try:
                entries = sorted(Path(self._hwmon_dir).iterdir())
            except OSError:
                return channels
            for hwmon in entries:
                if not hwmon.is_dir():
                    continue
                try:
                    names = sorted(child.name for child in hwmon.iterdir())
                except OSError:
                    continue
                channels.extend(f"{hwmon}/{name}" for name in names if _PWM_NAME_RE.fullmatch(name))
            return channels

        return await asyncio.to_thread(_scan)

    async def _fan_thermal_zones(self) -> list[str]:
        """Zones whose cooling devices are exclusively ``pwm-fan`` (jtop fan.py).

        CPU/GPU throttling zones (other cdev types) are never touched.
        """

        def _scan() -> list[str]:
            zones: list[str] = []
            try:
                entries = sorted(Path(self._thermal_dir).iterdir())
            except OSError:
                return zones
            for zone in entries:
                if not _THERMAL_ZONE_RE.fullmatch(zone.name) or not (zone / "policy").is_file():
                    continue
                cdev_types: set[str] = set()
                try:
                    for cdev in sorted(zone.iterdir()):
                        if not _CDEV_RE.fullmatch(cdev.name):
                            continue
                        try:
                            type_text = (
                                (cdev / "type")
                                .read_text(encoding="utf-8", errors="replace")
                                .strip()
                            )
                        except OSError:
                            continue
                        if type_text:
                            cdev_types.add(type_text)
                except OSError:
                    continue  # a zone can disappear mid-scan: skip it
                if cdev_types and cdev_types <= FAN_CDEV_TYPES:
                    zones.append(str(zone))
            return zones

        return await asyncio.to_thread(_scan)

    # -- power --------------------------------------------------------------------

    async def _apply_power(
        self, request: dict[str, Any], journal_id: str, request_id: str | None
    ) -> dict[str, Any]:
        action = request.get("action")
        if not isinstance(action, str) or action not in POWER_ACTIONS:
            raise ControlError(
                400, "bad_request", f"power requires 'action' in: {', '.join(POWER_ACTIONS)}"
            )
        if action == "suspend":
            allowed = allowed_controls(self._registry.capabilities)
            if "suspend" not in allowed:
                raise ControlError(
                    403, "capability_not_supported", "suspend is not offered for this board family"
                )
            if not await self._mem_sleep_states():
                raise ControlError(
                    403,
                    "capability_not_supported",
                    "suspend unsupported: the mem_sleep probe reports no sleep states",
                )
        await self._polkit_precheck(action)
        await self._run_checked([SYSTEMCTL_BIN, action], what=f"systemctl {action}")
        return self._ack("power", journal_id, request_id, action=action)

    async def _polkit_precheck(self, action: str) -> None:
        """``pkcheck`` the login1 action (plain, then ``-multiple-sessions``).

        A missing ``pkcheck`` binary surfaces from the executor as a clean
        503 ``exec_unavailable`` — the documented polkit-absent degradation.
        """
        base_action = LOGIN1_ACTIONS[action]
        for action_id in (base_action, f"{base_action}-multiple-sessions"):
            result = await self._executor.run(
                [PKCHECK_BIN, "--action-id", action_id, "--process", str(self._pid)],
                timeout=COMMAND_TIMEOUT,
            )
            if result.returncode == 0:
                return
        raise ControlError(
            403,
            "polkit_denied",
            f"polkit does not authorize {base_action} for jolt-agent — install the polkit ruleset",
        )

    async def _mem_sleep_states(self) -> list[str]:
        text = await self._read_file(self._mem_sleep_path)
        return parse_mem_sleep_states(text) if text is not None else []

    # -- drop_caches ----------------------------------------------------------------

    async def _apply_drop_caches(self, journal_id: str, request_id: str | None) -> dict[str, Any]:
        outcome = await self._drop_caches.run()
        return self._ack(
            "drop_caches",
            journal_id,
            request_id,
            reclaimed_kib=outcome.reclaimed_kib,
            helper=outcome.helper,
            note=DROP_CACHES_NOTE,
        )

    # -- gpu_clock --------------------------------------------------------------------

    async def _apply_gpu_clock(
        self, request: dict[str, Any], journal_id: str, request_id: str | None
    ) -> dict[str, Any]:
        if "mhz" not in request:
            raise ControlError(400, "bad_request", "gpu_clock requires {'mhz': <int> | null}")
        mhz = request["mhz"]
        if mhz is not None and (isinstance(mhz, bool) or not isinstance(mhz, int) or mhz <= 0):
            raise ControlError(
                400, "bad_request", "gpu_clock 'mhz' must be a positive integer or null"
            )
        mechanism = self._gpu_clock_mechanism()
        if mechanism not in (MECHANISM_DEVFREQ, MECHANISM_SMI):
            raise ControlError(
                503,
                "gpu_clock_unavailable",
                "gpu_clock offers no mechanism for this board — the capability "
                "probe reported no ceiling mechanism",
            )
        async with self._state_lock_for(self._gpu_clock_state_path):
            default_mhz = await self._gpu_clock_mode_default()
            if mechanism == MECHANISM_DEVFREQ:
                applied, mode_limited = await self._gpu_clock_devfreq(mhz, default_mhz)
            else:
                applied, mode_limited = await self._gpu_clock_smi(mhz, default_mhz)
            await self._write_gpu_clock_state(mhz, applied, default_mhz)
        ack = self._ack(
            "gpu_clock",
            journal_id,
            request_id,
            requested_mhz=mhz,
            applied_mhz=applied,
            mechanism=mechanism,
        )
        if mode_limited:
            # The mode cap (not the ladder) forced the realized value below
            # the request — the honest flag for a preset above a weak mode.
            ack["mode_limited"] = True
        return ack

    def _gpu_clock_mechanism(self) -> str | None:
        """The ceiling mechanism the capability probe reported, else None."""
        capability = self._registry.capabilities.get("gpu_clock")
        if isinstance(capability, dict):
            mechanism = capability.get("mechanism")
            if mechanism in (MECHANISM_DEVFREQ, MECHANISM_SMI):
                return str(mechanism)
        return None

    async def _gpu_clock_mode_default(self) -> int:
        """The mode default governing clamping and the restore.

        The persisted ``default_mhz`` is the maintained truth — refreshed by
        the capture-then-cap hooks at every agent-driven devfreq rewrite and
        by the boot hook; the probe's advert value is the fallback (a
        ``gpu_clock.json`` predating the field re-probes through it — the
        default is never guessed).
        """
        state = await self._read_state(self._gpu_clock_state_path)
        candidates: list[object] = [state.get("default_mhz")]
        capability = self._registry.capabilities.get("gpu_clock")
        if isinstance(capability, dict):
            candidates.append(capability.get("default_mhz"))
        for candidate in candidates:
            if isinstance(candidate, int) and not isinstance(candidate, bool) and candidate > 0:
                return candidate
        raise ControlError(
            503,
            "gpu_clock_unavailable",
            "gpu_clock mode default unknown — neither the persisted state nor "
            "the capability advert carries a default_mhz; re-probe the board",
        )

    async def _gpu_clock_devfreq(
        self, mhz: int | None, default_mhz: int
    ) -> tuple[int | None, bool]:
        """Cap (or restore) every GPU devfreq node's ``max_freq``.

        A request clamps to the mode default and snaps down to the ladder —
        the realized ceiling is the highest available frequency at or below
        ``min(request, mode default)`` (an 1100 MHz request realizes 1020 on
        an Orin ladder), written back as the raw devfreq value. ``null``
        restores the MODE DEFAULT — the learned nvpmodel max written verbatim
        (nvpmodel itself keeps non-ladder maxima in ``max_freq``), NEVER the
        ladder top, which would override the power mode's cap. Every
        ``*gpu*`` node gets the same write — a board with a single GPU
        devfreq node (Orin) is the common case. Returns
        ``(applied label | None at default, mode_limited)``.
        """
        nodes = await asyncio.to_thread(devfreq_gpu_nodes, self._devfreq_dir)
        frequencies: list[int] = []
        for node in nodes:
            text = await self._read_file(f"{node}/{AVAILABLE_FREQUENCIES_FILE}")
            frequencies.extend(parse_available_frequencies(text))
        if not frequencies:
            raise ControlError(
                503,
                "gpu_clock_unavailable",
                f"no GPU devfreq node under {self._devfreq_dir} reports available_frequencies",
            )
        mode_limited = False
        if mhz is None:
            value = str(mhz_to_hz(default_mhz))
            applied: int | None = None
        else:
            realized, mode_limited = resolve_mode_capped(frequencies, mhz, default_mhz)
            if realized is None:
                raise ControlError(
                    400,
                    "bad_request",
                    f"gpu_clock {mhz} MHz is below the lowest available step "
                    f"({hz_to_mhz(min(frequencies))} MHz)",
                )
            value = str(realized)
            applied = hz_to_mhz(realized)
        for node in nodes:
            await self._run_checked(
                [SUDO_BIN, "-n", TEE_BIN, f"{node}/{MAX_FREQ_FILE}"],
                stdin=value,
                what="gpu_clock max_freq",
            )
        return applied, mode_limited

    async def _gpu_clock_smi(self, mhz: int | None, default_mhz: int) -> tuple[int | None, bool]:
        """DGX Spark: ``nvidia-smi -lgc 0,<mhz>`` caps, ``-rgc`` restores.

        The clamping is uniform: a request above the mode default (the
        driver's application clock) clamps to it — every curated preset sits
        below it, so only raw requests ever hit the cap. ``-lgc`` takes any
        MHz within the hardware range (no ladder snap); an out-of-range lock
        surfaces nvidia-smi's own error as the 502. ``null`` runs ``-rgc``
        — the driver default — and reports at-default.
        """
        if mhz is None:
            await self._run_checked(
                [SUDO_BIN, "-n", NVIDIA_SMI_BIN, "-rgc"], what="nvidia-smi -rgc"
            )
            return None, False
        target = min(mhz, default_mhz)
        await self._run_checked(
            [SUDO_BIN, "-n", NVIDIA_SMI_BIN, "-lgc", f"0,{target}"], what="nvidia-smi -lgc"
        )
        return target, default_mhz < mhz

    async def _write_gpu_clock_state(
        self, mhz: int | None, applied: int | None, default_mhz: int
    ) -> None:
        await self._write_state(
            self._gpu_clock_state_path,
            {
                "mhz": mhz,
                "applied_mhz": applied,
                "default_mhz": default_mhz,
                "updated": now_iso(),
            },
        )

    @property
    def gpu_clock_rev(self) -> int:
        """Revision counter bumped when the applied GPU ceiling changes."""
        return self._gpu_clock_rev

    def _gpu_clock_state_token(self) -> tuple[int, int, int, int] | None:
        """Cheap stat token of gpu_clock.json (None when absent)."""
        try:
            info = self._gpu_clock_state_path.stat()
        except OSError:
            return None
        return (info.st_ino, info.st_mtime_ns, info.st_ctime_ns, info.st_size)

    @staticmethod
    def _applied_from_state(state: Mapping[str, Any]) -> int | None:
        applied = state.get("applied_mhz")
        if isinstance(applied, bool) or not isinstance(applied, int):
            return None
        return applied

    def _sync_gpu_clock_mirror(
        self, state: Mapping[str, Any], token: tuple[int, int, int, int] | None
    ) -> None:
        """Refresh the served ceiling mirror after a validated state read/write."""
        applied = self._applied_from_state(state)
        if applied != self._gpu_clock_applied:
            self._gpu_clock_rev += 1
        self._gpu_clock_applied = applied
        self._gpu_clock_token = token
        self._gpu_clock_loaded = True

    async def gpu_clock_mhz(self) -> int | None:
        """The applied GPU ceiling — the ``stats.gpu_clock_mhz`` serve key.

        The integer ceiling once applied; ``None`` means the GPU stands at
        its DEFAULT (never capped, or restored) — the integration's
        default-confirm reads exactly that distinction, mirroring how the
        nvpmodel mode rides the stats section.

        Served from the in-memory mirror; the state file is re-read only
        when its stat token changes (the agent's own writes refresh the
        mirror directly).
        """
        if not self._gpu_clock_loaded or self._gpu_clock_state_token() != self._gpu_clock_token:
            async with self._state_lock_for(self._gpu_clock_state_path):
                if (
                    not self._gpu_clock_loaded
                    or self._gpu_clock_state_token() != self._gpu_clock_token
                ):
                    await self._read_state(self._gpu_clock_state_path)
        return self._gpu_clock_applied

    async def apply_gpu_clock_boot(self) -> bool:
        """Re-apply the persisted GPU ceiling once per boot.

        Startup hook mirroring :meth:`apply_jetson_clocks_boot`: first the
        persisted mode default is refreshed from the devfreq nodes — a
        ``gpu_clock.json`` without ``default_mhz`` (pre-v2) re-probes here,
        never guesses — then an integer ceiling goes back on through the
        normal control path. The applied boot is stamped with the uptime at
        application time — an agent restart within the same boot skips
        re-application, while a real reboot (uptime reset) applies again. A
        persisted restore (``mhz: null``) is a no-op for the cap: the GPU
        stands at its mode default either way.
        Best-effort: every failure is logged and swallowed, never raised.
        Returns whether it applied.
        """
        await self._gpu_clock_refresh_default()
        async with self._state_lock_for(self._gpu_clock_state_path):
            state = await self._read_state(self._gpu_clock_state_path)
        mhz = state.get("mhz")
        if isinstance(mhz, bool) or not isinstance(mhz, int):
            return False
        uptime = await asyncio.to_thread(self._uptime_reader)
        applied_uptime = _as_number(state.get("applied_uptime"))
        if applied_uptime is not None and uptime > applied_uptime:
            return False  # already applied within this boot
        try:
            await self.execute("gpu_clock", {"mhz": mhz})
        except Exception:
            LOGGER.warning("gpu_clock boot persistence failed to apply", exc_info=True)
            return False
        # Re-read AFTER the apply under the state lock: the write carries the
        # realized law (applied can differ from requested under the mode cap);
        # the stamp must land on top of it, never resurrect the pre-apply values.
        async with self._state_lock_for(self._gpu_clock_state_path):
            stamped = await self._read_state(self._gpu_clock_state_path)
            stamped["applied_uptime"] = round(uptime, 3)
            await self._write_state(self._gpu_clock_state_path, stamped)
        LOGGER.info(
            "gpu_clock boot state applied", extra={"applied_uptime": stamped["applied_uptime"]}
        )
        return True

    async def _reassert_gpu_clock(self, *, refresh: bool = True, force: bool = False) -> None:
        """Capture-then-cap after an agent-driven devfreq rewrite.

        Ordering: ``jetson_clocks`` (store/start/restore) and the nvpmodel
        paths rewrite the GPU devfreq ``max_freq`` — first the mode default
        is re-learned from the rewrite (capture), then the persisted ceiling
        goes back on through the normal control path (cap), clamped to the
        freshly learned default. ``refresh=False`` reuses the mode default
        captured BEFORE a rewrite that would otherwise overwrite it
        (``jetson_clocks start`` writes the ladder top). Guarded by the state
        file; never fails the host action — every error is logged and swallowed.
        """
        if refresh:
            await self._gpu_clock_refresh_default(force=force)
        async with self._state_lock_for(self._gpu_clock_state_path):
            state = await self._read_state(self._gpu_clock_state_path)
        mhz = state.get("mhz")
        if isinstance(mhz, bool) or not isinstance(mhz, int):
            return
        try:
            await self.execute("gpu_clock", {"mhz": mhz})
        except Exception:
            LOGGER.warning(
                "gpu_clock ceiling re-assert failed after devfreq rewrite", exc_info=True
            )

    async def _gpu_clock_refresh_default(self, *, force: bool = False) -> None:
        """Re-learn the mode default into the persisted state (best-effort).

        Writes only when the state file exists and a fresh sysfs read
        differs — never creates the file, never overwrites a read that only
        echoes the agent's own ceiling (unless ``force``: an nvpmodel mode
        switch has just written the mode max_freq itself). Residue: an
        OUT-OF-BAND nvpmodel change (not via the agent) stales the persisted
        ``default_mhz`` until the next agent-side nvpmodel/jc event or agent
        restart.
        """
        async with self._state_lock_for(self._gpu_clock_state_path):
            state = await self._read_state(self._gpu_clock_state_path)
            if not state:
                return
            learned = await self._gpu_clock_default_from_sysfs(state, skip_applied_echo=not force)
            if learned is None or state.get("default_mhz") == learned:
                return
            state["default_mhz"] = learned
            state["updated"] = now_iso()
            await self._write_state(self._gpu_clock_state_path, state)

    async def _gpu_clock_default_from_sysfs(
        self, state: dict[str, Any], *, skip_applied_echo: bool = True
    ) -> int | None:
        """The mode default the devfreq nodes report right now; ``None``
        when sysfs cannot speak or only echoes our own ceiling.

        An applied ceiling REPLACES the mode cap in ``max_freq`` — reading
        it back says nothing about the power mode. When the read value
        equals the ceiling we applied, it is that echo and is skipped (an
        active ceiling must never poison the learned default across agent
        restarts) unless ``skip_applied_echo`` is False (an nvpmodel bulk
        rewrite is authoritative); any other value is someone else's rewrite
        (nvpmodel mode switch, jetson_clocks) and IS the current mode default.
        The lowest readable ``max_freq`` wins across nodes — one value is
        written to every node, so only the minimum respects every node's cap.
        """
        nodes = await asyncio.to_thread(devfreq_gpu_nodes, self._devfreq_dir)
        ceilings: list[int] = []
        for node in nodes:
            text = await self._read_file(f"{node}/{MAX_FREQ_FILE}")
            if text is None:
                continue
            try:
                ceilings.append(hz_to_mhz(int(text.strip())))
            except ValueError:
                continue  # a malformed max_freq never fabricates a default
        if not ceilings:
            return None
        learned = min(ceilings)
        applied = state.get("applied_mhz")
        if (
            skip_applied_echo
            and isinstance(applied, int)
            and not isinstance(applied, bool)
            and learned == applied
        ):
            return None
        return learned

    # -- shared exec/state helpers ---------------------------------------------------

    async def _run_checked(
        self,
        command: Sequence[str],
        *,
        stdin: str | None = None,
        timeout: float = EXEC_TIMEOUT,
        what: str | None = None,
    ) -> ExecResult:
        result = await self._executor.run(command, stdin=stdin, timeout=timeout)
        if result.returncode != 0:
            detail = (result.stderr or result.stdout).strip()
            excerpt = detail[:200] if detail else f"exit {result.returncode}"
            raise ControlError(502, "exec_failed", f"{what or command[0]} failed: {excerpt}")
        return result

    async def _read_state_raw(self, path: Path) -> dict[str, Any]:
        def _read() -> dict[str, Any]:
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                return {}
            return data if isinstance(data, dict) else {}

        return await asyncio.to_thread(_read)

    async def _read_state(self, path: Path) -> dict[str, Any]:
        if path != self._gpu_clock_state_path:
            return await self._read_state_raw(path)
        state: dict[str, Any] = {}
        token_before: tuple[int, int, int, int] | None = None
        token_after: tuple[int, int, int, int] | None = None
        for _ in range(3):
            token_before = self._gpu_clock_state_token()
            state = await self._read_state_raw(path)
            token_after = self._gpu_clock_state_token()
            if token_after == token_before:
                self._sync_gpu_clock_mirror(state, token_before)
                return state
        # A writer raced every retry: keep the last value but do not label it
        # with a matching token; the next call re-reads.
        self._sync_gpu_clock_mirror(state, None)
        self._gpu_clock_loaded = False
        return state

    async def _write_state(self, path: Path, data: dict[str, Any]) -> None:
        def _write() -> None:
            path.parent.mkdir(parents=True, exist_ok=True)
            atomic_write_text(
                path, json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8"
            )

        await asyncio.to_thread(_write)
        if path == self._gpu_clock_state_path:
            # Read the file back through the token-validated reader: an
            # external writer racing our write must leave the mirror matching
            # the actual on-disk state (never our payload under its token).
            await self._read_state(path)


# --------------------------------------------------------------------------
# HTTP layer (idempotency envelope + problem+json; no import cycle with app)
# --------------------------------------------------------------------------

KEY_CONTROL = web.AppKey("jolt_control", ControlService)


async def handle_control(request: web.Request) -> web.Response:
    """``POST /api/v1/control/{name}`` — capability-gated, idempotent control ack."""
    name = request.match_info["name"]
    if name not in CONTROL_NAMES:
        return problem_response(404, "not_found", f"unknown control '{name}'")
    service = request.app[KEY_CONTROL]

    payload: dict[str, Any] = {}
    if request.can_read_body:
        try:
            parsed = await request.json()
        except ValueError:
            return problem_response(400, "bad_request", "request body must be valid JSON")
        if not isinstance(parsed, dict):
            return problem_response(400, "bad_request", "request body must be a JSON object")
        payload = parsed

    request_id = request.headers.get(REQUEST_ID_HEADER)
    if request_id is not None:
        entry = service.idempotency.lookup(name, request_id)
        if entry is not None:
            if entry.phase == "running":
                return problem_response(
                    409, "state_conflict", "duplicate request already in flight", retryable=True
                )
            LOGGER.info(
                "control replayed",
                extra={
                    "control": name,
                    "request_id": request_id,
                    "journal_id": entry.payload.get("journal_id"),
                },
            )
            return web.json_response(entry.payload, status=entry.status)
        service.idempotency.begin(name, request_id)

    try:
        result = await service.execute(name, payload, request_id=request_id)
    except ControlError as exc:
        if request_id is not None:
            service.idempotency.discard(name, request_id)
        LOGGER.warning(
            "control rejected",
            extra={
                "control": name,
                "code": exc.code,
                "status": exc.status,
                "request_id": request_id,
            },
        )
        return problem_response(exc.status, exc.code, exc.message, retryable=exc.retryable)
    except asyncio.CancelledError:
        if request_id is not None:
            service.idempotency.discard(name, request_id)
        raise
    except Exception:
        if request_id is not None:
            service.idempotency.discard(name, request_id)
        LOGGER.exception("control crashed", extra={"control": name, "request_id": request_id})
        return problem_response(500, "internal_error", "control execution failed", retryable=True)

    if request_id is not None:
        service.idempotency.complete(name, request_id, 202, result)
    return web.json_response(result, status=202)


async def handle_control_state(request: web.Request) -> web.Response:
    """``GET /api/v1/control/{name}`` — persisted control state read-back.

    Only ``jetson_clocks`` has a persisted control state today (the boot
    flag file); every other family answers 404 — their live state rides the
    telemetry sections, not a control read-back.
    """
    name = request.match_info["name"]
    if name not in CONTROL_NAMES:
        return problem_response(404, "not_found", f"unknown control '{name}'")
    if name != "jetson_clocks":
        return problem_response(
            404, "not_found", f"control '{name}' has no readable persisted state"
        )
    service = request.app[KEY_CONTROL]
    return web.json_response(await service.boot_state())


def register_control_routes(app: web.Application) -> None:
    """Attach the control-plane routes (called once from ``create_app``)."""
    app.router.add_post(f"{API_PREFIX}/control/{{name}}", handle_control)
    app.router.add_get(f"{API_PREFIX}/control/{{name}}", handle_control_state)


__all__ = [
    "CONTROL_NAMES",
    "ControlError",
    "ControlService",
    "DedupeEntry",
    "DropCachesOutcome",
    "DropCachesRunner",
    "ExecResult",
    "Executor",
    "IdempotencyCache",
    "SubprocessExecutor",
    "handle_control",
    "register_control_routes",
]
