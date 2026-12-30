"""The agent self-update entity.

``update.<device>_agent`` — one per host, always exposed. ``installed_version``
tracks the live agent identity (``agent_semver``); ``latest_version`` comes
from the release manifest the INTEGRATION fetches directly from the release
host (etag-cached, default 6 h poll) — the agent never participates in the
manifest fetch.

Install = ``POST /api/v1/upgrade`` carrying the manifest entry verbatim; the
manifest entry's ``sha256`` is the release tarball's SHA-256, which the agent
checks against the downloaded tarball before unpacking (the embedded
``manifest.json`` independently carries the code digest). Progress = polling
``GET /api/v1/upgrade/status`` — a 503-gate
exempt route that stays reachable through the whole cycle, including the
agent-restart window (connection errors there are expected and tolerated
until the watch deadline).

Safety: a downgrade below the target release's ``min_integration``
is refused; other downgrades warn but proceed. A failed or rolled-back upgrade
raises a single repair issue and surfaces the agent's error to the caller. An
unreachable manifest keeps the last-known latest version — the entity never
flaps to unknown; the stale episode logs once and raises a repair issue only
while a known release exists.

Identity hand-back: after a successful upgrade the target
is watch-confirmed — a stale pre-restart identity payload cannot regress
``installed_version`` below it, SSE ``hello``/``notice`` refreshes re-read the
agent identity, and installing the already-installed version is a no-op: the
update-available flap can no longer drive an auto-update reinstall loop.
"""

from __future__ import annotations

import asyncio
import logging
import math
import re
from collections.abc import Mapping
from datetime import datetime, timedelta
from datetime import time as dt_time
from typing import Any, Final

import aiohttp
from homeassistant.components.update import UpdateEntity, UpdateEntityFeature
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.issue_registry import (
    IssueSeverity,
    async_create_issue,
    async_delete_issue,
)
from homeassistant.util import dt as dt_util

from . import JetsonRuntimeData, async_trigger_reauth, get_runtime_data
from .api import AgentAuthError, AgentHttpError, AgentPayloadError, JetsonApi
from .const import (
    CONF_AUTO_UPDATE,
    CONF_MAINTENANCE_WINDOW,
    CONF_UPDATE_CHANNEL,
    CONF_UPDATE_CHECK_INTERVAL,
    CONF_UPDATE_MANIFEST_URL,
    DEFAULT_MANIFEST_URL,
    DEFAULT_UPDATE_CHECK_INTERVAL_SECONDS,
    DOMAIN,
    MAX_UPDATE_CHECK_INTERVAL_SECONDS,
    MIN_UPDATE_CHECK_INTERVAL_SECONDS,
    UPDATE_CHANNEL_BETA,
    UPDATE_CHANNEL_STABLE,
    UPGRADE_STATUS_ENDPOINT,
)
from .entity import JetsonEntity
from .platform import PlatformContext, device_platform
from .release_manifest import (
    FetchStatus,
    GateVerdict,
    ReleaseEntry,
    Semver,
    compare_semver,
    fetch_release,
    parse_semver,
    version_gate,
)

# Entity updates read the entry coordinator's cache — no per-entity I/O,
# so the platform never throttles (Silver parallel-updates).
PARALLEL_UPDATES = 0

_LOGGER = logging.getLogger(__name__)

# Status-poll cadence and the whole-watch deadline (module scope so tests can
# shorten them; the agent stages on its own clock — we only observe).
UPGRADE_POLL_SECONDS: Final = 3.0
UPGRADE_WATCH_SECONDS: Final = 1800.0

# Repair-issue keys (translations in strings.json; ids are per-device).
ISSUE_UPDATE_FAILED: Final = "update_failed"
ISSUE_UPDATE_MANIFEST_UNREACHABLE: Final = "update_manifest_unreachable"

# "HH:MM-HH:MM" — one text knob, parsed by the pure helpers below.
_WINDOW_RE: Final = re.compile(r"^(\d{1,2}):(\d{2})-(\d{1,2}):(\d{2})$")


# ------------------------------------------------------- pure option helpers --


def resolve_check_interval(options: Mapping[str, Any]) -> float:
    """Manifest-check cadence from options, clamped into the table bounds."""
    raw = options.get(CONF_UPDATE_CHECK_INTERVAL, DEFAULT_UPDATE_CHECK_INTERVAL_SECONDS)
    try:
        value = float(raw)
    except OverflowError, TypeError, ValueError:
        return DEFAULT_UPDATE_CHECK_INTERVAL_SECONDS
    if not math.isfinite(value):
        return DEFAULT_UPDATE_CHECK_INTERVAL_SECONDS
    return max(
        MIN_UPDATE_CHECK_INTERVAL_SECONDS, min(MAX_UPDATE_CHECK_INTERVAL_SECONDS, value)
    )


def parse_window(raw: str) -> tuple[dt_time, dt_time] | None:
    """Parse ``"HH:MM-HH:MM"`` into ``(start, end)``; ``None`` when invalid.

    Hours 0–23, minutes 0–59. An empty string is NOT invalid — callers treat
    it as "no window configured" (anytime).
    """
    match = _WINDOW_RE.match(raw.strip())
    if match is None:
        return None
    start_h, start_m, end_h, end_m = (int(part) for part in match.groups())
    if start_h > 23 or end_h > 23 or start_m > 59 or end_m > 59:
        return None
    return dt_time(start_h, start_m), dt_time(end_h, end_m)


def window_allows(raw: str, now: datetime) -> bool:
    """True when an auto-install may run at ``now`` (knob).

    Empty window ⇒ anytime. An overnight window (start > end, e.g.
    ``22:00-06:00``) wraps past midnight. An INVALID window fails closed:
    auto-update pauses rather than firing at an unintended hour (logged once
    per check, not per second).
    """
    text = raw.strip()
    if not text:
        return True
    window = parse_window(text)
    if window is None:
        _LOGGER.warning(
            "maintenance window %r is invalid (want HH:MM-HH:MM) — auto-update paused",
            raw,
        )
        return False
    start, end = window
    current = now.time()
    if start <= end:
        return start <= current <= end
    return current >= start or current <= end


def _format_semver(semver: Semver) -> str:
    """``major.minor.patch`` of a parsed version, for log/issue wording."""
    return "{}.{}.{}".format(*semver.release)


# ------------------------------------------------------------------- entity --


class JetsonAgentUpdate(JetsonEntity, UpdateEntity):
    """The agent update entity: manifest-driven install + progress watching."""

    _attr_translation_key = "agent"
    _attr_title = "jolt-agent"
    _attr_supported_features: UpdateEntityFeature = (
        UpdateEntityFeature.INSTALL
        | UpdateEntityFeature.PROGRESS
        | UpdateEntityFeature.RELEASE_NOTES
    )

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        runtime: JetsonRuntimeData,
        api: JetsonApi,
        *,
        device_id: str,
        identity: Mapping[str, Any],
    ) -> None:
        """Bind to the entry with its options snapshot and API client."""
        super().__init__(
            runtime.coordinator,
            device_id=device_id,
            identity=identity,
            suffix="agent",
        )
        self._hass = hass
        self._entry = entry
        self._runtime = runtime
        self._api = api
        options = entry.options
        self._manifest_url: str = str(
            options.get(CONF_UPDATE_MANIFEST_URL) or DEFAULT_MANIFEST_URL
        )
        channel = options.get(CONF_UPDATE_CHANNEL, UPDATE_CHANNEL_STABLE)
        self._channel: str = (
            channel
            if channel in (UPDATE_CHANNEL_STABLE, UPDATE_CHANNEL_BETA)
            else UPDATE_CHANNEL_STABLE
        )
        self._check_interval = resolve_check_interval(options)
        self._auto_update = bool(options.get(CONF_AUTO_UPDATE, False))
        self._window_raw = str(options.get(CONF_MAINTENANCE_WINDOW) or "")
        self._attr_auto_update = self._auto_update
        # Manifest-check state: etag cache, last-known entry, failure episode.
        self._etag: str | None = None
        self._latest: ReleaseEntry | None = None
        self._manifest_error_logged = False
        # The last watch-confirmed upgrade target — a
        # stale pre-restart identity payload may not regress the installed
        # version below it (that regression IS the auto-update reinstall
        # loop). ``None`` until the first successful watch.
        self._watch_confirmed: str | None = None
        # Handle of the identity-resync fetch (tests join it; entry-scoped).
        self._identity_resync_task: asyncio.Task[bool] | None = None
        self._sync_installed_version()

    # ------------------------------------------------------------ lifecycle --

    async def async_added_to_hass(self) -> None:
        """Start the manifest-check timer + an immediate first check.

        without the immediate task, ``latest_version`` stays absent
        for up to the check interval (default 6 h) after restart; a single
        extra fetch at startup is stampede-trivial and the deferral rationale
        (real-socket sweep tests must not see external HTTP) is preserved —
        the fetch is the same etag-gated path the timer uses.
        """
        await super().async_added_to_hass()
        self.async_on_remove(
            async_track_time_interval(
                self._hass,
                self._async_timer_check,
                timedelta(seconds=self._check_interval),
            )
        )
        self._initial_task: asyncio.Task[None] | None = (
            self._entry.async_create_background_task(
                self._hass,
                self.async_update(),
                "jolt-update-initial",
                eager_start=True,
            )
        )
        # NOTE: HA's async_block_till_done does not await entry background
        # tasks — tests join via ``_initial_task``.

    @callback
    def _handle_coordinator_update(self) -> None:
        """Re-sync ``installed_version`` — identity refresh rides notices."""
        self._sync_installed_version()
        super()._handle_coordinator_update()

    def _sync_installed_version(self) -> None:
        """Track the live agent identity (``agent_semver``) as installed.

        The identity payload is a setup-time snapshot
        refreshed on notices/hello — a stale PRE-upgrade payload must not
        regress ``installed_version`` below a watch-confirmed target (that
        regression flapped the entity to "update available" and let
        auto-update re-stage the SAME release in a loop). An identity move
        revalidates ``latest`` from the manifest, fetch-only: the
        auto-install decision stays on the manifest-check timer.
        """
        identity = get_runtime_data(self._entry).identity
        semver = identity.get("agent_semver")
        if not (isinstance(semver, str) and semver):
            return
        if not self._identity_ahead_of_confirmed(semver):
            return  # stale pre-restart payload — the watch confirmed newer
        previous = self._attr_installed_version
        self._attr_installed_version = semver
        if previous is not None and previous != semver:
            self._schedule_identity_resync()

    def _identity_ahead_of_confirmed(self, semver: str) -> bool:
        """False while a stale payload contradicts the watch-confirmed target.

        The guard rejects identity payloads BELOW the confirmed target
        and clears itself once the refreshed identity catches up with it. A
        payload ABOVE the target is adopted (an out-of-band version move);
        an unparseable value disarms the guard rather than wedge it.
        """
        confirmed = self._watch_confirmed
        if confirmed is None:
            return True
        candidate = parse_semver(semver)
        floor = parse_semver(confirmed)
        if candidate is None or floor is None:
            self._watch_confirmed = None
            return True
        if compare_semver(candidate, floor) < 0:
            return False
        if semver == confirmed:
            self._watch_confirmed = None  # identity caught up — guard spent
        return True

    def _schedule_identity_resync(self) -> None:
        """The agent identity moved: revalidate ``latest`` from the manifest.

        Fetch-only: ``async_update``'s auto-install step is NOT part
        of a resync — an identity change can never itself stage an install.
        """
        self._identity_resync_task = self._entry.async_create_background_task(
            self._hass,
            self._async_fetch_latest(),
            "jolt-update-identity-resync",
        )

    def version_is_newer(self, latest_version: str, installed_version: str) -> bool:
        """Compare versions with the same semver rules as the install gate.

        The default AwesomeVersion ordering disagrees with semver §11 on
        prerelease identifiers (e.g. beta.2 vs beta.10); delegating to
        ``compare_semver`` keeps the entity state and the install gate on
        one comparator. Unparseable values fall back to the base class.
        """
        latest = parse_semver(latest_version)
        installed = parse_semver(installed_version)
        if latest is None or installed is None:
            return super().version_is_newer(latest_version, installed_version)
        return compare_semver(latest, installed) > 0

    async def async_release_notes(self) -> str | None:
        """Return the release notes text from the manifest entry."""
        return self._latest.notes if self._latest is not None else None

    @property
    def available(self) -> bool:
        """Coordinator availability OR an install in flight.

        The agent answers 503 on every non-exempt route while staging, so the
        coordinator can go dark mid-upgrade — the entity must stay visible
        until the watch finishes.
        """
        return super().available or bool(self._attr_in_progress)

    # ------------------------------------------------------ manifest checks --

    async def _async_timer_check(self, now: datetime) -> None:
        """Interval-timer wrapper around :meth:`async_update`."""
        await self.async_update()

    async def async_update(self) -> None:
        """Fetch the release manifest and refresh the latest-version state.

        Etag-conditional: a 304 keeps the last-known release silently. A
        failure keeps the last-known latest (never a flap), logs once per
        episode, and raises the stale-manifest repair issue only while a
        known release exists. The auto-install decision rides a FRESH fetch
        only (the 304/error paths settle and stop).
        """
        if await self._async_fetch_latest():
            await self._async_auto_update()

    async def _async_fetch_latest(self) -> bool:
        """The manifest fetch + state settlement — no auto-install decision.

        Returns ``True`` on a fresh 200 (state settled), ``False`` on 304
        or error (last-known kept). The identity-resync path calls
        this directly: a refresh never stages an install by itself.
        """
        fetch = await fetch_release(
            self._runtime.session,
            self._manifest_url,
            etag=self._etag,
            channel=self._channel,
        )
        if fetch.status is FetchStatus.NOT_MODIFIED:
            self._async_manifest_recovered()
            return False
        if fetch.status is FetchStatus.ERROR:
            self._async_manifest_unreachable()
            return False

        self._etag = fetch.etag
        self._async_manifest_recovered()
        if fetch.entries:
            self._latest = fetch.entries[0]
            self._attr_latest_version = self._latest.version
            self._attr_release_summary = self._latest.notes
            self._attr_release_url = self._latest.notes_url
        else:
            # Reachable but channel-empty: keep the last-known release rather
            # than flickering to unknown (the channel is fixed per entity).
            _LOGGER.debug(
                "manifest for %s has no entry for channel %r — keeping last known",
                self._manifest_url,
                self._channel,
            )
        self.async_write_ha_state()
        return True

    def _async_manifest_unreachable(self) -> None:
        """Log the episode once; issue only while a release is known stale."""
        if not self._manifest_error_logged:
            _LOGGER.warning(
                "release manifest unreachable at %s — keeping last-known release %s",
                self._manifest_url,
                self._latest.version if self._latest else "(none)",
            )
            self._manifest_error_logged = True
        if self._latest is not None:
            async_create_issue(
                self._hass,
                DOMAIN,
                f"{ISSUE_UPDATE_MANIFEST_UNREACHABLE}_{self._device_id}",
                is_fixable=False,
                is_persistent=True,
                severity=IssueSeverity.WARNING,
                translation_key=ISSUE_UPDATE_MANIFEST_UNREACHABLE,
                translation_placeholders={"url": self._manifest_url},
            )

    @callback
    def _async_manifest_recovered(self) -> None:
        """A good/304 fetch closes the stale episode (issue removed)."""
        self._manifest_error_logged = False
        async_delete_issue(
            self._hass,
            DOMAIN,
            f"{ISSUE_UPDATE_MANIFEST_UNREACHABLE}_{self._device_id}",
        )

    # ------------------------------------------------------------- auto-update

    async def _async_auto_update(self) -> None:
        """Install the latest release automatically inside the window.

        Never automatic for downgrades (the gate would only warn) and never
        without a known installed version; an invalid maintenance window
        fails closed (``window_allows`` pauses auto-update).
        """
        if not self._auto_update or self._latest is None:
            return
        installed_raw = self._attr_installed_version
        installed = parse_semver(installed_raw) if installed_raw else None
        if installed is None or compare_semver(self._latest.semver, installed) <= 0:
            return
        if not window_allows(self._window_raw, dt_util.now()):
            _LOGGER.info(
                "auto-update to %s deferred — outside the maintenance window",
                self._latest.version,
            )
            return
        try:
            await self._async_stage_upgrade(self._latest)
        except HomeAssistantError as err:
            _LOGGER.warning("auto-update to %s failed: %s", self._latest.version, err)

    # ---------------------------------------------------------------- install

    async def async_install(
        self, version: str | None, backup: bool, **kwargs: Any
    ) -> None:
        """Stage the manifest entry's release via ``POST /api/v1/upgrade``.

        The service wrapper already rejects a specific-version request
        (SPECIFIC_VERSION not declared) and a call while up-to-date or
        already in flight. This runs the whole cycle: gate → POST → status
        watch; a failure raises so the caller sees the agent's own error.

        Already-running guard: installing the version that is already
        installed is a no-op — info-level, entity state untouched — so even
        a missed identity notice can never drive a reinstall loop.
        """
        release = self._latest
        if release is None:
            raise HomeAssistantError(
                "no release information — the manifest check has not produced "
                "an entry for this channel yet",
                translation_domain=DOMAIN,
                translation_key="no_release_information",
            )
        if (
            self._attr_installed_version is not None
            and release.version == self._attr_installed_version
        ):
            _LOGGER.info("agent already at %s — install is a no-op", release.version)
            return
        await self._async_stage_upgrade(release)

    async def _async_stage_upgrade(self, release: ReleaseEntry) -> None:
        """Version-gate, POST the entry, then watch progress to terminal.

        reentrancy guard — a timer tick landing mid-watch used to
        re-POST (agent 409 noise) and its ``finally`` cleared ``in_progress``
        while the manual watch still ran; second caller now yields silently.
        """
        if self._attr_in_progress:
            return
        self._attr_in_progress = True
        try:
            installed_raw = self._attr_installed_version
            installed = parse_semver(installed_raw) if installed_raw else None
            verdict = version_gate(release.semver, installed, release.min_integration)
            if verdict is GateVerdict.REFUSE:
                floor = (
                    _format_semver(release.min_integration)
                    if release.min_integration is not None
                    else "?"
                )
                raise HomeAssistantError(
                    f"refusing downgrade to {release.version}: below the release "
                    f"minimum agent version {floor}",
                    translation_domain=DOMAIN,
                    translation_key="downgrade_refused",
                    translation_placeholders={
                        "version": release.version,
                        "floor": floor,
                    },
                )
            if verdict is GateVerdict.WARN:
                # The agent re-verifies the release
                # itself (sha256 + manifest version) before the swap — and the
                #  coupling is same-minor, so classify the downgrade.
                same_minor = (
                    installed is not None
                    and release.semver.release[:2] == installed.release[:2]
                )
                _LOGGER.warning(
                    "downgrade to %s requested — proceeding: the agent re-verifies "
                    "the release itself (sha256 + manifest version) before the "
                    "swap. %s",
                    release.version,
                    "Same-minor downgrade — inside the agent/integration coupling "
                    "the integration supports."
                    if same_minor
                    else "Cross-minor downgrade — the integration only guarantees "
                    "same-minor agent support; verify the coupling.",
                )

            self.async_write_ha_state()
            try:
                await self._api.post_upgrade(
                    {
                        "version": release.version,
                        "url": release.url,
                        # channel-manifest sha256 == release tarball SHA-256
                        "sha256": release.sha256,
                    }
                )
            except AgentAuthError as err:
                raise HomeAssistantError(
                    f"agent rejected the token: {err}",
                    translation_domain=DOMAIN,
                    translation_key="agent_token_rejected",
                    translation_placeholders={"detail": str(err)},
                ) from err
            except (
                AgentHttpError,
                AgentPayloadError,
                TimeoutError,
                OSError,
                aiohttp.ClientError,
            ) as err:
                self._report_update_failed(str(err))
                raise HomeAssistantError(
                    f"upgrade request failed: {err}",
                    translation_domain=DOMAIN,
                    translation_key="upgrade_request_failed",
                    translation_placeholders={"detail": str(err)},
                ) from err

            failure = await self._async_watch_upgrade(release.version)
            if failure is not None:
                self._report_update_failed(failure)
                raise HomeAssistantError(
                    failure,
                    translation_domain=DOMAIN,
                    translation_key="upgrade_failed",
                    translation_placeholders={
                        "detail": failure,
                    },
                )
        finally:
            self._attr_in_progress = False
            self.async_write_ha_state()

    async def _async_watch_upgrade(self, target: str) -> str | None:
        """Poll the status route until terminal state or the watch deadline.

        Returns ``None`` on success, else the error text to surface. The
        route is 503-gate exempt, so 503s are not expected here; connection
        errors during the agent-restart window are — polling continues until
        ``UPGRADE_WATCH_SECONDS`` expires.
        """
        loop = asyncio.get_running_loop()
        deadline = loop.time() + UPGRADE_WATCH_SECONDS
        while loop.time() < deadline:
            await asyncio.sleep(UPGRADE_POLL_SECONDS)
            try:
                status = await self._api.get_json(UPGRADE_STATUS_ENDPOINT)
            except AgentAuthError as err:
                await async_trigger_reauth(self._hass, self._entry)
                return f"agent refused the upgrade status poll: {err}"
            except AgentHttpError as err:
                return f"agent refused the upgrade status poll: {err}"
            except AgentPayloadError, TimeoutError, OSError, aiohttp.ClientError:
                continue  # restart window — the route returns with the agent
            if not isinstance(status, dict):
                continue
            result = status.get("result")
            state = status.get("state")
            if result == "ok":
                self._on_upgrade_succeeded(target)
                return None
            if result in ("failed", "rolled_back") or state == "failed":
                outcome = result if isinstance(result, str) else "failed"
                error = status.get("error")
                detail = error if isinstance(error, str) and error else outcome
                return f"upgrade to {target} {outcome}: {detail}"
            _LOGGER.debug("upgrade %s: stage %s", target, state)
        return (
            f"upgrade to {target} reported no result within "
            f"{UPGRADE_WATCH_SECONDS:g}s — check the agent"
        )

    def _on_upgrade_succeeded(self, target: str) -> None:
        """The new process reports the target version — adopt it as installed.

        The target is also recorded as watch-confirmed: until the
        refreshed identity catches up with it, no stale pre-restart payload
        may regress ``installed_version`` — that regression is the
        auto-update reinstall loop.
        """
        self._attr_installed_version = target
        self._watch_confirmed = target
        async_delete_issue(
            self._hass, DOMAIN, f"{ISSUE_UPDATE_FAILED}_{self._device_id}"
        )
        self.async_write_ha_state()

    def _report_update_failed(self, detail: str) -> None:
        """One ERROR repair issue per device (idempotent by id)."""
        async_create_issue(
            self._hass,
            DOMAIN,
            f"{ISSUE_UPDATE_FAILED}_{self._device_id}",
            is_fixable=False,
            is_persistent=True,
            severity=IssueSeverity.ERROR,
            translation_key=ISSUE_UPDATE_FAILED,
            translation_placeholders={"detail": detail},
        )


async def _build(ctx: PlatformContext) -> None:
    """Build the agent update entity — one per host, always exposed."""
    runtime = ctx.runtime
    api = JetsonApi(
        session=runtime.session,
        host=runtime.host,
        port=runtime.port,
        token=runtime.token,
        timeout=runtime.request_timeout,
    )
    ctx.add_entities(
        [JetsonAgentUpdate(ctx.hass, ctx.entry, runtime, api, **ctx.entity_kwargs())]
    )


async_setup_entry = device_platform("update", _build)
