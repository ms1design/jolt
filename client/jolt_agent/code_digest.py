# SPDX-FileCopyrightText: 2026 Mieszko Syty
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# This file is part of jolt-agent, free software: you can redistribute
# it and/or modify it under the terms of the GNU Affero General Public
# License as published by the Free Software Foundation, either version 3
# of the License, or (at your option) any later version.

"""Release code-digest helpers shared by the agent and the CI packer."""

from __future__ import annotations

import hashlib
from pathlib import Path

MANIFEST_FILENAME = "manifest.json"


def sha256_file(path: Path) -> str:
    """Streaming sha256 of a file."""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def code_digest(root: Path) -> str:
    """The release code digest defined in the upgrade module docstring.

    sha256 over ``<relpath>\\n<file-sha256>\\n`` lines in sorted order for
    every file under ``root`` except the root ``manifest.json`` (nested
    manifests are covered). Release tooling and the agent compute it
    identically.
    """
    digest = hashlib.sha256()
    manifest = root / MANIFEST_FILENAME
    for path in sorted((p for p in root.rglob("*") if p.is_file()), key=lambda p: p.as_posix()):
        if path == manifest:
            continue
        rel = path.relative_to(root).as_posix()
        digest.update(rel.encode("utf-8"))
        digest.update(b"\n")
        digest.update(sha256_file(path).encode("ascii"))
        digest.update(b"\n")
    return digest.hexdigest()


__all__ = ["code_digest", "sha256_file"]
