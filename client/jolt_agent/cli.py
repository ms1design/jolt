# SPDX-FileCopyrightText: 2026 Mieszko Syty
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# This file is part of jolt-agent, free software: you can redistribute
# it and/or modify it under the terms of the GNU Affero General Public
# License as published by the Free Software Foundation, either version 3
# of the License, or (at your option) any later version.

"""CLI surface: ``serve``, ``token``, and ``doctor``.

argparse subcommands; a bare invocation defaults to ``serve`` so the
systemd ``ExecStart=jolt-agent`` unit works. stdout
carries only intentional output (the dev token, ``token --show/--rotate``,
``doctor`` reports); all logging is JSON on stderr.

Token rotation writes ``token`` + ``token.prev`` + ``token.rotating``
(epoch timestamp, all 0600) and keeps the old token valid for
:data:`GRACE_SECONDS`. The grace helpers (:func:`load_tokens`,
:func:`tokens_match_any`) live in :mod:`jolt_agent.auth` and are
re-exported here; the auth middleware adopts them so rotation
grace is live in a running process.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import socket
import sys
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any, cast

from jolt_agent import __version__
from jolt_agent.app import configure_logging, run_agent
from jolt_agent.auth import GRACE_SECONDS as GRACE_SECONDS
from jolt_agent.auth import (
    TOKEN_FILENAME,
    TOKEN_PREV_FILENAME,
    TOKEN_ROTATED_FILENAME,
    ensure_token_file,
    generate_token,
    load_token,
    read_token_file,
)
from jolt_agent.auth import load_tokens as load_tokens
from jolt_agent.auth import tokens_match_any as tokens_match_any
from jolt_agent.config import (
    DEFAULT_HOST,
    DEFAULT_INTERVAL,
    DEFAULT_PORT,
    AgentConfig,
    default_state_dir,
)
from jolt_agent.device_id import resolve_device_id
from jolt_agent.fsatomic import atomic_write_text
from jolt_agent.mdns import MdnsAdvertiser, avahi_binary_present, read_board_name
from jolt_agent.services.metrics import MetricsScraper
from jolt_agent.services.probe import ServicesProber, parse_custom_probe

LOGGER = logging.getLogger("jolt_agent.cli")

_TOKEN_FILE_MODE = 0o600


def build_parser() -> argparse.ArgumentParser:
    """The jolt-agent CLI parser (serve + token + doctor subcommands)."""
    parser = argparse.ArgumentParser(
        prog="jolt-agent",
        description="On-device monitoring agent for NVIDIA Jetson / DGX Spark hosts.",
    )
    parser.add_argument("--version", action="version", version=__version__)
    # Top-level defaults so a bare ``jolt-agent`` (systemd ExecStart) can
    # serve without a subcommand.
    parser.set_defaults(
        command=None,
        host=DEFAULT_HOST,
        port=DEFAULT_PORT,
        interval=DEFAULT_INTERVAL,
        dev=False,
        state_dir=None,
        services_interval=None,
        services_probe=None,
        include_processes=False,
    )
    sub = parser.add_subparsers(dest="command")

    serve = sub.add_parser("serve", help="run the agent (default when no subcommand is given)")
    serve.add_argument("--host", default=DEFAULT_HOST, help="bind address (default all interfaces)")
    serve.add_argument("--port", type=int, default=DEFAULT_PORT)
    serve.add_argument("--interval", type=float, default=DEFAULT_INTERVAL)
    serve.add_argument("--dev", action="store_true", help="dev mode: print the token on start")
    serve.add_argument("--state-dir", type=Path, default=None)
    serve.add_argument(
        "--include-processes",
        action="store_true",
        help="include the jtop process table in cpu.processes (opt-in; legacy compat)",
    )
    # The inference probe engine's tunables ride the SAME
    # ``ServicesProber.apply_options`` path the HA options flow drives —
    # one implementation, no second semantics.
    serve.add_argument(
        "--services-interval",
        type=float,
        default=None,
        metavar="SECONDS",
        help="inference scan interval (engine clamps the value)",
    )
    serve.add_argument(
        "--services-probe",
        action="append",
        default=None,
        metavar="NAME:PORT[:PATH]",
        help="extra inference server to probe (repeatable; default path /v1/models)",
    )

    token = sub.add_parser("token", help="inspect or rotate the bearer token")
    mode = token.add_mutually_exclusive_group(required=True)
    mode.add_argument("--show", action="store_true", help="print the current token")
    mode.add_argument(
        "--rotate",
        action="store_true",
        help="issue a new token; the old one stays valid for 10 minutes",
    )
    token.add_argument("--state-dir", type=Path, default=None)

    doctor = sub.add_parser(
        "doctor", help="print the on-device diagnostics surface (deploy post-check)"
    )
    doctor.add_argument("--state-dir", type=Path, default=None)
    return parser


def _state_dir(args: argparse.Namespace) -> Path:
    override = cast("Path | None", args.state_dir)
    return override if override is not None else default_state_dir()


# ---------------------------------------------------------------- token lifecycle


def _write_state_file(path: Path, value: str) -> None:
    atomic_write_text(path, value + "\n", mode=_TOKEN_FILE_MODE, encoding="ascii")


def rotate_token(state_dir: Path) -> tuple[str, str]:
    """Issue a fresh token; return ``(old, new)``.

    The previous token moves to ``token.prev`` next to a ``token.rotating``
    epoch timestamp (0600), so :func:`load_tokens` can honor the grace
    window. With no existing valid token there is nothing to grace: any
    stale ``token.prev`` is pruned so a retired token is not re-admitted, and
    when that prune fails the ``token.rotating`` stamp is left untouched so
    the surviving stale ``token.prev`` is not re-graced.
    """
    state_dir.mkdir(parents=True, exist_ok=True)
    token_path = state_dir / TOKEN_FILENAME
    prev_path = state_dir / TOKEN_PREV_FILENAME
    old = read_token_file(token_path) or ""
    new = generate_token()
    write_stamp = True
    if old:
        _write_state_file(prev_path, old)
    else:
        if token_path.exists():
            LOGGER.warning(
                "token file was empty or corrupt; rotated to a fresh token",
                extra={"path": str(token_path)},
            )
        try:
            prev_path.unlink(missing_ok=True)
        except OSError:
            LOGGER.warning(
                "could not prune stale token.prev after corrupt-primary rotation",
                extra={"path": str(prev_path)},
            )
        write_stamp = not prev_path.exists()
    if write_stamp:
        _write_state_file(state_dir / TOKEN_ROTATED_FILENAME, f"{time.time():.3f}")
    _write_state_file(token_path, new)
    return old, new


# ---------------------------------------------------------------- commands


def _cmd_token(args: argparse.Namespace) -> int:
    state_dir = _state_dir(args)
    if cast("bool", args.rotate):
        old, new = rotate_token(state_dir)
        LOGGER.info(
            "token rotated", extra={"had_previous": bool(old), "grace_seconds": GRACE_SECONDS}
        )
        print(new)
        # The RUNNING agent's mDNS announcement still carries the old tk=
        # until its next restart (the advertiser cached the token at start);
        # grace-window auth covers the window, say so loud enough to act on.
        print(
            "note: restart the agent to refresh the mDNS tk= announcement "
            "(the old token stays valid through the grace window)",
            file=sys.stderr,
        )
    else:
        print(load_token(state_dir))
    return 0


def _cmd_doctor(args: argparse.Namespace) -> int:
    """``jolt-agent doctor`` — the out-of-process diagnostics surface.

    Prints the same facts the status payload's ``diagnostics`` block
    carries, plus the hard checks a deploy
    post-check needs: state dir, resolved device id, token file. Hard
    failures (missing state dir, missing token) exit 1; everything else
    (loose token mode — ``serve`` heals it on start, volatile device id,
    absent avahi) prints as a WARNING but exits 0: visible, never fatal.
    The mDNS line is informational only — the in-process health flag
    belongs to a running server; doctor reports the on-disk facts.
    """
    state_dir = _state_dir(args)
    failures = 0

    print(f"jolt-agent {__version__}")
    state_ok = state_dir.is_dir()
    print(f"state dir : {state_dir} — {'ok' if state_ok else 'MISSING'}")
    if not state_ok:
        failures += 1

    try:
        device = resolve_device_id(state_dir)
        warn = device.source == "volatile"
        print(
            f"device id : {device.value} [{device.source}]"
            + (" — WARNING: no stable source; identity changes across reboots" if warn else "")
        )
    except Exception as exc:  # the chain falls back by contract — doctor still reports
        print(f"device id : UNRESOLVED ({exc})")
        failures += 1

    token_path = state_dir / TOKEN_FILENAME
    if token_path.is_file():
        mode = token_path.stat().st_mode & 0o777
        if mode == _TOKEN_FILE_MODE:
            print(f"token     : present, mode {mode:04o} — ok")
        else:
            print(
                f"token     : present, mode {mode:04o} — WARNING: loose permissions"
                f" (serve heals to 0600 on start; now: chmod 600 {token_path})"
            )
    else:
        print("token     : MISSING — run `jolt-agent token --show` to generate one")
        failures += 1

    avahi_file = Path("/etc/avahi/services/jolt.service")
    print(
        "mdns      : informational — avahi binary "
        f"{'present' if avahi_binary_present() else 'absent'}; static service file "
        f"{'present' if avahi_file.is_file() else 'absent'} "
        "(agent zeroconf fallback covers absence)"
    )

    print("doctor: OK" if not failures else f"doctor: {failures} FAILURE(S)")
    return 1 if failures else 0


def _parse_probe_specs(specs: Sequence[str]) -> list[dict[str, Any]]:
    """Parse ``NAME:PORT[:PATH]`` CLI specs into ``apply_options`` probe entries.

    Raises ``ValueError`` on a malformed spec — the CLI contract fails loudly
    at startup instead of silently ignoring the operator's tuning. Port/path
    validation is the SAME shared validator the HTTP options path uses.
    """
    entries: list[dict[str, Any]] = []
    for spec in specs:
        name, _, rest = spec.partition(":")
        port_text, _, path = rest.partition(":")
        if not name or not port_text:
            raise ValueError(f"invalid --services-probe {spec!r} (want NAME:PORT[:PATH])")
        try:
            port = int(port_text)
        except ValueError:
            raise ValueError(f"invalid --services-probe {spec!r} (want NAME:PORT[:PATH])") from None
        entry: dict[str, Any] = {"name": name, "port": port}
        if path:
            entry["path"] = path
        try:
            parse_custom_probe(entry)
        except ValueError as err:
            raise ValueError(
                f"invalid --services-probe {spec!r} (want NAME:PORT[:PATH]): {err}"
            ) from err
        entries.append(entry)
    return entries


async def _start_advertiser(config: AgentConfig) -> MdnsAdvertiser | None:
    """Build and start the mDNS advertiser; None (and no mDNS) on any failure.

    Best-effort by contract: advertisement must never block or crash serve.
    """
    try:
        device = await asyncio.to_thread(resolve_device_id, config.state_dir)
        board = await asyncio.to_thread(read_board_name)
    except Exception:
        LOGGER.exception("device identity unreadable; mDNS disabled")
        return None
    # Discovery confirmation: the bearer token rides the announcement (tk=)
    # and is prefilled into the integration's confirm form.
    # Best-effort — an unreadable token merely drops the record; the
    # confirm form then asks for the token manually.
    try:
        token = await asyncio.to_thread(load_token, config.state_dir) or ""
    except Exception:
        LOGGER.warning("token unreadable — announcing without tk (manual pairing)")
        token = ""
    advertiser = MdnsAdvertiser(
        device_id=device.value,
        api_port=config.port,
        board=board,
        fw=__version__,
        hostname=socket.gethostname(),
        token=token,
    )
    await advertiser.start()
    return advertiser


async def _serve(args: argparse.Namespace) -> int:
    # The inference tunables ride the production options path
    # (one implementation — the HA options flow drives the same
    # ``apply_options``). Parsed FIRST: a malformed tunable fails before any
    # side effect (token file, mDNS advertisement).
    services_options: dict[str, Any] = {}
    if cast("float | None", args.services_interval) is not None:
        services_options["interval"] = cast("float", args.services_interval)
    probe_specs = cast("list[str] | None", args.services_probe)
    if probe_specs:
        services_options["probes"] = _parse_probe_specs(probe_specs)
    config = AgentConfig(
        host=cast("str", args.host),
        port=cast("int", args.port),
        interval=cast("float", args.interval),
        state_dir=_state_dir(args),
        include_processes=bool(getattr(args, "include_processes", False)),
    )
    # The inference probe engine is always-on in production — the app
    # lifecycle starts/stops it (auto_start), the finally below is the
    # belt-and-suspenders stop when run_agent never got that far. It receives
    # the state dir so applied CLI options persist (0600) and HA-pushed
    # options survive a restart.
    services = ServicesProber(auto_start=True, metrics=MetricsScraper(), state_dir=config.state_dir)
    if services_options:
        services.apply_options({"services": services_options})
    ensure_token_file(config.state_dir)
    advertiser: MdnsAdvertiser | None = None

    async def _start_mdns() -> None:
        nonlocal advertiser
        advertiser = await _start_advertiser(config)

    try:
        await run_agent(
            config,
            dev=cast("bool", args.dev),
            services=services,
            on_serving=_start_mdns,
        )
    finally:
        await services.stop()
        if advertiser is not None:
            await advertiser.stop()
    return 0


def main(argv: list[str] | None = None) -> int:
    """Run the jolt-agent CLI; returns the process exit code."""
    args = build_parser().parse_args(argv)
    configure_logging()
    if args.command == "token":
        return _cmd_token(args)
    if args.command == "doctor":
        return _cmd_doctor(args)
    # Bare ``jolt-agent`` (systemd ExecStart) and ``serve`` both run the agent.
    try:
        return asyncio.run(_serve(args))
    except KeyboardInterrupt:
        return 0
    except ValueError as exc:
        # Malformed CLI tunables: loud, at start — never a silent
        # ignore of the operator's options.
        LOGGER.error("invalid option", extra={"error": str(exc)})
        return 2
    except OSError as exc:
        LOGGER.error("serve failed", extra={"error": str(exc)})
        return 1
