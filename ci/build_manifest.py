#!/usr/bin/env python3
"""Release-manifest packer for the release workflow (.github/workflows/release.yml).

Contract — one ``sha256`` field means one thing in each manifest:

- **Embedded ``manifest.json`` (inside the tarball):** ``sha256`` is the
  **code digest** of the packed release tree — sha256 over, in sorted
  relative-path order, ``<relpath>\\n<file-sha256>\\n`` lines for every file
  except the root ``manifest.json`` itself (nested manifests are covered).
  The agent (``jolt_agent.upgrade.code_digest``) recomputes it after
  unpacking and is the offline trust gate; this packer must produce the
  digest **byte-identically**.
- **Channel manifest** (``agent-manifest.json`` / ``--out``): ``sha256`` is
  the **tarball's SHA-256**. HA sends it verbatim in ``POST /api/v1/upgrade``
  and the agent checks it against the downloaded tarball before unpacking.

``--pack PATH`` writes the embedded manifest into the release tree and packs
the *exact* tree (``manifest.json``, ``wheelhouse``, ``unit``, ``data``)
deterministically — every file the digest covered rides the ball.

Beyond the two digest fields, the release manifest carries the channel fields the
HA integration surfaces: ``version``, ``url``, ``sha256``,
``channel``, ``min_integration`` — plus the optional release-notes fields
(``notes``, ``notes_url``) and the channel aggregate:

- **``min_integration`` semantics (one meaning everywhere — mirrored in
  ``custom_components/jolt/release_manifest.py``):** the field is the
  TARGET release's minimum **agent** version — the downgrade floor the
  integration accepts for that release ("refuse downgrade below
  ``min_integration``"). The "agent minor ↔ integration minor"
  wording is the coupling the floor protects (the integration requires
  the same minor), not a second meaning. The default is DERIVED from
  ``--version`` (``major.minor.0``) so a default manifest never poisons the
  gate — a hard-coded constant would refuse every downgrade outside its
  own version line; a real floor needs an explicit
  ``--min-integration``.

- **Notes:** ``--notes`` (inline text, e.g. a tag annotation) or
  ``--notes-file`` (NOTES.md) feed ``notes``; ``--notes-url`` feeds
  ``notes_url`` (the release page URL — HA's release-summary/url
  affordances). Both fields are emitted only when provided; the HA parser
  treats them as optional.

- **Aggregate:** ``--aggregate PATH`` merges this release under its
  channel key of the channel-keyed ``agent-manifest.json`` — the doc
  ``custom_components/jolt/release_manifest.parse_manifest`` accepts and
  ``const.DEFAULT_MANIFEST_URL`` expects: ``{"stable": {...entry...},
  "beta": {...entry...}}``. Read-modify-write: an existing doc keeps the
  OTHER channel's entry; this release replaces its own channel key. Wire it
  in the release workflow as ``--aggregate dist/agent-manifest.json`` (the
  merged doc is published as a release asset; ``releases/latest/download/…``
  always resolves to the newest copy).

Usage::

    python ci/build_manifest.py --release-dir tree --version 1.2.3 \
        --url https://example/releases/jolt-agent-1.2.3.tar.gz \
        --pack dist/jolt-agent-1.2.3.tar.gz \
        [--channel stable] [--min-integration FLOOR] \
        [--notes TEXT | --notes-file NOTES.md] [--notes-url URL] \
        [--aggregate AGENT-MANIFEST] [--out FILE]

``--pack`` writes the embedded release manifest and packs the exact release
tree into the tarball; the channel manifest's ``sha256`` is that tarball's
hash. ``--out`` writes a copy of the channel manifest next to the artifacts
(and ``--aggregate`` merges it into the channel doc). The channel manifest
JSON is always printed to stdout. ``--write`` remains accepted as an explicit
request to write the embedded manifest (``--pack`` implies it).
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import tarfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any

_CLIENT_DIR = Path(__file__).resolve().parent.parent / "client"
if str(_CLIENT_DIR) not in sys.path:
    sys.path.insert(0, str(_CLIENT_DIR))

from jolt_agent.code_digest import code_digest  # noqa: E402
from jolt_agent.code_digest import sha256_file as _sha256_file  # noqa: E402

MANIFEST_FILENAME = "manifest.json"

DEFAULT_CHANNEL = "stable"

SHA256_RE = re.compile(r"[0-9a-f]{64}")


def _derived_min_integration(version: str) -> str:
    """The default downgrade floor (I-3): the release's own ``major.minor.0``.

    Derived from the release version so default manifests never poison the
    gate: the floor equals the target's own minor boundary, so nothing is
    refused unless the release job passes an explicit ``--min-integration``.
    Raises ``ValueError`` on a non-``MAJOR.MINOR.PATCH`` version.
    """
    match = re.match(r"^(\d+)\.(\d+)\.", version)
    if match is None:
        raise ValueError(f"version {version!r} is not MAJOR.MINOR.PATCH semver")
    return f"{match.group(1)}.{match.group(2)}.0"


def build_release_manifest(release_dir: Path, *, version: str) -> dict[str, Any]:
    """The embedded release-tree manifest: version + code digest."""
    return {"version": version, "sha256": code_digest(release_dir)}


def write_release_manifest(release_dir: Path, *, version: str) -> dict[str, Any]:
    """Write ``release_dir/manifest.json`` with version + code digest."""
    manifest = build_release_manifest(release_dir, version=version)
    text = json.dumps(manifest, indent=2, sort_keys=True) + "\n"
    (release_dir / MANIFEST_FILENAME).write_text(text, encoding="utf-8")
    return manifest


def pack_release_tarball(release_dir: Path, tarball: Path) -> str:
    """Pack the exact release tree into ``tarball``; return its SHA-256.

    Every directory and file under ``release_dir`` is packed under its
    relative posix path (sorted) — exactly the tree ``code_digest`` covers,
    including the embedded ``manifest.json`` and installer assets.
    """
    if not (release_dir / MANIFEST_FILENAME).is_file():
        raise ValueError(f"release tree has no {MANIFEST_FILENAME}")
    entries = sorted(
        release_dir.rglob("*"),
        key=lambda p: p.relative_to(release_dir).as_posix(),
    )
    tarball.parent.mkdir(parents=True, exist_ok=True)
    with tarfile.open(tarball, "w:gz") as archive:
        for path in entries:
            rel = path.relative_to(release_dir).as_posix()
            archive.add(path, arcname=rel, recursive=False)
    return _sha256_file(tarball)


def build_manifest(
    *,
    version: str,
    url: str,
    tarball_sha256: str,
    channel: str = DEFAULT_CHANNEL,
    min_integration: str | None = None,
    notes: str | None = None,
    notes_url: str | None = None,
) -> dict[str, Any]:
    """Build the channel manifest dict for a packed release tarball.

    ``tarball_sha256`` is the release tarball's SHA-256 (the field the HA
    integration forwards and the agent compares against the downloaded
    file). ``min_integration`` defaults to the derived floor
    (:func:`_derived_min_integration`); an explicit value wins verbatim.
    ``notes``/``notes_url`` (I-2) are emitted only when provided — the HA
    parser maps them to ``release_summary``/``release_url`` optionally.
    """
    if SHA256_RE.fullmatch(tarball_sha256) is None:
        raise ValueError("tarball_sha256 must be 64 lowercase hexadecimal characters")
    manifest: dict[str, Any] = {
        "version": version,
        "url": url,
        "sha256": tarball_sha256,
        "channel": channel,
        "min_integration": (
            min_integration
            if min_integration is not None
            else _derived_min_integration(version)
        ),
    }
    if notes is not None:
        manifest["notes"] = notes
    if notes_url is not None:
        manifest["notes_url"] = notes_url
    return manifest


def build_channel_aggregate(
    aggregate_path: Path, entry: Mapping[str, Any]
) -> dict[str, Any]:
    """Merge one release entry into the channel aggregate doc (I-1).

    ``agent-manifest.json`` is channel-keyed — ``{"stable": {...}, "beta":
    {...}}`` — the exact shape
    ``custom_components/jolt/release_manifest.parse_manifest`` accepts
    and ``const.DEFAULT_MANIFEST_URL`` points at. Read-modify-write: an
    existing document keeps the OTHER channel's entry untouched; this
    release replaces its own channel key. A missing or unreadable document
    starts fresh. Returns the document written.
    """
    document: dict[str, Any] = {}
    if aggregate_path.is_file():
        try:
            loaded = json.loads(aggregate_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):  # fmt: skip
            loaded = None
        if isinstance(loaded, dict):
            document = loaded
    channel = str(entry.get("channel") or DEFAULT_CHANNEL)
    document[channel] = dict(entry)
    aggregate_path.parent.mkdir(parents=True, exist_ok=True)
    aggregate_path.write_text(
        json.dumps(document, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    return document


def _read_notes(args: argparse.Namespace) -> str | None:
    """The ``--notes`` / ``--notes-file`` resolution (mutually exclusive)."""
    if args.notes is not None and args.notes_file is not None:
        raise ValueError("--notes and --notes-file are mutually exclusive")
    if args.notes_file is None:
        return args.notes
    try:
        return args.notes_file.read_text(encoding="utf-8").strip()
    except OSError as err:
        raise ValueError(f"notes file not readable: {err}") from err


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint; 0 on success, 2 on bad input."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--release-dir", required=True, type=Path)
    parser.add_argument("--version", required=True)
    parser.add_argument("--url", required=True)
    parser.add_argument("--channel", default=DEFAULT_CHANNEL)
    parser.add_argument(
        "--min-integration",
        default=None,
        help="the downgrade floor (minimum agent version); default derived "
        "from --version as major.minor.0 (see the module header)",
    )
    parser.add_argument("--notes", default=None, help="release summary text (inline)")
    parser.add_argument(
        "--notes-file",
        type=Path,
        default=None,
        help="read the release summary from a file",
    )
    parser.add_argument("--notes-url", default=None, help="the release page URL")
    parser.add_argument(
        "--aggregate",
        type=Path,
        default=None,
        help="merge this release into the channel-keyed agent-manifest.json here (I-1)",
    )
    parser.add_argument(
        "--pack",
        type=Path,
        default=None,
        help="pack the exact release tree into this tarball; its sha256 becomes "
        "the channel manifest sha256",
    )
    parser.add_argument(
        "--write",
        action="store_true",
        help="write the embedded release manifest.json into the release dir "
        "(--pack implies this)",
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=None,
        help="also write the channel manifest here",
    )
    args = parser.parse_args(argv)

    release_dir: Path = args.release_dir
    if not release_dir.is_dir():
        print(f"release dir not found: {release_dir}", file=sys.stderr)
        return 2
    if args.pack is None:
        print(
            "--pack TARBALL is required: the channel manifest sha256 is the "
            "tarball hash",
            file=sys.stderr,
        )
        return 2

    try:
        notes = _read_notes(args)
    except ValueError as err:
        print(str(err), file=sys.stderr)
        return 2

    try:
        if args.min_integration is None:
            _derived_min_integration(args.version)
    except ValueError as err:
        print(str(err), file=sys.stderr)
        return 2

    try:
        write_release_manifest(release_dir, version=args.version)
        tarball_sha256 = pack_release_tarball(release_dir, args.pack)
        manifest = build_manifest(
            version=args.version,
            url=args.url,
            tarball_sha256=tarball_sha256,
            channel=args.channel,
            min_integration=args.min_integration,
            notes=notes,
            notes_url=args.notes_url,
        )
    except (OSError, ValueError, tarfile.TarError) as err:
        print(str(err), file=sys.stderr)
        return 2

    text = json.dumps(manifest, indent=2, sort_keys=True) + "\n"
    if args.out is not None:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(text, encoding="utf-8")
    if args.aggregate is not None:
        build_channel_aggregate(args.aggregate, manifest)
    print(text, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
