# SPDX-FileCopyrightText: 2026 Mieszko Syty
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# This file is part of jolt-agent, free software: you can redistribute
# it and/or modify it under the terms of the GNU Affero General Public
# License as published by the Free Software Foundation, either version 3
# of the License, or (at your option) any later version.

"""Agent self-upgrade: ``POST /api/v1/upgrade`` + status.

The contract: the staged, rollbackable procedure:

1. Download the release tarball (``url`` from the HA integration) into the
   staging dir and re-verify its sha256 **agent-side** (the trust chain:
   GitHub HTTPS + hash from the channel manifest fetched by HA, re-checked
   here).
2. Unpack to ``<releases-root>/releases/<version>/`` with sanitization
   (no ``..``, no absolute paths, no symlink/hardlink members), build an
   offline venv from the tarball's ``wheelhouse/`` (``pip install --no-index
   --find-links``) and run the selfcheck (import + identity smoke inside the
   new venv). A same-version reinstall stages into a transient sibling and
   atomically exchanges it into the canonical ``releases/<version>/`` path
   after checks (old tree preserved as ``previous``), so ``current`` never
   points at a non-canonical directory.
3. Health-gate passed ⇒ write the upgrade state file (``pending``), then
   atomically flip the ``current`` symlink (tmp symlink + rename + dir fsync —
   it can never dangle) and terminate the process non-zero so systemd's
   ``Restart=on-failure`` starts the new release. A systemctl restart from
   inside the service cgroup is racy: systemd kills the client with SIGTERM
   (exit -15) while stopping the old agent, which the old process can
   misread as a rejected restart and roll back.
4. Post-start handshake (30 s budget): the **new** process reads the state
   file at app startup, verifies (running version == target, release dir
   present) and marks it ``ok``. On failure — or when verification never
   completes — it rolls **itself** back: flip ``current`` to the previous
   release, restart, report. The handshake therefore survives the restart
   that the upgrade itself triggers (the old process cannot observe its own
   death).
5. Keep the last 2 releases: ``current`` + the previous target are always
   protected; anything else under ``releases/`` is pruned.

Release tarball format (``tar.gz``, defined here for the release tooling):

    manifest.json          {"version": <str>, "sha256": <code digest>}
    wheelhouse/*.whl       offline pip sources (must include the
                           ``jolt-agent`` wheel + its deps)
    unit/ data/            installer assets (release tree exact pack)
    ...                    any other release payload

``manifest.json``'s ``sha256`` is the **code digest** of the release tree:
sha256 over, in sorted relative-path order, ``<relpath>\\n<file-sha256>\\n``
for every file **except** the root ``manifest.json`` itself (a tarball cannot
carry its own hash; nested ``manifest.json`` files are covered). The agent
recomputes the digest after unpacking and refuses the release on mismatch — an
offline integrity gate independent of the download hash.
The **channel manifest**'s ``sha256`` is the **tarball's SHA-256** — the value
the HA integration sends in the upgrade request and this agent checks against
the downloaded file before unpacking. One field, one meaning. Release tooling
must mirror both definitions exactly.

While a staging run is active the app answers 503 ``upgrading`` with the
progress payload on every other v1 route;
``GET /api/v1/upgrade/status`` stays reachable so the integration can poll
progress. ``X-Request-Id`` dedupes acceptance (control.py pattern); a
concurrent upgrade answers 409. The token file is never touched, so
rotation/grace survives the upgrade. jtop bumps live inside the
agent venv only — the system-level jtop.service is never touched.

An older ``jetson-agent`` release cannot self-update into this package —
its upgrade code targets the older wheel/unit names, so the offline pip
install fails safely and the old release keeps serving. That one
transition is carried by re-running ``client/install.sh`` on the host
(its migration hook stops the old unit, copies the state dir and removes
the old artifacts — see the README, "Upgrading from jetson-agent").
Every update within ``jolt-agent`` uses this flow unchanged. The release
wheelhouse carries a ``jetson-stats`` wheel (a jolt-agent dependency on
aarch64 Linux), and the new venv then pins ``jetson-stats`` to the exact
version already running in the current venv, keeping the client paired with
the untouched system ``jtop.service``."""

from __future__ import annotations

import asyncio
import contextlib
import ctypes
import errno
import hmac
import importlib.metadata
import json
import logging
import os
import re
import shutil
import tarfile
import uuid
from collections.abc import Awaitable, Callable, Mapping
from pathlib import Path, PurePosixPath
from typing import Any, Final, Protocol, cast

import aiohttp
from aiohttp import web

from jolt_agent import __version__
from jolt_agent.binaries import PYTHON_BIN
from jolt_agent.code_digest import code_digest
from jolt_agent.code_digest import sha256_file as _sha256_file
from jolt_agent.control import (
    API_PREFIX,
    REQUEST_ID_HEADER,
    ExecResult,
    Executor,
    IdempotencyCache,
    SubprocessExecutor,
)
from jolt_agent.problem import PROBLEM_CONTENT_TYPE, problem_response
from jolt_agent.timeutil import now_iso

# HTTP constants mirrored from control.py (same cycle rationale).
LOGGER = logging.getLogger("jolt_agent.upgrade")

# --------------------------------------------------------------------------
# Constants
# --------------------------------------------------------------------------

#: Installer-owned root: ``<root>/releases/<ver>/`` + ``<root>/current``.
RELEASES_ROOT = Path("/opt/jolt-agent")
CURRENT_LINK = "current"
RELEASES_DIR = "releases"
STAGING_DIR = "staging"

#: Handshake state file in the agent state dir — survives the restart.
UPGRADE_STATE_FILENAME = "upgrade-state.json"

#: The unit we restart ourselves (polkit manage-units grant).
AGENT_UNIT = "jolt-agent.service"

MANIFEST_FILENAME = "manifest.json"
WHEELHOUSE_DIR = "wheelhouse"
RELEASE_PACKAGE = "jolt-agent"  # the distribution installed from the wheelhouse
JETSON_STATS_PACKAGE = "jetson-stats"
JETSON_STATS_FLOOR = "7.2.0"

DOWNLOAD_TIMEOUT = 300.0
DOWNLOAD_ATTEMPTS = 3
DOWNLOAD_RETRY_DELAYS = (0.5, 1.5)
VENV_CREATE_TIMEOUT = 120.0
VENV_BUILD_TIMEOUT = 600.0
SELF_CHECK_TIMEOUT = 60.0

#: Floor for staging a release (tarball + unpack + venv): fail fast below.
MIN_STAGE_FREE_BYTES: Final = 512 * 1024 * 1024

#: Post-start verification budget (step 4).
VERIFY_BUDGET_SECONDS = 30.0

#: Upper bound on rollback-triggered restarts before failing closed.
ROLLBACK_MAX_ATTEMPTS = 2

#: State-file phases (written pre-restart, consumed by the new process).
PHASE_PENDING = "pending"
PHASE_OK = "ok"
PHASE_ROLLING_BACK = "rolling_back"
PHASE_ROLLBACK_COMPLETE = "rollback_complete"
PHASE_FAILED = "failed"

#: Versions double as directory names — conservative charset, no ``..``.
VERSION_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]*")
SHA256_RE = re.compile(r"[0-9a-f]{64}")

#: Idempotency family key for the dedupe cache (control.py pattern).
UPGRADE_DEDUPE_KEY = "upgrade"

#: Routes exempt from the 503 ``upgrading`` gate (status must stay pollable;
#: the POST answers 409 from the manager itself).
UPGRADE_ROUTE = f"{API_PREFIX}/upgrade"
UPGRADE_STATUS_ROUTE = f"{UPGRADE_ROUTE}/status"
GATE_EXEMPT_PATHS: frozenset[str] = frozenset({UPGRADE_ROUTE, UPGRADE_STATUS_ROUTE})

# Selfcheck: import + identity/status smoke inside the freshly built venv
# (step 2). Exit 0 == healthy release.
SELFCHECK_SOURCE = """
import asyncio
import json

import jtop

from jolt_agent import __version__
from jolt_agent.identity import IdentityResolver
from jolt_agent.providers import default_registry


async def _main() -> None:
    identity = await IdentityResolver(default_registry()).get()
    print(json.dumps({"version": __version__, "device_id": identity["device_id"]}))


asyncio.run(_main())
"""

# --------------------------------------------------------------------------
# Errors + seams
# --------------------------------------------------------------------------


class UpgradeError(Exception):
    """An upgrade stage failed; maps 1:1 to problem+json."""

    def __init__(self, status: int, code: str, message: str, *, retryable: bool = False) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.retryable = retryable


class ReleaseDownloader(Protocol):
    """Fetches a release tarball to ``dest`` (default: aiohttp stream)."""

    async def download(self, url: str, dest: Path) -> None: ...


class AiohttpDownloader:
    """Default downloader: stream ``url`` to ``dest`` over HTTP(S).

    Transient transport/5xx failures retry with a short backoff; deterministic
    filesystem errors fail fast with the underlying path/errno in the message
    (a root-owned staging directory used to surface only "release download
    failed", hiding the real PermissionError).
    """

    async def download(self, url: str, dest: Path) -> None:
        timeout = aiohttp.ClientTimeout(total=DOWNLOAD_TIMEOUT, connect=30.0)
        headers = {
            "User-Agent": f"jolt-agent/{__version__}",
            "Accept": "application/octet-stream",
        }
        last_error: Exception | None = None
        for attempt in range(DOWNLOAD_ATTEMPTS):
            try:
                await self._download_once(url, dest, timeout, headers)
                return
            except UpgradeError as exc:
                if not exc.retryable or attempt + 1 >= DOWNLOAD_ATTEMPTS:
                    raise
                last_error = exc
            except (aiohttp.ClientError, TimeoutError, asyncio.TimeoutError, OSError) as exc:
                if isinstance(
                    exc,
                    (
                        PermissionError,
                        FileNotFoundError,
                        IsADirectoryError,
                        NotADirectoryError,
                    ),
                ):
                    raise UpgradeError(
                        500,
                        "download_failed",
                        f"cannot write release staging file {dest}: {exc}",
                        retryable=False,
                    ) from exc
                last_error = exc
                if attempt + 1 >= DOWNLOAD_ATTEMPTS:
                    break
            delay_index = min(attempt, len(DOWNLOAD_RETRY_DELAYS) - 1)
            await asyncio.sleep(DOWNLOAD_RETRY_DELAYS[delay_index])
        detail = f"{type(last_error).__name__}: {last_error}" if last_error else "unknown error"
        raise UpgradeError(
            502,
            "download_failed",
            f"release download failed: {detail}",
            retryable=True,
        ) from last_error

    async def _download_once(
        self,
        url: str,
        dest: Path,
        timeout: aiohttp.ClientTimeout,
        headers: dict[str, str],
    ) -> None:
        await asyncio.to_thread(dest.parent.mkdir, parents=True, exist_ok=True)
        async with (
            aiohttp.ClientSession(timeout=timeout, headers=headers) as session,
            session.get(url) as response,
        ):
            if response.status != 200:
                raise UpgradeError(
                    502,
                    "download_failed",
                    f"release URL returned HTTP {response.status}",
                    retryable=response.status in (429, 500, 502, 503, 504),
                )
            handle = await asyncio.to_thread(dest.open, "wb")
            try:
                loop = asyncio.get_running_loop()
                async for chunk in response.content.iter_chunked(65536):
                    # disk writes never run on the loop (repo doctrine) —
                    # each chunk lands via the default executor
                    await loop.run_in_executor(None, handle.write, chunk)
            finally:
                await asyncio.to_thread(handle.close)


BootVerifier = Callable[[dict[str, Any]], Awaitable[None]]
"""Verifies the booting release; raises :class:`UpgradeError` on failure."""

VersionProvider = Callable[[], str]
"""The version the *running* process reports (seam for tests)."""

SelfCheckFn = Callable[[Path], Awaitable[bool]]
"""Runs the release selfcheck; True == healthy."""


# --------------------------------------------------------------------------
# Pure helpers (integrity, sanitization, atomic filesystem operations)
# --------------------------------------------------------------------------


def _safe_member_name(name: str) -> PurePosixPath:
    """Validate one tar member name; raises :class:`UpgradeError` on abuse."""
    if not name or "\0" in name or name.startswith("/") or name.startswith("\\"):
        raise UpgradeError(400, "unsafe_tar_member", f"refusing tar member {name!r}")
    parts = PurePosixPath(name).parts
    if not parts or ".." in parts:
        raise UpgradeError(400, "unsafe_tar_member", f"refusing tar member {name!r}")
    return PurePosixPath(name)


def extract_tarball(tarball: Path, dest: Path) -> None:
    """Unpack a release ``tar.gz`` into ``dest`` — sanitized, member by member.

    Only regular files and directories are extracted; symlinks, hardlinks and
    device nodes are rejected outright (a release tarball never needs them),
    and every name is checked against traversal/absolute-path abuse.
    """
    dest.mkdir(parents=True, exist_ok=True)
    try:
        with tarfile.open(tarball, "r:gz") as archive:
            for member in archive:
                rel = _safe_member_name(member.name)
                target = dest.joinpath(*rel.parts)
                if member.isdir():
                    target.mkdir(parents=True, exist_ok=True)
                    continue
                if not member.isfile() or member.issym() or member.islnk():
                    raise UpgradeError(
                        400, "unsafe_tar_member", f"unsupported tar member type: {member.name!r}"
                    )
                target.parent.mkdir(parents=True, exist_ok=True)
                extracted = archive.extractfile(member)
                if extracted is None:  # pragma: no cover — isfile() implies readable
                    raise UpgradeError(
                        400, "invalid_tarball", f"unreadable tar member: {member.name!r}"
                    )
                with extracted, target.open("wb") as out:
                    shutil.copyfileobj(extracted, out)
    except (tarfile.TarError, OSError) as exc:
        raise UpgradeError(
            400, "invalid_tarball", f"release is not a readable tar.gz: {exc}"
        ) from exc


def _fsync_dir(path: Path) -> None:
    """fsync a directory so a rename inside it survives powerloss."""
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def atomic_flip(link: Path, target: Path) -> None:
    """Point ``link`` at ``target`` atomically: tmp symlink + rename + fsync.

    ``rename(2)`` replaces the existing symlink in one step, so ``current``
    never dangles and never briefly disappears (powerloss rule). Refuses a
    missing target directory so it can never create a dangling ``current``.
    """
    if not target.is_dir():
        raise UpgradeError(
            500, "release_missing", f"refusing to point {link} at missing directory {target}"
        )
    tmp = link.with_name(link.name + ".tmp")
    if tmp.is_symlink() or tmp.exists():
        tmp.unlink()
    tmp.symlink_to(target)
    # os.rename (not Path.rename): atomic replace(2) on POSIX, and the
    # module-level lookup keeps the syscall monkeypatchable on Python 3.10,
    # where pathlib binds os.rename at import time.
    os.rename(tmp, link)  # noqa: PTH104 — see comment above
    _fsync_dir(link.parent)


def _readlink_target(link: Path) -> Path | None:
    """The symlink target of ``link``, or None when absent/not a symlink."""
    try:
        return link.readlink()
    except OSError:
        return None


def _same_path(left: Path, right: Path) -> bool:
    """True when two paths identify the same filesystem entry."""
    if left == right:
        return True
    try:
        return left.resolve() == right.resolve()
    except OSError:
        return False


_AT_FDCWD = -100
_RENAME_EXCHANGE = 2


def _rename_exchange(left: Path, right: Path) -> None:
    """Atomically exchange two directory entries (Linux ``renameat2``)."""
    libc = ctypes.CDLL(None, use_errno=True)
    try:
        renameat2 = libc.renameat2
    except AttributeError as exc:
        raise OSError(errno.ENOSYS, "renameat2 unavailable") from exc
    renameat2.argtypes = [
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_uint,
    ]
    renameat2.restype = ctypes.c_int
    result = renameat2(
        _AT_FDCWD,
        os.fsencode(left),
        _AT_FDCWD,
        os.fsencode(right),
        _RENAME_EXCHANGE,
    )
    if result != 0:
        err = ctypes.get_errno()
        raise OSError(err, os.strerror(err), str(left), None, str(right))


def _relocate_venv_sync(venv: Path, old_prefix: Path, new_prefix: Path) -> None:
    """Rewrite console-script/shebang paths after moving a venv directory.

    A same-version reinstall builds its venv in the transient staging dir;
    moving it to the canonical path must rewrite the absolute interpreter
    paths in ``venv/bin/*`` and ``pyvenv.cfg`` or systemd ExecStart fails with
    ``203/EXEC`` (the old shebang points at the vanished staging dir).
    """
    old = os.fsencode(str(old_prefix))
    new = os.fsencode(str(new_prefix))
    if old == new:
        return
    candidates: list[Path] = []
    bin_dir = venv / "bin"
    if bin_dir.is_dir():
        candidates.extend(
            path for path in bin_dir.iterdir() if path.is_file() and not path.is_symlink()
        )
    cfg = venv / "pyvenv.cfg"
    if cfg.is_file():
        candidates.append(cfg)
    for path in candidates:
        try:
            payload = path.read_bytes()
        except OSError:
            continue
        if old in payload:
            path.write_bytes(payload.replace(old, new))


def _swap_canonical_release_sync(canonical: Path, staged: Path, backup: Path) -> None:
    """Swap ``staged`` into ``canonical``, preserving old canonical at ``backup``.

    The primary path is an atomic ``RENAME_EXCHANGE`` so a ``current`` symlink
    pointing at ``canonical`` never dangles; the old tree is then moved aside
    to ``backup`` (same filesystem).
    """
    _relocate_venv_sync(staged / "venv", staged, canonical)
    if backup.exists():
        shutil.rmtree(backup)
    try:
        _rename_exchange(canonical, staged)
    except OSError as exc:
        if exc.errno not in (errno.ENOSYS, errno.EINVAL, errno.ENOTSUP):
            raise
        canonical.rename(backup)
        staged.rename(canonical)
        _fsync_dir(canonical.parent)
        return
    staged.rename(backup)
    _fsync_dir(canonical.parent)


def _write_state_sync(path: Path, data: Mapping[str, Any]) -> None:
    """Atomically write the upgrade state file (tmp + replace + fsyncs)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    payload = (json.dumps(dict(data), indent=2, sort_keys=True) + "\n").encode("utf-8")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        view = memoryview(payload)
        while view:
            written = os.write(fd, view)
            if written <= 0:
                raise OSError("short write while writing upgrade state")
            view = view[written:]
        if os.fstat(fd).st_size != len(payload):
            raise OSError("incomplete upgrade state write")
        os.fsync(fd)
    finally:
        os.close(fd)
    tmp.replace(path)
    _fsync_dir(path.parent)


class _StageAbortedError(Exception):
    """Internal: a stage already recorded its failure and stopped the pipeline."""


def _installed_jetson_stats_version() -> str | None:
    """Version of ``jetson-stats`` installed in the running agent venv."""
    try:
        return importlib.metadata.version(JETSON_STATS_PACKAGE)
    except importlib.metadata.PackageNotFoundError:
        return None


RestartTrigger = Callable[[], None]


def _exit_for_restart() -> None:
    """Terminate self non-zero so systemd restarts into the new ``current``.

    No systemctl/polkit round-trip: the agent runs in the unit's own cgroup,
    so a restart client can be killed by systemd's stop job mid-request.
    ``os._exit(1)`` satisfies ``Restart=on-failure`` deterministically.
    """
    LOGGER.info("exiting for systemd restart")
    for handler in logging.getLogger("jolt_agent").handlers:
        with contextlib.suppress(Exception):
            handler.flush()
    os._exit(1)


def _manifest_version(release_dir: Path) -> str | None:
    """The ``version`` recorded in a release's manifest; None when unreadable."""
    try:
        data = json.loads((release_dir / MANIFEST_FILENAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    version = data.get("version") if isinstance(data, dict) else None
    return str(version) if isinstance(version, str) else None


# --------------------------------------------------------------------------
# UpgradeManager
# --------------------------------------------------------------------------


class UpgradeManager:
    """Staged self-upgrade orchestration behind injectable seams.

    One responsibility: drive the release through download → verify → unpack
    → venv → selfcheck → atomic swap → restart, keep the state file honest
    across the restart, and — in the *new* process — verify or roll back.
    HTTP concerns live in the handlers at the bottom of this module.
    """

    def __init__(
        self,
        state_dir: Path,
        *,
        releases_root: Path = RELEASES_ROOT,
        executor: Executor | None = None,
        downloader: ReleaseDownloader | None = None,
        version_provider: VersionProvider | None = None,
        boot_verifier: BootVerifier | None = None,
        selfcheck: SelfCheckFn | None = None,
        verify_budget: float = VERIFY_BUDGET_SECONDS,
    ) -> None:
        self._state_dir = Path(state_dir)
        self._root = Path(releases_root)
        self._releases_dir = self._root / RELEASES_DIR
        self._current_link = self._root / CURRENT_LINK
        self._staging_dir = self._state_dir / STAGING_DIR
        self._state_path = self._state_dir / UPGRADE_STATE_FILENAME
        self._executor: Executor = executor if executor is not None else SubprocessExecutor()
        restart = getattr(self._executor, "request_restart", None)
        self._restart: RestartTrigger = (
            cast("RestartTrigger", restart) if callable(restart) else _exit_for_restart
        )
        self._downloader: ReleaseDownloader = (
            downloader if downloader is not None else AiohttpDownloader()
        )
        self._version: VersionProvider = (
            version_provider if version_provider is not None else (lambda: __version__)
        )
        self._boot_verify: BootVerifier = (
            boot_verifier if boot_verifier is not None else self._default_boot_verify
        )
        self._selfcheck: SelfCheckFn = (
            selfcheck if selfcheck is not None else self._default_selfcheck
        )
        self._verify_budget = verify_budget
        self._active = False
        self._tasks: set[asyncio.Task[None]] = set()
        self._progress: dict[str, Any] = _idle_progress()
        self.idempotency = IdempotencyCache()

    # -- surface -------------------------------------------------------------

    @property
    def busy(self) -> bool:
        """True while a staging run is active (drives the 503 gate)."""
        return self._active

    def progress(self) -> dict[str, Any]:
        """A copy of the live progress payload (503 gate + status route)."""
        return dict(self._progress)

    def start(self, version: str, url: str, sha256: str) -> asyncio.Task[None] | None:
        """Begin a staged upgrade in the background; None when one is running.

        The boolean-free shape keeps the 409 decision synchronous in the
        request handler (single event loop — no check-then-act race).
        """
        if self._active:
            return None
        self._active = True
        task = asyncio.create_task(self._run_guarded(version, url, sha256))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    async def status(self) -> dict[str, Any]:
        """Current upgrade status: live progress, else the state-file result."""
        if self._active:
            return self.progress()
        state = await asyncio.to_thread(self._read_state)
        return _state_file_status(state)

    # -- staging pipeline (old process) ---------------------------------------

    async def _run_guarded(self, version: str, url: str, sha256: str) -> None:
        try:
            await self._stage_upgrade(version, url, sha256)
        except asyncio.CancelledError:
            raise
        except _StageAbortedError:
            pass  # the failing stage already recorded the failure + cleanup
        except Exception:
            LOGGER.exception("upgrade crashed")
            await self._fail(
                "internal_error", "upgrade execution crashed", retryable=True, version=version
            )
        finally:
            self._active = False

    async def _stage_upgrade(self, version: str, url: str, sha256: str) -> None:
        self._set_stage("downloading", version=version, detail=url)
        try:
            await asyncio.to_thread(self._staging_dir.mkdir, parents=True, exist_ok=True)
        except OSError as exc:
            await self._fail(
                "staging_unwritable",
                f"cannot create staging directory {self._staging_dir}: {exc}",
                retryable=False,
                version=version,
            )
            return
        tarball = self._staging_dir / f"{version}.tar.gz"
        # Wrap the WHOLE staging lifecycle (download through verification):
        # every failure path — including download/sha/space aborts — removes
        # the staged tarball.
        try:
            await asyncio.to_thread(tarball.unlink, missing_ok=True)
            # Fail fast on a full disk: mid-venv-build is the worst place to
            # learn about ENOSPC — the typed error names the fix instead.
            free = await asyncio.to_thread(shutil.disk_usage, self._staging_dir)
            if free.free < MIN_STAGE_FREE_BYTES:
                await self._fail(
                    "insufficient_space",
                    f"only {free.free // (1024 * 1024)} MiB free on the state volume — "
                    f"{MIN_STAGE_FREE_BYTES // (1024 * 1024)} MiB needed to stage "
                    "the release; free space and retry",
                    retryable=True,
                )
                return
            try:
                await self._downloader.download(url, tarball)
            except UpgradeError as exc:
                await self._fail(exc.code, exc.message, retryable=exc.retryable)
                return
            except Exception as exc:
                LOGGER.exception("release download failed")
                await self._fail(
                    "download_failed",
                    f"release download failed: {type(exc).__name__}: {exc}",
                    retryable=True,
                )
                return

            self._set_stage("verifying", version=version, detail="re-checking sha256 agent-side")
            actual = await asyncio.to_thread(_sha256_file, tarball)
            if not hmac.compare_digest(actual, sha256):
                await self._fail(
                    "sha256_mismatch",
                    f"release sha256 mismatch (expected {sha256[:12]}…, got {actual[:12]}…)",
                    retryable=True,
                )
                return

            release_dir = await self._unpack_and_check(
                tarball, self._releases_dir / version, version
            )
            # The tarball is no longer needed after extraction: remove it
            # BEFORE the build/restart (the restart kills this process, so a
            # finally-only unlink could leak on the success path).
            await asyncio.to_thread(tarball.unlink, missing_ok=True)
            await self._build_venv(release_dir)
            await self._run_selfcheck(release_dir)
            # Restart issued (or rejected + restored): the state file written
            # inside is the new process's handshake contract.
            await self._swap_and_restart(release_dir, version)
        finally:
            await asyncio.to_thread(tarball.unlink, missing_ok=True)

    def _points_to_current(self, path: Path) -> bool:
        """True when the ``current`` symlink resolves to ``path``."""
        current = _readlink_target(self._current_link)
        return current is not None and _same_path(current, path)

    def _safe_release_dir(self, release_dir: Path) -> Path:
        """Never target the live ``current`` directory when staging/unpacking.

        A same-version reinstall unpacks into a transient sibling directory;
        :meth:`_swap_and_restart` atomically swaps it into the canonical
        ``releases/<version>`` path after checks.
        """
        if not self._points_to_current(release_dir):
            return release_dir
        return release_dir.with_name(f".{release_dir.name}.staging-{uuid.uuid4().hex[:8]}")

    def _sweep_staging(self) -> None:
        """Remove stale staging tarballs left by an interrupted upgrade."""
        try:
            entries = list(self._staging_dir.glob("*.tar.gz"))
        except OSError:
            return
        for entry in entries:
            try:
                if entry.is_file() or entry.is_symlink():
                    entry.unlink()
            except OSError:
                continue

    async def _unpack_and_check(self, tarball: Path, release_dir: Path, version: str) -> Path:
        release_dir = self._safe_release_dir(release_dir)
        self._set_stage("unpacking", version=version, detail=str(release_dir))
        if release_dir.exists():
            await asyncio.to_thread(shutil.rmtree, release_dir)
        try:
            await asyncio.to_thread(extract_tarball, tarball, release_dir)
        except UpgradeError as exc:
            await self._fail(exc.code, exc.message, release_dir=release_dir)
            raise _StageAbortedError from exc

        manifest_path = release_dir / MANIFEST_FILENAME
        if not manifest_path.is_file():
            await self._fail(
                "manifest_missing", "release tarball has no manifest.json", release_dir=release_dir
            )
            raise _StageAbortedError
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            manifest = None
        if not isinstance(manifest, dict) or manifest.get("version") != version:
            recorded = manifest.get("version") if isinstance(manifest, dict) else None
            await self._fail(
                "manifest_version_mismatch",
                f"manifest version {recorded!r} != requested {version!r}",
                release_dir=release_dir,
            )
            raise _StageAbortedError
        digest = await asyncio.to_thread(code_digest, release_dir)
        if manifest.get("sha256") != digest:
            await self._fail(
                "manifest_sha_mismatch",
                "release code digest does not match its manifest",
                release_dir=release_dir,
            )
            raise _StageAbortedError
        return release_dir

    async def _build_venv(self, release_dir: Path) -> None:
        self._set_stage("building_venv", detail="offline venv from wheelhouse")
        venv_python = release_dir / "venv" / "bin" / "python"
        create = await self._executor.run(
            [PYTHON_BIN, "-m", "venv", str(release_dir / "venv")], timeout=VENV_CREATE_TIMEOUT
        )
        if create.returncode != 0:
            await self._fail(
                "venv_create_failed", _exec_detail(create, "venv create"), release_dir=release_dir
            )
            raise _StageAbortedError
        install = await self._executor.run(
            [
                str(venv_python),
                "-m",
                "pip",
                "install",
                "--no-index",
                "--find-links",
                str(release_dir / WHEELHOUSE_DIR),
                RELEASE_PACKAGE,
            ],
            timeout=VENV_BUILD_TIMEOUT,
        )
        if install.returncode != 0:
            await self._fail(
                "venv_build_failed",
                _exec_detail(install, "offline pip install"),
                release_dir=release_dir,
            )
            raise _StageAbortedError
        # The wheelhouse seeds jetson-stats as a jolt-agent dependency so
        # older upgrade code still builds a jtop-capable venv. Align to the
        # exact version already paired with this host's jtop.service: a venv
        # without it silently falls back to the Spark/proc provider on Jetson
        # (all jtop sections/controls disappear), and a minor mismatch is
        # fatal in jtop.start().
        jtop_version = await asyncio.to_thread(_installed_jetson_stats_version)
        jtop_spec = (
            f"{JETSON_STATS_PACKAGE}=={jtop_version}"
            if jtop_version is not None
            else f"{JETSON_STATS_PACKAGE}>={JETSON_STATS_FLOOR}"
        )
        install_jtop = await self._executor.run(
            [str(venv_python), "-m", "pip", "install", jtop_spec],
            timeout=VENV_BUILD_TIMEOUT,
        )
        if install_jtop.returncode != 0:
            await self._fail(
                "venv_build_failed",
                _exec_detail(install_jtop, "jetson-stats install"),
                release_dir=release_dir,
            )
            raise _StageAbortedError

    async def _run_selfcheck(self, release_dir: Path) -> None:
        self._set_stage("selfchecking", detail="identity smoke inside the release venv")
        healthy = await self._selfcheck(release_dir)
        if not healthy:
            await self._fail(
                "selfcheck_failed", "release selfcheck did not pass", release_dir=release_dir
            )
            raise _StageAbortedError

    async def _swap_and_restart(self, release_dir: Path, version: str) -> None:
        """Flip ``current``, prune, write the handshake state, restart.

        Production: this process dies at the restart — the state file written
        pre-flip is the new process's handshake contract. If the restart is
        rejected (polkit/policy), the symlink/swap is restored and the failure
        recorded; the previous release keeps serving.
        """
        self._set_stage("swapping", version=version, detail="atomic current flip")
        canonical_dir = self._releases_dir / version
        same_version_swap = release_dir != canonical_dir
        backup_path: Path | None = None
        if same_version_swap:
            # Same-version reinstall staged into a transient sibling: preserve
            # the old canonical tree as ``previous`` and atomically exchange
            # the new tree into ``releases/<version>`` so ``current`` keeps
            # pointing at the canonical layout without ever dangling.
            previous_path = _readlink_target(self._current_link)
            previous_version = (
                _manifest_version(previous_path) if previous_path is not None else None
            )
            backup_path = canonical_dir.with_name(
                f"{canonical_dir.name}.prev-{uuid.uuid4().hex[:8]}"
            )
            target_path = canonical_dir
            state_previous_path: Path | None = backup_path
        else:
            previous_path = _readlink_target(self._current_link)
            previous_version = (
                _manifest_version(previous_path) if previous_path is not None else None
            )
            backup_path = None
            target_path = release_dir
            state_previous_path = previous_path

        state: dict[str, Any] = {
            "phase": PHASE_PENDING,
            "target": {"version": version, "path": str(target_path)},
            "previous": {
                "path": str(state_previous_path) if state_previous_path is not None else None,
                "version": previous_version,
            },
            "started": now_iso(),
            "reason": None,
        }
        await asyncio.to_thread(_write_state_sync, self._state_path, state)
        if same_version_swap and backup_path is not None:
            await asyncio.to_thread(
                _swap_canonical_release_sync, canonical_dir, release_dir, backup_path
            )
            if not self._points_to_current(canonical_dir):
                await asyncio.to_thread(atomic_flip, self._current_link, canonical_dir)
            await self._prune(protect={canonical_dir, backup_path})
        else:
            await asyncio.to_thread(atomic_flip, self._current_link, release_dir)
            await self._prune(protect={release_dir, previous_path})

        self._set_stage("restarting", version=version, detail="exiting for systemd restart")
        LOGGER.info(
            "upgrade staged; requesting restart",
            extra={"version": version, "previous": previous_version},
        )
        try:
            self._restart()
        except Exception as exc:
            detail = f"{type(exc).__name__}: {exc}"
            if same_version_swap and backup_path is not None:
                await asyncio.to_thread(
                    _swap_canonical_release_sync, canonical_dir, backup_path, release_dir
                )
                await self._fail(
                    "restart_failed",
                    f"restart rejected: {detail}",
                    version=version,
                    release_dir=release_dir,
                )
            else:
                if previous_path is not None and previous_path.is_dir():
                    await asyncio.to_thread(atomic_flip, self._current_link, previous_path)
                await self._fail("restart_failed", f"restart rejected: {detail}", version=version)
            return

    async def _prune(self, protect: set[Path | None]) -> None:
        """Keep the last 2 releases: protected targets stay, everything else goes."""

        def _prune_sync() -> list[str]:
            removed: list[str] = []
            try:
                entries = sorted(self._releases_dir.iterdir())
            except OSError:
                return removed
            for entry in entries:
                if not entry.is_dir() or entry.is_symlink():
                    continue
                if any(protected is not None and protected == entry for protected in protect):
                    continue
                shutil.rmtree(entry, ignore_errors=True)
                removed.append(entry.name)
            return removed

        removed = await asyncio.to_thread(_prune_sync)
        if removed:
            LOGGER.info("pruned old releases", extra={"removed": removed})

    # -- post-start handshake (new process) ------------------------------------

    async def boot_handshake(self) -> str | None:
        """Verify-or-rollback hook run at app startup (app.py wires it).

        ``pending`` ⇒ verify within :data:`VERIFY_BUDGET_SECONDS`; success
        marks ``ok``, failure/timeout rolls back. ``rolling_back`` self-heals
        a rollback interrupted by powerloss. Any other phase (or no state
        file) is a normal boot. Never raises — a handshake bug must not stop
        the agent from serving.

        Returns the terminal phase of this boot — ``ok``,
        ``rollback_complete``, or ``failed`` — so the app can act on a
        post-upgrade boot (the identity notice is armed
        for the first stream that connects), or ``None`` on a normal boot
        or a rollback that bounces into another restart (the NEXT boot
        completes it).
        """
        try:
            await asyncio.to_thread(self._sweep_staging)
            state = await asyncio.to_thread(self._read_state)
            phase = state.get("phase")
            if phase == PHASE_PENDING:
                try:
                    await asyncio.wait_for(self._boot_verify(state), timeout=self._verify_budget)
                except (TimeoutError, asyncio.TimeoutError):  # distinct classes on py3.10
                    return await self._complete_rollback(state, "verify_timeout")
                except UpgradeError as exc:
                    return await self._complete_rollback(state, exc.message)
                except Exception:
                    LOGGER.exception("boot verification crashed")
                    return await self._complete_rollback(state, "verify_error")
                await asyncio.to_thread(
                    _write_state_sync,
                    self._state_path,
                    {**state, "phase": PHASE_OK, "verified_at": now_iso()},
                )
                LOGGER.info("upgrade verified after restart", extra={"phase": PHASE_OK})
                return PHASE_OK
            if phase == PHASE_ROLLING_BACK:
                return await self._complete_rollback(
                    state, str(state.get("reason") or "rollback_resume")
                )
        except Exception:
            LOGGER.exception("upgrade boot handshake failed")
        return None

    async def _default_boot_verify(self, state: dict[str, Any]) -> None:
        """Version match + release directory present (the in-process probe)."""
        raw_target = state.get("target")
        target: dict[str, Any] = raw_target if isinstance(raw_target, dict) else {}
        version = str(target.get("version") or "")
        path_text = str(target.get("path") or "")
        running = self._version()
        if running != version:
            raise UpgradeError(
                500, "verify_version_mismatch", f"running {running}, target {version}"
            )
        if not path_text or not Path(path_text).is_dir():
            raise UpgradeError(
                500, "verify_release_missing", f"release directory {path_text!r} missing"
            )

    async def _complete_rollback(self, state: dict[str, Any], reason: str) -> str | None:
        """Flip back to the previous release and (re)start — self-healing.

        Sequence: validate the previous release directory, record
        ``rolling_back`` (powerloss-safe), restore the symlink, then either
        mark ``rollback_complete`` (already running the previous release) or
        issue one bounded restart — the next boot lands on ``rolling_back``
        and completes the mark. With no valid previous release there is
        nothing to roll back to: record ``failed`` (never a restart loop).
        Returns the terminal phase written (see :meth:`boot_handshake`), or
        ``None`` when the rollback bounces into another restart.
        """
        raw_previous = state.get("previous")
        previous: dict[str, Any] = raw_previous if isinstance(raw_previous, dict) else {}
        previous_path = previous.get("path")
        previous_version = previous.get("version")
        LOGGER.warning("rolling back upgrade", extra={"reason": reason, "previous": previous_path})

        target: Path | None = None
        if isinstance(previous_path, str) and previous_path:
            candidate = Path(previous_path)
            if candidate.is_dir():
                target = candidate
        if target is None:
            await asyncio.to_thread(
                _write_state_sync,
                self._state_path,
                {
                    **state,
                    "phase": PHASE_FAILED,
                    "error": {"code": "rollback_impossible", "message": reason},
                },
            )
            return PHASE_FAILED

        await asyncio.to_thread(
            _write_state_sync,
            self._state_path,
            {**state, "phase": PHASE_ROLLING_BACK, "reason": reason},
        )
        current = _readlink_target(self._current_link)
        already_previous = current is not None and _same_path(current, target)
        flipped = False
        if not already_previous:
            await asyncio.to_thread(atomic_flip, self._current_link, target)
            flipped = True

        running = self._version()
        if isinstance(previous_version, str):
            needs_restart = flipped or running != previous_version
        else:
            # Unknown previous version (missing/unreadable manifest): a
            # version string can never prove completion. If current already
            # resolved to the previous tree this boot is already the
            # rolled-back boot — mark complete; otherwise restart once and
            # let the next boot complete it.
            needs_restart = flipped
        if not needs_restart:
            await asyncio.to_thread(
                _write_state_sync,
                self._state_path,
                {**state, "phase": PHASE_ROLLBACK_COMPLETE, "reason": reason},
            )
            LOGGER.info("rollback complete; previous release restored", extra={"reason": reason})
            return PHASE_ROLLBACK_COMPLETE

        raw_attempts = state.get("rollback_attempts", 0)
        try:
            attempts = int(raw_attempts) if isinstance(raw_attempts, (int, str)) else 0
        except ValueError:
            attempts = 0
        if attempts >= ROLLBACK_MAX_ATTEMPTS:
            await asyncio.to_thread(
                _write_state_sync,
                self._state_path,
                {
                    **state,
                    "phase": PHASE_FAILED,
                    "error": {
                        "code": "rollback_retry_limit",
                        "message": f"rollback still pending after {attempts} restarts: {reason}",
                    },
                },
            )
            LOGGER.error(
                "rollback retry limit reached — failing closed",
                extra={"attempts": attempts, "reason": reason},
            )
            return PHASE_FAILED
        await asyncio.to_thread(
            _write_state_sync,
            self._state_path,
            {
                **state,
                "phase": PHASE_ROLLING_BACK,
                "reason": reason,
                "rollback_attempts": attempts + 1,
            },
        )
        LOGGER.info("rollback restart requested", extra={"reason": reason})
        try:
            self._restart()
        except Exception as exc:
            LOGGER.error(
                "rollback restart failed — manual intervention may be required",
                extra={"error": str(exc)[:200]},
            )
        # State stays ``rolling_back``: the next boot completes it.
        return None

    # -- failure bookkeeping ----------------------------------------------------

    async def _fail(
        self,
        code: str,
        message: str,
        *,
        retryable: bool = False,
        version: str | None = None,
        release_dir: Path | None = None,
    ) -> None:
        self._set_stage("failed", version=version, error=f"{code}: {message}", detail=code)
        await asyncio.to_thread(
            _write_state_sync,
            self._state_path,
            {
                "phase": PHASE_FAILED,
                "error": {"code": code, "message": message},
                "finished": now_iso(),
            },
        )
        LOGGER.warning(
            "upgrade failed", extra={"code": code, "error": message, "retryable": retryable}
        )
        if release_dir is not None:
            await self._cleanup_release(release_dir)

    async def _cleanup_release(self, release_dir: Path) -> None:
        """Remove a staged release — never the one ``current`` points at."""
        current = _readlink_target(self._current_link)
        if current is not None and current == release_dir:
            return

        def _remove() -> None:
            if release_dir.is_dir():
                shutil.rmtree(release_dir, ignore_errors=True)

        await asyncio.to_thread(_remove)

    async def _default_selfcheck(self, release_dir: Path) -> bool:
        """Run the selfcheck script with the release venv's interpreter."""
        result = await self._executor.run(
            [str(release_dir / "venv" / "bin" / "python"), "-c", SELFCHECK_SOURCE],
            timeout=SELF_CHECK_TIMEOUT,
        )
        return result.returncode == 0

    # -- state + progress plumbing ------------------------------------------------

    def _read_state(self) -> dict[str, Any]:
        try:
            data = json.loads(self._state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def _set_stage(self, stage: str, **fields: object) -> None:
        previous = self._progress
        started = now_iso() if previous.get("state") == "idle" else previous.get("started")
        progress = _idle_progress()
        progress.update(
            {
                "state": stage,
                "version": fields.get("version"),
                "detail": fields.get("detail"),
                "error": fields.get("error"),
                "started": started,
                "updated": now_iso(),
            }
        )
        self._progress = progress
        LOGGER.info(
            "upgrade stage",
            extra={
                "stage": stage,
                "version": fields.get("version"),
                "detail": fields.get("detail"),
            },
        )


def _idle_progress() -> dict[str, Any]:
    return {
        "state": "idle",
        "version": None,
        "detail": None,
        "result": None,
        "error": None,
        "started": None,
        "updated": None,
    }


def _exec_detail(result: ExecResult, what: str) -> str:
    detail = (result.stderr or result.stdout or "").strip()
    return (
        f"{what} failed: {detail[:200]}" if detail else f"{what} failed (exit {result.returncode})"
    )


def _state_file_status(state: Mapping[str, Any]) -> dict[str, Any]:
    """Map the persisted state file onto the status payload (post-restart views)."""
    progress = _idle_progress()
    phase = state.get("phase")
    raw_target = state.get("target")
    target: dict[str, Any] = raw_target if isinstance(raw_target, dict) else {}
    version = target.get("version")
    if phase == PHASE_PENDING:
        progress["state"] = "upgrading"
        progress["detail"] = "awaiting post-restart verification"
        progress["version"] = version
    elif phase == PHASE_OK:
        progress["result"] = "ok"
        progress["version"] = version
        progress["updated"] = state.get("verified_at")
    elif phase == PHASE_ROLLING_BACK:
        progress["state"] = "rolling_back"
        progress["error"] = state.get("reason")
    elif phase == PHASE_ROLLBACK_COMPLETE:
        progress["result"] = "rolled_back"
        progress["error"] = state.get("reason")
    elif phase == PHASE_FAILED:
        progress["result"] = "failed"
        error = state.get("error")
        if isinstance(error, dict):
            progress["error"] = f"{error.get('code')}: {error.get('message')}"
        elif isinstance(error, str):
            progress["error"] = error
    return progress


# --------------------------------------------------------------------------
# HTTP layer (mirrors the control.py envelope; no import cycle with app)
# --------------------------------------------------------------------------

KEY_UPGRADE = web.AppKey("jolt_upgrade", UpgradeManager)


def _validate_upgrade_request(body: Mapping[str, Any]) -> str | None:
    """Field validation; returns the problem message or None when valid."""
    version = body.get("version")
    url = body.get("url")
    sha256 = body.get("sha256")
    if not isinstance(version, str) or not VERSION_RE.fullmatch(version) or ".." in version:
        return "'version' must be a safe version string (e.g. '1.2.3')"
    if not isinstance(url, str) or not (url.startswith("http://") or url.startswith("https://")):
        return "'url' must be an http(s) URL"
    if not isinstance(sha256, str) or not SHA256_RE.fullmatch(sha256.lower()):
        return "'sha256' must be 64 hexadecimal characters"
    return None


async def handle_upgrade_start(request: web.Request) -> web.Response:
    """``POST /api/v1/upgrade`` — accept a staged upgrade (202, idempotent)."""
    manager = request.app[KEY_UPGRADE]
    body: dict[str, Any] = {}
    if request.can_read_body:
        try:
            parsed = await request.json()
        except ValueError:
            return problem_response(400, "bad_request", "request body must be valid JSON")
        if not isinstance(parsed, dict):
            return problem_response(400, "bad_request", "request body must be a JSON object")
        body = parsed

    invalid = _validate_upgrade_request(body)
    if invalid is not None:
        return problem_response(400, "bad_request", invalid)
    version = str(body["version"])
    url = str(body["url"])
    sha256 = str(body["sha256"]).lower()

    request_id = request.headers.get(REQUEST_ID_HEADER)
    if request_id is not None:
        entry = manager.idempotency.lookup(UPGRADE_DEDUPE_KEY, request_id)
        if entry is not None:
            if entry.phase == "running":
                return problem_response(
                    409, "state_conflict", "duplicate request already in flight", retryable=True
                )
            LOGGER.info(
                "upgrade replayed",
                extra={"request_id": request_id, "version": entry.payload.get("version")},
            )
            return web.json_response(entry.payload, status=entry.status)
        manager.idempotency.begin(UPGRADE_DEDUPE_KEY, request_id)

    task = manager.start(version, url, sha256)
    if task is None:
        if request_id is not None:
            manager.idempotency.discard(UPGRADE_DEDUPE_KEY, request_id)
        return problem_response(
            409, "state_conflict", "upgrade already in progress", retryable=True
        )

    ack: dict[str, Any] = {
        "accepted": True,
        "version": version,
        "request_id": request_id,
        "state": "upgrading",
    }
    if request_id is not None:
        manager.idempotency.complete(UPGRADE_DEDUPE_KEY, request_id, 202, ack)
    LOGGER.info("upgrade accepted", extra={"version": version, "request_id": request_id})
    return web.json_response(ack, status=202)


async def handle_upgrade_status(request: web.Request) -> web.Response:
    """``GET /api/v1/upgrade/status`` — progress while staging, result after."""
    manager = request.app[KEY_UPGRADE]
    return web.json_response(await manager.status())


def register_upgrade_routes(app: web.Application) -> None:
    """Attach the upgrade routes (called once from ``create_app``)."""
    app.router.add_post(UPGRADE_ROUTE, handle_upgrade_start)
    app.router.add_get(UPGRADE_STATUS_ROUTE, handle_upgrade_status)


@web.middleware
async def upgrade_gate_middleware(
    request: web.Request, handler: Callable[[web.Request], Awaitable[web.StreamResponse]]
) -> web.StreamResponse:
    """503 ``upgrading`` + progress on every other v1 route while staging."""
    manager: UpgradeManager | None = request.app.get(KEY_UPGRADE)
    if (
        manager is not None
        and manager.busy
        and request.path.startswith(f"{API_PREFIX}/")
        and request.path not in GATE_EXEMPT_PATHS
    ):
        body = {
            "code": "upgrading",
            "message": "agent upgrade in progress",
            "retryable": True,
            "progress": manager.progress(),
        }
        return web.Response(status=503, content_type=PROBLEM_CONTENT_TYPE, text=json.dumps(body))
    return await handler(request)


__all__ = [
    "AGENT_UNIT",
    "GATE_EXEMPT_PATHS",
    "KEY_UPGRADE",
    "PHASE_FAILED",
    "PHASE_OK",
    "PHASE_PENDING",
    "PHASE_ROLLBACK_COMPLETE",
    "PHASE_ROLLING_BACK",
    "RELEASES_ROOT",
    "SELFCHECK_SOURCE",
    "UPGRADE_ROUTE",
    "UPGRADE_STATE_FILENAME",
    "UPGRADE_STATUS_ROUTE",
    "VERIFY_BUDGET_SECONDS",
    "AiohttpDownloader",
    "BootVerifier",
    "ReleaseDownloader",
    "SelfCheckFn",
    "UpgradeError",
    "UpgradeManager",
    "VersionProvider",
    "atomic_flip",
    "code_digest",
    "extract_tarball",
    "handle_upgrade_start",
    "handle_upgrade_status",
    "register_upgrade_routes",
    "upgrade_gate_middleware",
]
