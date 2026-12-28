# SPDX-FileCopyrightText: 2026 Mieszko Syty
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# This file is part of jolt-agent, free software: you can redistribute
# it and/or modify it under the terms of the GNU Affero General Public
# License as published by the Free Software Foundation, either version 3
# of the License, or (at your option) any later version.

"""Bearer-token handling: env / state-dir file, generation, constant-time compare,
and the rotation grace window (the auth middleware adopts these)."""

from __future__ import annotations

import hmac
import logging
import os
import secrets
import time
from pathlib import Path

from jolt_agent.fsatomic import atomic_write_text

LOGGER = logging.getLogger("jolt_agent.auth")

ENV_TOKEN = "JOLT_AGENT_TOKEN"
TOKEN_FILENAME = "token"
TOKEN_BYTES = 32

# Rotation grace: after ``jolt-agent token --rotate`` the previous
# token stays valid for GRACE_SECONDS so in-flight clients reauth without a 401 storm.
TOKEN_PREV_FILENAME = "token.prev"
TOKEN_ROTATED_FILENAME = "token.rotating"
GRACE_SECONDS = 600.0  # 10 min reauth grace after rotation

_TOKEN_FILE_MODE = 0o600


def generate_token() -> str:
    """Return a fresh 32-byte urlsafe bearer token."""
    return secrets.token_urlsafe(TOKEN_BYTES)


def read_token_file(path: Path) -> str | None:
    """Return the trimmed token in ``path``, or None when missing/empty/corrupt."""
    if not path.is_file():
        return None
    try:
        token = path.read_text(encoding="ascii").strip()
    except (OSError, UnicodeDecodeError):
        return None
    if not token or not token.isprintable():
        return None
    return token


def ensure_token_file(state_dir: Path) -> Path:
    """Create ``state_dir/token`` (0600) with a generated token if missing.

    An existing empty, whitespace-only, or corrupt file is treated as missing
    and atomically rewritten with a fresh token (0600). An existing valid file
    is re-chmodded to 0600 so a stray loose permission is healed on every
    start — and the heal is LOGGED(warn + diagnostic), never silent: a loose
    token file is an operator-visible fact, not an implementation detail.
    """
    state_dir.mkdir(parents=True, exist_ok=True)
    path = state_dir / TOKEN_FILENAME
    if read_token_file(path) is None:
        if path.exists():
            LOGGER.warning(
                "token file was empty or corrupt; regenerated",
                extra={"path": str(path)},
            )
        atomic_write_text(path, generate_token() + "\n", mode=_TOKEN_FILE_MODE, encoding="ascii")
    mode = path.stat().st_mode & 0o777
    if mode != _TOKEN_FILE_MODE:
        if mode & ~_TOKEN_FILE_MODE:  # loose bits (group/other) — warn, then heal
            LOGGER.warning(
                "token file had loose permissions; healed to 0600",
                extra={"path": str(path), "previous_mode": f"{mode:04o}"},
            )
        path.chmod(_TOKEN_FILE_MODE)
    return path


def load_token(state_dir: Path) -> str:
    """Resolve the bearer token.

    Priority: ``JOLT_AGENT_TOKEN`` env var first, then the ``token`` file
    in the state dir. If neither exists (or the file is empty/corrupt), a
    token is generated and persisted atomically (0600) so first start just
    works and an interrupted write self-heals.
    """
    from_env = os.environ.get(ENV_TOKEN, "").strip()
    if from_env:
        return from_env
    token = read_token_file(state_dir / TOKEN_FILENAME)
    if token:
        return token
    token = read_token_file(ensure_token_file(state_dir))
    if token is None:
        raise OSError("token file could not be read back after creation")
    return token


def tokens_match(presented: str, expected: str) -> bool:
    """Constant-time comparison of two bearer tokens."""
    return hmac.compare_digest(presented.encode("utf-8"), expected.encode("utf-8"))


def _rotated_at(state_dir: Path) -> float:
    """Epoch timestamp of the last rotation; 0.0 when missing/unreadable."""
    try:
        return float((state_dir / TOKEN_ROTATED_FILENAME).read_text(encoding="ascii").strip())
    except (OSError, ValueError):
        return 0.0


def load_tokens(state_dir: Path, *, now: float | None = None) -> list[str]:
    """All currently accepted bearer tokens: the primary plus the previous
    one while the rotation grace window (:data:`GRACE_SECONDS`) is open.

    An expired ``token.prev`` is pruned (self-clean). ``JOLT_AGENT_TOKEN``
    overrides both. ``now`` is injectable for tests.
    """
    from_env = os.environ.get(ENV_TOKEN, "").strip()
    if from_env:
        return [from_env]
    tokens = [load_token(state_dir)]
    prev_path = state_dir / TOKEN_PREV_FILENAME
    if not prev_path.is_file():
        return tokens
    elapsed = (time.time() if now is None else now) - _rotated_at(state_dir)
    if elapsed > GRACE_SECONDS:
        try:
            prev_path.unlink(missing_ok=True)
        except OSError:
            LOGGER.warning("could not prune expired token.prev", extra={"path": str(prev_path)})
        return tokens
    prev = read_token_file(prev_path)
    if prev and prev != tokens[0]:
        tokens.append(prev)
    return tokens


def tokens_match_any(presented: str, candidates: list[str]) -> bool:
    """True when ``presented`` matches any candidate (constant-time each)."""
    return any(tokens_match(presented, candidate) for candidate in candidates)
