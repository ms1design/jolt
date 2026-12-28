"""Release-manifest parsing and version handling.

The integration fetches the channel-keyed ``agent-manifest.json`` from the
release host DIRECTLY (by default the project's GitHub releases —
``releases/latest/download`` always resolves to the newest channel doc; the
options override points at a private deployment's URL). Nothing here ever
touches the agent:
the manifest is a static file, and the agent only ever sees the staged install
request (``POST /api/v1/upgrade``).

Two manifest shapes are accepted so the release pipeline can evolve:

- channel-keyed: ``{"stable": {...entry...}, "beta": {...}}``
- flat per-release (``ci/build_manifest.py``): ``{"version", "url", "sha256",
  "channel", "min_integration"}`` — a single entry; the optional ``channel``
  field marks a prerelease entry, and its absence means stable. The entry's
  ``sha256`` is the release tarball's SHA-256 (forwarded to the agent's
  download gate; the embedded ``manifest.json`` carries the tree code digest).

Version handling: the release line (unequal ``MAJOR.MINOR.PATCH`` triples)
compares via ``awesomeversion`` — bundled with Home Assistant, so it is
imported, NEVER declared in ``manifest.json`` (hassfest errors on
packaging/awesomeversion requirements). Parsing, validation, and the
prerelease-identifier normalization stay local: the manifest contract needs
strict semver, and two equal-release cases below are settled on the
normalized tuples per semver.org §11 (the library's modifier heuristic
orders them differently — see ``compare_semver``).

``min_integration`` semantics (one meaning everywhere):
the field is the TARGET release's minimum **agent** version — the downgrade
floor the integration accepts for that release ("refuse
downgrade below ``min_integration``"; the name reads "the integration's
declared minimum"). "agent minor ↔ integration minor" is the
coupling the floor protects (the integration requires the same
minor), not a second meaning. ``ci/build_manifest.py`` derives its default
floor from the release version (``major.minor.0``) so a default manifest
never refuses anything; a real floor needs an explicit packer override.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from functools import cmp_to_key
from typing import Any, Final

import aiohttp
from awesomeversion import AwesomeVersion
from yarl import URL

from .const import UPDATE_CHANNEL_BETA, UPDATE_CHANNEL_STABLE

_LOGGER = logging.getLogger(__name__)

# The official semver regex (build metadata is parsed but ignored in
# precedence — semver.org §9); prerelease identifiers normalize to
# ``(kind, numeric, text)`` keys so mixed int/str comparisons stay total.
_VERSION_RE: Final = re.compile(
    r"^(?P<major>0|[1-9]\d*)\.(?P<minor>0|[1-9]\d*)\.(?P<patch>0|[1-9]\d*)"
    r"(?:-(?P<prerelease>(?:0|[1-9]\d*|\d*[A-Za-z-][0-9A-Za-z-]*)"
    r"(?:\.(?:0|[1-9]\d*|\d*[A-Za-z-][0-9A-Za-z-]*))*))?"
    r"(?:\+(?P<build>[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?$"
)

_SHA256_RE: Final = re.compile(r"[0-9a-f]{64}")

_HTTP_PREFIXES: Final = ("http://", "https://")


class GateVerdict(StrEnum):
    """The integration-side install verdict."""

    OK = "ok"
    WARN = "warn"
    REFUSE = "refuse"


class FetchStatus(StrEnum):
    """The outcome of one manifest fetch."""

    FRESH = "fresh"
    NOT_MODIFIED = "not_modified"
    ERROR = "error"


@dataclass(frozen=True, slots=True)
class Semver:
    """A parsed version: release triple + normalized prerelease identifiers."""

    release: tuple[int, int, int]
    prerelease: tuple[tuple[int, int, str], ...] | None


def _ident_key(ident: str) -> tuple[int, int, str]:
    """Numeric identifiers sort below alphanumeric ones (semver.org §11)."""
    return (0, int(ident), "") if ident.isdigit() else (1, 0, ident)


def parse_semver(raw: str) -> Semver | None:
    """Parse a semver string; ``None`` when it does not parse."""
    match = _VERSION_RE.match(raw)
    if match is None:
        return None
    release = (int(match["major"]), int(match["minor"]), int(match["patch"]))
    pre = match["prerelease"]
    prerelease = (
        tuple(_ident_key(ident) for ident in pre.split("."))
        if pre is not None
        else None
    )
    return Semver(release=release, prerelease=prerelease)


def is_prerelease(semver: Semver) -> bool:
    """True when the version carries a prerelease suffix."""
    return semver.prerelease is not None


def compare_semver(a: Semver, b: Semver) -> int:
    """Three-way semver comparison (build metadata ignored).

    Unequal release triples delegate to ``awesomeversion`` (Home-Assistant
    bundled — import, never declare, per hassfest). Two equal-release cases
    fall through to local spec-exact rules, because the library's modifier
    heuristic orders them differently (measured):

    - a release outranks ANY prerelease of the same triple — explicit
      ``None`` checks, not library presence handling;
    - prerelease identifier ties follow semver.org §11 on the tuples from
      :func:`parse_semver`: numeric < alphanumeric, and of two equal
      prefixes the LONGER list sorts higher — ``1.0.0-alpha <
      1.0.0-alpha.1`` and ``1.0.0-1 < 1.0.0-alpha``; the heuristic
      inverts the first and leaves the second unordered.
    """
    if a.release != b.release:
        left = AwesomeVersion(".".join(map(str, a.release)))
        right = AwesomeVersion(".".join(map(str, b.release)))
        return (left > right) - (left < right)
    if a.prerelease is None and b.prerelease is None:
        return 0
    if a.prerelease is None:
        return 1  # a release outranks its own prerelease line
    if b.prerelease is None:
        return -1
    for left_id, right_id in zip(a.prerelease, b.prerelease, strict=False):
        if left_id != right_id:
            return -1 if left_id < right_id else 1
    # Common prefix: the longer identifier list sorts higher (semver.org §11).
    return (len(a.prerelease) > len(b.prerelease)) - (
        len(a.prerelease) < len(b.prerelease)
    )


def version_gate(
    target: Semver,
    installed: Semver | None,
    min_integration: Semver | None,
) -> GateVerdict:
    """The install verdict for moving the agent to ``target``.

    ``min_integration`` is the TARGET release's declared minimum **agent**
    version — the downgrade floor (module docstring +
    ``ci/build_manifest.py`` header). A downgrade below that floor would
    strand the agent (its own startup check would refuse to run) — refuse.
    Any other downgrade is a warning (allowed; the agent re-verifies the
    release itself — sha256 + manifest version — before the swap). Upgrades
    are fine. With no known installed version there is no downgrade to
    judge.

    The same-minor coupling is NOT enforced here: a cross-minor
    move is waved through with the WARN note classifying it — the packer's
    derived default floor (``major.minor.0`` of the release version) keeps
    default manifests from refusing anything.
    """
    if installed is None or compare_semver(target, installed) >= 0:
        return GateVerdict.OK
    if min_integration is not None and compare_semver(target, min_integration) < 0:
        return GateVerdict.REFUSE
    return GateVerdict.WARN


@dataclass(frozen=True, slots=True)
class ReleaseEntry:
    """One validated manifest entry — everything an install needs."""

    version: str
    semver: Semver
    url: str
    sha256: str
    channel: str
    min_integration: Semver | None
    notes: str | None = None
    notes_url: str | None = None


def _parse_min_integration(raw: Any, version: str) -> Semver | None:
    """Optional gate floor; an unparseable value degrades to no gate."""
    if not isinstance(raw, str) or not raw:
        return None
    parsed = parse_semver(raw)
    if parsed is None:
        _LOGGER.warning(
            "manifest entry %s: unparseable min_integration %r", version, raw
        )
    return parsed


def parse_release_entry(payload: Mapping[str, Any]) -> ReleaseEntry | None:
    """Validate one entry payload; ``None`` (logged) when it is not usable.

    The validation mirrors the agent's own request checks
    (``client/jolt_agent/upgrade.py``): a safe version string, an http(s)
    download url, and a 64-hex sha256 — so a bad manifest entry never reaches
    the agent only to be 400-rejected there.
    """
    version = payload.get("version")
    if not isinstance(version, str) or ".." in version:
        _LOGGER.warning("manifest entry without a safe version string")
        return None
    semver = parse_semver(version)
    if semver is None:
        _LOGGER.warning("manifest entry version %r is not semver", version)
        return None

    url = payload.get("url")
    if not isinstance(url, str) or not url.startswith(_HTTP_PREFIXES):
        _LOGGER.warning("manifest entry %s has no http(s) url", version)
        return None

    sha256 = payload.get("sha256")
    if not isinstance(sha256, str) or _SHA256_RE.fullmatch(sha256.lower()) is None:
        _LOGGER.warning("manifest entry %s has no valid sha256", version)
        return None

    raw_channel = payload.get("channel")
    if raw_channel is None:
        channel = UPDATE_CHANNEL_STABLE
    elif isinstance(raw_channel, str) and raw_channel in (
        UPDATE_CHANNEL_STABLE,
        UPDATE_CHANNEL_BETA,
    ):
        channel = raw_channel
    else:
        _LOGGER.warning(
            "manifest entry %s has unknown channel %r", version, raw_channel
        )
        return None

    notes = payload.get("notes")
    notes_url = payload.get("notes_url")
    return ReleaseEntry(
        version=version,
        semver=semver,
        url=url,
        sha256=sha256.lower(),
        channel=channel,
        min_integration=_parse_min_integration(payload.get("min_integration"), version),
        notes=notes if isinstance(notes, str) else None,
        notes_url=notes_url if isinstance(notes_url, str) else None,
    )


def _eligible(entry: ReleaseEntry, channel: str) -> bool:
    """Channel eligibility: stable never surfaces a prerelease."""
    if channel == UPDATE_CHANNEL_BETA:
        return True
    return entry.channel != UPDATE_CHANNEL_BETA and not is_prerelease(entry.semver)


def parse_manifest(
    payload: Any, *, channel: str = UPDATE_CHANNEL_STABLE
) -> tuple[ReleaseEntry, ...]:
    """Parse a manifest payload into channel-eligible entries, newest first.

    Channel-keyed and flat shapes both parse (module docstring); a channel-keyed
    ``beta`` request may fall back to the ``stable`` entry, a ``stable`` request
    never sees prereleases. A malformed payload yields no entries — the caller
    keeps its last-known state (never a flap).
    """
    if not isinstance(payload, dict):
        _LOGGER.warning("manifest payload is not a JSON object")
        return ()

    if isinstance(payload.get("version"), str):
        entry = parse_release_entry(payload)
        if entry is None or not _eligible(entry, channel):
            return ()
        return (entry,)

    keys: tuple[str, ...] = (
        (UPDATE_CHANNEL_BETA, UPDATE_CHANNEL_STABLE)
        if channel == UPDATE_CHANNEL_BETA
        else (UPDATE_CHANNEL_STABLE,)
    )
    entries: list[ReleaseEntry] = []
    for key in keys:
        sub = payload.get(key)
        if isinstance(sub, dict):
            entry = parse_release_entry(sub)
            if entry is not None and _eligible(entry, channel):
                entries.append(entry)
    entries.sort(
        key=cmp_to_key(lambda left, right: compare_semver(left.semver, right.semver)),
        reverse=True,
    )
    return tuple(entries)


@dataclass(frozen=True, slots=True)
class ManifestFetch:
    """One fetch outcome: fresh entries, an unchanged 304, or an error."""

    status: FetchStatus
    entries: tuple[ReleaseEntry, ...] = ()
    etag: str | None = None


async def fetch_release(
    session: aiohttp.ClientSession,
    url: str,
    *,
    etag: str | None = None,
    channel: str = UPDATE_CHANNEL_STABLE,
) -> ManifestFetch:
    """Fetch + parse the manifest with etag conditional request.

    Never raises: every failure mode (bad url, non-200, undecodable body,
    transport error) degrades to :attr:`FetchStatus.ERROR` — the caller keeps
    its last-known latest version and owns the once-only logging/issue.
    """
    try:
        parsed = URL(url)
    except ValueError:
        _LOGGER.warning("manifest url %r is not a valid URL", url)
        return ManifestFetch(FetchStatus.ERROR)
    if parsed.scheme not in ("http", "https"):
        _LOGGER.warning("manifest url %r is not http(s)", url)
        return ManifestFetch(FetchStatus.ERROR)

    headers = {"If-None-Match": etag} if etag else {}
    try:
        async with session.get(url, headers=headers) as resp:
            if resp.status == 304:
                return ManifestFetch(FetchStatus.NOT_MODIFIED, etag=etag)
            if resp.status != 200:
                _LOGGER.warning("manifest fetch: HTTP %d for %s", resp.status, url)
                return ManifestFetch(FetchStatus.ERROR)
            try:
                payload = await resp.json(content_type=None)
            except (aiohttp.ClientError, ValueError) as err:
                _LOGGER.warning("manifest fetch: undecodable body: %s", err)
                return ManifestFetch(FetchStatus.ERROR)
            return ManifestFetch(
                status=FetchStatus.FRESH,
                entries=parse_manifest(payload, channel=channel),
                etag=resp.headers.get("ETag"),
            )
    except Exception as err:  # noqa: BLE001 — every failure is a degrade path
        _LOGGER.warning("manifest fetch failed for %s: %s", url, err)
        return ManifestFetch(FetchStatus.ERROR)
