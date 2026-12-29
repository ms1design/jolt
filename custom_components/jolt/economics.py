"""Token-economics engine — pure state, no HA imports.

One :class:`TokenEconomics` per config entry, owned by the runtime data and
fed by BOTH coordinators:

- ``note_telemetry`` on every telemetry tick — integrates the energy sensor
  (right-endpoint rectangle on the power-total W samples: latest W × elapsed
  interval, not trapezoid) and the cumulative inference energy spend, and
  tracks the device IP (board section) used for the litellm local-attribution
  rule; spend is attributed while the current services window carries a
  positive token delta (never an instant ``local_tok_s`` gate); only a tick
  where every metric-capable engine produced a measured idle delta (or no
  metric-capable engine is present) may discard pending pre-token energy —
  permanently metric-less engines are excluded from the idle denominator
  (first-sample, basis-switch, duplicate-stamp, transient missing-metrics
  and reset-guard ticks hold it for the next measured tick);
- ``note_services`` on the fast metrics feed — turns the agent's cumulative
  token counters into per-server rates (two-sample minimum, reset-guarded,
  windows computed from the metrics ``sampled_at`` stamps — the agent's
  scrape cadence, not HA scheduling jitter) and integrates the cumulative
  savings;
- ``set_pricing`` with the litellm deployment prices (fetched on the
  services cadence) — the cloud-side blend weighted by the ACTUAL
  prompt/completion ratio of the locally served models;
- ``set_fx`` with the USD→display rate — the cloud blend converts into
  the ENERGY PANEL's display currency; the price and the money math run
  display-currency end-to-end.

Pricing model:

- **Cache-aware pricing** — the cloud blend splits the prompt total (which
  INCLUDES the cached subset, vLLM semantics): the NEW prompt tokens ride at
  litellm's ``cache_creation_input_token_cost`` when declared, falling back
  to the per-new-input-token price when absent; the CACHED tokens ride at
  ``cache_read_input_token_cost`` when declared, falling back to the same
  input price when absent (LiteLLM's cost calculator applies both fallbacks).
  The attrs carry the effective prices actually used:
  ``cloud = (new·creation + cached·cache + completion·out) / tokens``.
- **Engines-only rollup** — litellm stays OUT of the token accounting:
  its records never become rates (the proxy is pure metadata — pricing +
  reachability), so the device-level derivations count detected engines
  only. The undercount when an engine (e.g. ollama) exposes no counters
  is accepted and documented — never guessed.
- **Two worlds** — real-time rates (``tok/s``, ``joules_per_token``, the
  real-time local display window / savings rate) may use the agent's live
  telemetry block (live decode/prefill rates) on the first sample; the
  authoritative totals (``spend_total``, ``savings_total``,
  ``local_lifetime``, decode lens, per-model local/cloud/saved totals)
  accrue ONLY from cumulative completed counters. Live tokens never feed
  totals and never double-count.
- **Per-model totals** — the per-server-per-model rows carry the agent's
  lifetime counters (``prompt``/``completion``/``cached``, reset-safe on
  the agent side). ``per_model_savings`` reports completion-accounted
  ``tokens``, ``saved_total``, ``local_total`` (paired energy spend
  allocated by model delta tokens) and ``cloud_total`` (display-currency
  cloud accrual at the model blend). ``saved_total`` is a TRUE ACCRUAL —
  ``saved_m += (cloud_display_m − accounting_marginal) × model_delta / 1e6``
  on paired windows, so model rows never contradict the device total.
- **The local price is a WINDOWED MARGINAL, never an instant ratio.**
  Pairing an instant power snapshot with a token-rate window mixes
  timescales — a power sample from one phase over a rate window of
  another — and yields prices that swing by orders of magnitude with no
  change in actual cost. The basis instead follows provider billing
  conventions (every token class billed on both sides): parity compares
  TOTAL cloud-$ vs TOTAL energy-$ over the same token population. So the
  local side pairs the SPEND accumulator's delta with the token delta of
  the SAME span: ``local_window = Δspend / (Δtokens / 1e6)`` — pure
  accumulator pairing, no instant W anywhere in the pricing path.
- **Honest windows.** Δtokens ≤ 0 (idle), Δspend ≤ 0 (nothing accrued yet
  — 0.0 would assert "tokens were free") or a non-finite pair ⇒ the window
  is ``None`` and the pairing references HOLD (the next window spans the
  gap; nothing leaks, nothing is carried as a stale display value).
- **Lifetime companion** — ``local_lifetime = ΣΔspend / (ΣΔtokens / 1e6)``
  accumulated over paired windows only: the honest conditional marginal
  (idle-only stretches never enter the denominator pairing).
- **Decode lens** — ``local_decode_window`` / ``local_decode_lifetime``
  pair the SAME Δspend against Δcompletion: a clearly labeled
  capacity-planning lens, never summed into parity or savings.
- ``joules_per_token`` is a raw physics indicator (instant W over window
  rate) — deliberately NOT the cost basis.

Everything is derived from runtime data: no model names, ports, prices or
counts are hardcoded; the units are physics (``JOULES_PER_KWH``) and the
panel's own currency.

Energy scope and split: ``energy_kwh`` integrates the onboard
``power_total`` reading (module/GPU rails — not wall power). The raw
``inference_kwh`` / ``idle_kwh`` accumulators classify that integral by the
same flow-attribution boundary as spend and are maintained independently of
price/cost-tracking; they conserve ``energy_kwh`` within a run.
:meth:`TokenEconomics.energy_cost` prices any kWh basis at the current
tariff for the optional full-cost-including-idle view — the token-marginal
local cost is unchanged.

Persistence: the three cumulative sensors (energy kWh, spend, savings) are
``RestoreEntity`` entities whose raw accumulators (including the raw
inference/idle split, plus the per-model ledger) ride
``extra_restore_state_data``; the integration rehydrates the engine from
HA's restore storage at setup and the values only ever grow within a run
(total sensors).

Idle semantics: every rate/price view stays ``None`` while no tokens flow —
``unknown`` renders in the UI, because a 0 would lie in statistics (an idle
device did NOT serve a single token at zero cost).
"""

from __future__ import annotations

import math
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from types import MappingProxyType
from typing import Any

from .const import JOULES_PER_KWH, MAX_INTEGRATION_GAP_SECONDS
from .litellm import DeploymentPrice, strip_display_suffixes

ServerKey = tuple[str, int]  # (kind, port) — mirrors services_coordinator.

# Contract-default display currency until the energy panel answers one.
DEFAULT_CURRENCY = "USD"

# The kind that stays OUT of the token accounting: its records are
# metadata only (pricing + reachability) and never become rates.
PROXY_KIND = "litellm"


@dataclass(frozen=True, slots=True)
class ModelRate:
    """One model's throughput + lifetime counters on one server.

    ``prompt``/``completion``/``cached`` are the agent's LIFETIME counters
    (reset-safe there); ``cached`` is a SUBSET of ``prompt`` (vLLM's
    prompt total includes the cache-hit source). ``tok_s`` is ``None`` when
    a live aggregate rate cannot be attributed to this model honestly
    (multi-model label-less live telemetry).
    """

    tok_s: float | None
    prompt: float
    completion: float
    cached: float


@dataclass(frozen=True, slots=True)
class ServerRate:
    """One server's derived rates (None-safe fields ride as zero only when
    measured — absence is represented by the record itself being gone)."""

    prompt_tps: float
    completion_tps: float
    total_tps: float
    models: dict[str, ModelRate]


@dataclass(frozen=True, slots=True)
class ServerTotals:
    """One engine's latest agent lifetime token counters.

    ``prompt`` / ``completion`` are the agent's reset-safe LIFETIME counters
    (``vllm:prompt_tokens_total`` / generation, etc.) for this (kind, port) —
    readable on the first valid metrics sample without waiting for a rate
    interval. The record disappears when the engine's metrics block vanishes
    or a reset-guard sample is rejected, and never regresses on same-basis
    out-of-order or duplicate samples (a timestamp-basis switch re-seeds it
    from the new sample).
    """

    prompt: float
    completion: float


@dataclass(frozen=True, slots=True)
class _PrevSample:
    when: float
    basis: str  # "sampled" (metrics stamp) | "arrival" (monotonic fallback)
    sampled_at: str | None  # the raw stamp, for identical-sample detection
    prompt: float
    completion: float
    models: Mapping[str, tuple[float, float, float]]


@dataclass(frozen=True, slots=True)
class _LiveSample:
    """One server's parsed live telemetry sample (display-only)."""

    decode_tps: float
    prefill_tps: float
    when: float
    basis: str  # "sampled" (live/metrics stamp) | "arrival" (monotonic now)
    stamp: str | None

    @property
    def tok_s(self) -> float:
        return self.decode_tps + self.prefill_tps


@dataclass(frozen=True, slots=True)
class _LivePrevSample:
    """Last accepted live sample of one timestamp basis for one server."""

    when: float
    stamp: str | None


@dataclass(frozen=True, slots=True)
class _LiveUpdate:
    """Result of observing one live sample: token delta + acceptance flag."""

    delta_tokens: float
    accepted: bool


@dataclass(frozen=True, slots=True)
class _ServerSample:
    """Normalised per-server metrics sample (counter or proxy record)."""

    key: ServerKey
    proxy: bool
    prompt: float | None
    completion: float | None
    when: float
    basis: str
    stamp: str | None
    models: Mapping[str, tuple[float, float, float]]
    live: _LiveSample | None

    @property
    def has_counters(self) -> bool:
        return self.prompt is not None and self.completion is not None


@dataclass(frozen=True, slots=True)
class _SampleDeltas:
    """Validated same-basis counter deltas for one sample interval."""

    prompt: float
    completion: float

    @property
    def tokens(self) -> float:
        return self.prompt + self.completion


class _LiveTracker:
    """Display-only live rates + same-``sampled_at`` spend pairing state.

    Kept separate from the authoritative accounting state: live samples feed
    only real-time display rates/windows and never touch cumulative totals.
    Previous live samples are tracked PER TIMESTAMP BASIS so epoch stamps and
    monotonic arrival fallbacks are never subtracted from each other; an
    out-of-order/stale sample never regresses a basis baseline or double
    counts.
    """

    def __init__(self) -> None:
        self.rates: dict[ServerKey, float] = {}
        self.prev: dict[ServerKey, dict[str, _LivePrevSample]] = {}
        self.spend_ref: float | None = None
        self.tokens_pending: float = 0.0
        self.window: float | None = None

    @property
    def active(self) -> bool:
        return sum(self.rates.values()) > 0.0

    def remove(self, key: ServerKey) -> None:
        self.rates.pop(key, None)
        self.prev.pop(key, None)

    def prune(self, seen: set[ServerKey]) -> None:
        for key in set(self.rates) - seen:
            self.rates.pop(key, None)
        for key in set(self.prev) - seen:
            self.prev.pop(key, None)

    def observe(self, key: ServerKey, sample: _LiveSample) -> _LiveUpdate:
        tok_s = sample.tok_s
        if not math.isfinite(tok_s):
            # Finite terms can still overflow (e.g. 1e308 + 1e308): reject the
            # malformed live sample instead of poisoning rates/windows.
            return _LiveUpdate(0.0, False)
        prev_by_basis = self.prev.get(key)
        previous = (
            prev_by_basis.get(sample.basis) if prev_by_basis is not None else None
        )
        if previous is not None and sample.when < previous.when:
            # Stale/out-of-order sample: ignore it entirely (never regress
            # the baseline or the displayed rate).
            return _LiveUpdate(0.0, False)
        delta = 0.0
        if previous is not None and sample.when > previous.when:
            delta = tok_s * (sample.when - previous.when)
            if not math.isfinite(delta):
                delta = 0.0  # honestly unknown flow, never an inf pending
        self.rates[key] = tok_s
        if previous is None or sample.when >= previous.when:
            self.prev.setdefault(key, {})[sample.basis] = _LivePrevSample(
                sample.when, sample.stamp
            )
        return _LiveUpdate(delta, True)

    def update_window(
        self, tokens_delta: float, spend_total: float, price_configured: bool
    ) -> bool:
        """Recompute the live display window; return True when it mutated."""
        if not self.active:
            changed = (
                self.window is not None
                or self.spend_ref is not None
                or self.tokens_pending != 0.0
                or bool(self.prev)
            )
            self.window = None
            self.spend_ref = None
            self.tokens_pending = 0.0
            self.prev.clear()
            return changed
        if not price_configured:
            changed = (
                self.window is not None
                or self.spend_ref is not None
                or self.tokens_pending != 0.0
            )
            self.window = None
            self.spend_ref = None
            self.tokens_pending = 0.0
            return changed
        changed = False
        pending = (
            tokens_delta if math.isfinite(tokens_delta) and tokens_delta > 0.0 else 0.0
        )
        if pending > 0.0:
            before_pending = self.tokens_pending
            self.tokens_pending += pending
            if not math.isfinite(self.tokens_pending):
                # Reset a wedged/non-finite pending accumulator so future ticks
                # can pair again instead of staying `inf` until idle.
                self.tokens_pending = 0.0
                changed = before_pending != 0.0 or self.window is not None
                self.window = None
                return changed
            changed = self.tokens_pending != before_pending
        if self.spend_ref is None:
            self.window = None
            self.spend_ref = spend_total
            return True  # spend_ref moved from None
        if self.tokens_pending <= 0.0:
            # No new live token flow on this tick (duplicate/unscraped
            # sample): keep the last paired live window while active instead
            # of wiping it to None.
            return changed
        delta_spend = spend_total - self.spend_ref
        if delta_spend <= 0.0:
            changed = changed or self.window is not None
            self.window = None  # honest unknown: no spend accrued yet
            return changed
        if not math.isfinite(delta_spend):
            changed = changed or self.window is not None
            self.window = None
            return changed
        marginal = delta_spend / (self.tokens_pending / 1_000_000.0)
        if not math.isfinite(marginal):
            changed = changed or self.window is not None
            self.window = None
            return changed
        had_pending = self.tokens_pending > 0.0
        changed = changed or had_pending or self.window != marginal
        self.window = marginal
        self.spend_ref = spend_total
        self.tokens_pending = 0.0
        return changed


@dataclass(frozen=True, slots=True)
class ModelPriceView:
    """One model's price row (cloud sensor attribute).

    ``usd_per_mtok_in`` / ``usd_per_mtok_out`` are the RAW declared input /
    output prices (``None`` when absent); ``usd_per_mtok`` is the
    actual-ratio blend. ``cloud_cache_usd_per_mtok`` and
    ``cloud_cache_creation_usd_per_mtok`` are the EFFECTIVE cache-read /
    cache-creation prices the blend ACTUALLY uses (input-price fallback
    when the deployment declares none; 0.0 when even input is absent);
    ``cached`` is the model's cached-token count across the counted engines.
    """

    local: bool
    usd_per_mtok_in: float | None
    usd_per_mtok_out: float | None
    usd_per_mtok: float | None  # the actual-ratio blend; None without counts
    cached: float
    cloud_cache_usd_per_mtok: float
    cloud_cache_creation_usd_per_mtok: float
    display_name: str = ""


def extract_power_total(power: Mapping[str, Any] | None) -> float | None:
    """The power section's total W (canonical ``total_w``, legacy ``tot``)."""
    if not isinstance(power, Mapping):
        return None
    total = _number(power.get("total_w"))
    if total is not None:
        return total
    legacy = power.get("tot")
    if isinstance(legacy, Mapping):
        return _number(legacy.get("power"))
    return None


def extract_device_ip(board: Mapping[str, Any] | None) -> str | None:
    """The board section's LAN IPv4 (the agent serves it; never hardcoded)."""
    if not isinstance(board, Mapping):
        return None
    ip = board.get("ip")
    return ip if isinstance(ip, str) and ip else None


def _number(value: Any) -> float | None:
    """Parse a finite number (bool excluded) without raising.

    JSON permits arbitrary-precision integers; ``float(value)`` can raise
    ``OverflowError`` on huge ints, so the conversion is guarded alongside
    bool/type/non-finite rejection.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        number = float(value)
    except OverflowError, TypeError, ValueError:
        return None
    return number if math.isfinite(number) else None


def _sample_epoch(sampled_at: Any) -> float | None:
    """Parse a metrics ``sampled_at`` ISO stamp into epoch seconds.

    The agent writes tz-aware UTC ISO stamps; a naive stamp is read as UTC.
    Unparseable/missing → ``None`` (the caller falls back to arrival time).
    """
    if not isinstance(sampled_at, str) or not sampled_at:
        return None
    try:
        parsed = datetime.fromisoformat(sampled_at)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.timestamp()
    except OverflowError, OSError, ValueError:
        return None


class TokenEconomics:
    """The derived-economics state of one device (see module docstring)."""

    def __init__(self) -> None:
        self._rates: dict[ServerKey, ServerRate] = {}
        self._totals: dict[ServerKey, ServerTotals] = {}
        self._prev: dict[ServerKey, _PrevSample] = {}
        self._device_ip: str | None = None
        self._current_w: float | None = None
        self._prices: tuple[DeploymentPrice, ...] = ()
        self._prices_set = False
        self._proxy_host: str | None = None
        self._proxy_is_local: bool | None = None
        self._energy_kwh = 0.0
        # Raw energy split (independent of price/cost-tracking): energy
        # integrated while token flow was attributed to inference vs idle.
        # The two together conserve ``_energy_kwh`` within a run.
        self._inference_kwh = 0.0
        self._idle_kwh = 0.0
        self._spend_total = 0.0
        self._spend_known = False
        self._savings_total = 0.0
        self._savings_known = False
        self._restored_from_storage = False
        # the per-model ACCRUED ledger (signed, display currency)
        # — fed on the same tick with the same guards as the device total.
        self._model_saved: dict[str, float] = {}
        # Per-model COMPLETED accounting accumulators (paired windows only):
        # local energy cost allocated proportionally to the model's delta
        # tokens and display-currency cloud accrual at the model blend.
        self._model_local: dict[str, float] = {}
        self._model_cloud: dict[str, float] = {}
        self._last_power: float | None = None
        # Whether the current services window served tokens (drives energy
        # spend attribution) and energy integrated before the first token
        # report of that window (flushed on the next serving services tick).
        self._tokens_flowing = False
        self._unattributed_kwh = 0.0
        # Servers that have ever produced a valid metrics block: they can
        # prove idleness (and transient missing-metrics gaps hold), while
        # permanently metric-less engines stay out of the idle denominator.
        self._metric_capable: set[ServerKey] = set()
        # Servers that have ever produced a valid live block: a missing live
        # block on such an engine cannot prove idleness (frozen counters while
        # generating look identical to idle), so it holds flow/pending energy.
        self._live_capable: set[ServerKey] = set()
        # the windowed-marginal pairing state. The spend
        # accumulator (note_telemetry) is the ONLY energy→money bridge;
        # each services tick tries to close a window pairing the tokens
        # served since the last successful pairing with the spend accrued
        # over the SAME span. References advance only on a successful
        # pairing — an unpairable tick holds them, so no spend chunk ever
        # leaks out of the pairing (Σ paired Δspend == the accumulator's
        # delta since the first paired window) and nothing is carried as a
        # stale display value.
        self._win_spend_ref: float | None = None
        self._win_tokens_pending: float = 0.0
        self._win_completion_pending: float = 0.0
        self._model_pending: dict[str, float] = {}
        self._accounting_window: float | None = None
        self._window_tokens: float | None = None
        self._decode_window: float | None = None
        # Live (real-time) world: per-server live token rates + sampled_at
        # stamps, and a display-only window pairing spend delta against the
        # live token flow over the same sampled_at span. Never touches the
        # cumulative accounting accumulators above.
        self._live = _LiveTracker()
        self._lifetime_spend: float = 0.0
        self._lifetime_tokens: float = 0.0
        self._lifetime_completion: float = 0.0
        # the price is the ENERGY PANEL's, already in the display
        # currency; the FX row converts the USD cloud prices into it.
        self.price_per_kwh: float | None = None
        self.price_source: str | None = None  # "static" | "entity" | "cost" | None
        self.currency = DEFAULT_CURRENCY
        self.fx_rate: float | None = None
        self.fx_source: str | None = None
        self.fx_updated: str | None = None
        self.cost_tracking = True

    # -- configuration ------------------------------------------------------

    def configure(
        self,
        *,
        price_per_kwh: float | None,
        price_source: str | None,
        cost_tracking: bool,
        currency: str,
    ) -> None:
        """Bind the energy-panel price row + display currency + toggle.

        The price arrives ALREADY in the display currency (the panel's own
        pricing source); a non-positive/garbage price is unknown (``None``)
        — the money sensors then render ``None``, never a fake zero.
        """
        # Capture a resolvable spread before the toggle flips off.
        self._refresh_savings_known()
        self.price_per_kwh = (
            price_per_kwh if price_per_kwh is not None and price_per_kwh > 0 else None
        )
        self.price_source = price_source if self.price_per_kwh is not None else None
        if self.price_per_kwh is not None:
            self._spend_known = True
        self.cost_tracking = cost_tracking
        if isinstance(currency, str) and currency.strip():
            self.currency = currency.strip()
        self._refresh_savings_known()

    def set_fx(
        self, rate: float | None, source: str | None, updated: str | None
    ) -> None:
        """Bind the USD→display rate row (``None`` rate = unresolvable —
        the cloud side stays unknown, savings render ``None``)."""
        self.fx_rate = rate if rate is not None and rate > 0 else None
        self.fx_source = source if self.fx_rate is not None else None
        self.fx_updated = updated if self.fx_rate is not None else None
        self._refresh_savings_known()

    def restore(
        self,
        *,
        energy_kwh: float | None,
        spend_total: float | None,
        savings_total: float | None,
        inference_kwh: float | None = None,
        idle_kwh: float | None = None,
        model_saved: Mapping[str, Any] | None = None,
        model_local: Mapping[str, Any] | None = None,
        model_cloud: Mapping[str, Any] | None = None,
    ) -> None:
        """Rehydrate the cumulative totals from the entities' last states.

        Savings are SIGNED — watts that cost more than the cloud equivalent
        is a net loss, and a restart must not silently erase it. Savings
        therefore accept ANY finite value (negatives AND zero included);
        energy and spend can never be negative (energy money), so they
        take finite NON-NEGATIVE values — zero is the honest start.
        Garbage (non-finite) is ignored; the first run starts at zero.

        ``model_saved`` restores the per-model accrued ledger
        (exact for valid entries; garbage entries — non-finite numbers,
        empty/odd keys — are skipped). OLD blobs lack the key entirely:
        the map starts empty and the ledger accrues FORWARD from there.

        Known/unknown semantics: a ``None`` argument means "not known" and
        leaves the accumulator/flag untouched; a real ``0.0`` marks the
        value known. Restoring spend shifts an already-established pairing
        baseline by the same delta so rehydrated totals never leak into the
        next window's Δspend.

        ``inference_kwh`` / ``idle_kwh`` are the raw energy split and are
        only restored alongside a valid ``energy_kwh``. The split is
        normalized to conserve ``energy_kwh`` exactly: a valid inference
        value is clamped to ``[0, energy]`` and idle becomes its complement
        (vice versa when only idle is present); an old blob with neither key
        classifies the restored backlog as idle. The split accrues forward
        from there.
        """
        restored_energy = (
            energy_kwh
            if energy_kwh is not None and math.isfinite(energy_kwh) and energy_kwh >= 0
            else None
        )
        if restored_energy is not None:
            self._energy_kwh = restored_energy
        restored_inference = (
            inference_kwh
            if inference_kwh is not None
            and math.isfinite(inference_kwh)
            and inference_kwh >= 0
            else None
        )
        restored_idle = (
            idle_kwh
            if idle_kwh is not None and math.isfinite(idle_kwh) and idle_kwh >= 0
            else None
        )
        if restored_energy is not None:
            if restored_inference is not None:
                inference = min(restored_inference, restored_energy)
                self._inference_kwh = inference
                self._idle_kwh = max(restored_energy - inference, 0.0)
            elif restored_idle is not None:
                idle = min(restored_idle, restored_energy)
                self._idle_kwh = idle
                self._inference_kwh = max(restored_energy - idle, 0.0)
            else:
                # Legacy blob: no split keys — keep the total conserved by
                # classifying the restored backlog as idle.
                self._inference_kwh = 0.0
                self._idle_kwh = restored_energy
        if spend_total is not None and math.isfinite(spend_total) and spend_total >= 0:
            delta = spend_total - self._spend_total
            self._spend_total = spend_total
            self._spend_known = True
            if self._win_spend_ref is not None:
                self._win_spend_ref += delta
        if savings_total is not None and math.isfinite(savings_total):
            self._savings_total = savings_total
            self._savings_known = True
        self._restore_model_map(model_saved, self._model_saved)
        self._restore_model_map(model_local, self._model_local)
        self._restore_model_map(model_cloud, self._model_cloud)

    @staticmethod
    def _restore_model_map(
        raw: Mapping[str, Any] | None, target: dict[str, float]
    ) -> None:
        """Copy a stored per-model accumulator map (valid finite rows only)."""
        if not raw:
            return
        for name, value in raw.items():
            if not isinstance(name, str) or not name.strip():
                continue
            number = _number(value)
            if number is not None:
                target[name] = number

    def persisted_state(self) -> dict[str, Any]:
        """Raw accumulators for ``RestoreEntity.extra_restore_state_data``.

        Independent of display gating: unknown values stay ``None`` while a
        real ``0.0`` round-trips as ``0.0``, and a cost-tracking-off display
        (``None``) still persists the raw totals for the next toggle.
        """
        savings_known = self._savings_known or (
            self.cost_tracking
            and (
                self.savings_rate is not None
                or self._accounting_savings_rate is not None
            )
        )
        return {
            "energy_kwh": self._energy_kwh,
            "inference_kwh": self._inference_kwh,
            "idle_kwh": self._idle_kwh,
            "spend_total": self._spend_total if self._spend_known else None,
            "savings_total": self._savings_total if savings_known else None,
            "model_saved": dict(self._model_saved),
            "model_local": dict(self._model_local),
            "model_cloud": dict(self._model_cloud),
        }

    def mark_restored_from_storage(self) -> None:
        """Mark setup-time restore done (entity-added restore skips)."""
        self._restored_from_storage = True

    @property
    def restored_from_storage(self) -> bool:
        """True once the setup-time restore has run."""
        return self._restored_from_storage

    @property
    def model_saved(self) -> Mapping[str, float]:
        """The per-model accrued ledger (read-only view)."""
        return MappingProxyType(self._model_saved)

    @property
    def model_local(self) -> Mapping[str, float]:
        """Per-model completed local-energy accruals (read-only view)."""
        return MappingProxyType(self._model_local)

    @property
    def model_cloud(self) -> Mapping[str, float]:
        """Per-model completed cloud accruals (display currency, read-only)."""
        return MappingProxyType(self._model_cloud)

    def _refresh_savings_known(self) -> None:
        """Mark the savings accumulator known once the spread resolves."""
        if self.cost_tracking and (
            self.savings_rate is not None or self._accounting_savings_rate is not None
        ):
            self._savings_known = True

    @property
    def _accounting_savings_rate(self) -> float | None:
        """Accounting marginal spread (never the live display marginal)."""
        cloud = self.cloud_per_mtok
        local = self._accounting_window
        if cloud is None or local is None:
            return None
        return cloud - local

    # -- telemetry tick -------------------------------------------------------

    def reset_telemetry_baseline(self) -> None:
        """Drop the power-integration anchor after an unavailable/stale gap.

        Only the power anchor (``_last_power`` / ``_current_w``) is cleared:
        the next available snapshot re-seeds the baseline without integrating
        the outage gap into energy or spend. Pending pre-token energy
        (``_unattributed_kwh``) and the flow flag survive the reset so an
        outage interrupting a serving window cannot drop already-integrated
        energy from spend — it rides to the next measured services tick.
        """
        self._last_power = None
        self._current_w = None

    def _telemetry_state(self) -> tuple[Any, ...]:
        """Everything an entity reads that ``note_telemetry`` may change."""
        return (
            self._device_ip,
            self._current_w,
            self._energy_kwh,
            self._inference_kwh,
            self._idle_kwh,
            self._spend_total,
            self._unattributed_kwh,
        )

    def note_telemetry(self, sections: Mapping[str, Any] | None, now: float) -> bool:
        """One telemetry tick: right-endpoint energy integration + spend attribution.

        The energy integral uses the latest power-total W sample × elapsed
        interval (right-endpoint rectangle), matching the documented math.
        The raw energy split (inference vs idle) is maintained regardless of
        price/cost-tracking: energy integrated while token flow is attributed
        to ``inference_kwh`` and idle energy to ``idle_kwh``; idle energy
        pending the next measured window rides ``_unattributed_kwh`` and is
        moved to inference when that window flushes (the same attribution
        boundary as spend). Returns True when a value read by an entity
        changed (so a suppressed equal-snapshot refresh can still nudge
        economics listeners).
        """
        before = self._telemetry_state()
        if not isinstance(sections, Mapping):
            sections = {}
        self._device_ip = extract_device_ip(sections.get("board"))
        total_w = extract_power_total(sections.get("power"))
        self._current_w = total_w
        if total_w is None:
            self._last_power = None
            return before != self._telemetry_state()
        previous = self._last_power
        self._last_power = now
        if previous is None:
            return before != self._telemetry_state()
        delta = now - previous
        if delta <= 0.0 or delta > MAX_INTEGRATION_GAP_SECONDS:
            return before != self._telemetry_state()
        kwh = total_w * delta / JOULES_PER_KWH
        self._energy_kwh += kwh
        priced = self.cost_tracking and self.price_per_kwh is not None
        if not priced:
            # Pending spend attribution is meaningless without a tariff:
            # clear it so a later tariff never flushes pre-priced idle energy
            # into spend. The raw split still classifies by flow state.
            self._unattributed_kwh = 0.0
        if self._tokens_flowing:
            # Inference attribution rides the current services window's token
            # flow, not an instantaneous rate or the pairing accumulator.
            # Display currency end-to-end.
            self._inference_kwh += kwh
            if priced:
                assert self.price_per_kwh is not None
                self._spend_total += kwh * self.price_per_kwh
        else:
            self._idle_kwh += kwh
            if priced:
                self._unattributed_kwh += kwh
        return before != self._telemetry_state()

    # -- services tick ---------------------------------------------------------

    def note_services(
        self, servers: Sequence[tuple[ServerKey, Mapping[str, Any] | None]], now: float
    ) -> bool:
        """One metrics-feed tick: per-server rates + savings integration.

        ``servers`` pairs each (kind, port) with its record's ``metrics``
        block (or ``None``). Rates need two consecutive samples; a counter
        that fell (engine restart) discards the interval — the rate is
        ``None`` until the next clean pair (reset guard).

        The rate window comes from the metrics ``sampled_at`` stamps (the
        agent's scrape cadence — HA scheduling jitter must not leak into
        tok/s); an identical stamp means the feed saw no new scrape and the
        sample is skipped entirely. Arrival time (the ``now`` monotonic) is
        the fallback when no stamp is parseable.

        litellm-kind records are SKIPPED entirely (the proxy left the token
        accounting — engines-only rollup; a metrics block on a litellm record
        from an older agent never becomes rates).

        The tick's token/completion deltas also feed the windowed-marginal
        pairing (:meth:`_pair_window`) — the savings and per-model ledger
        accrue on successful pairings, not on raw ticks. Live telemetry rides
        an isolated display-only tracker (:class:`_LiveTracker`).
        """
        samples = [_normalise_server(key, metrics, now) for key, metrics in servers]
        seen = {sample.key for sample in samples}
        deltas: dict[ServerKey, float] = {}
        # A "measured window delta" needs a previous sample on the same basis
        # and a non-reset-guard interval. A tick is authoritative idle ONLY
        # when EVERY metric-capable engine produced a measured delta, the
        # device-summed token delta is 0.0, and no live-capable engine is
        # missing its live block (`not live_block_missing`) — first-sample,
        # basis-switch,
        # duplicate-stamp, transient missing-metrics and reset-guard engines
        # cannot prove idleness, so the tick holds pending pre-token energy
        # and the flow flag for the next measured tick. Permanently metric-less
        # engines are excluded; zero metric-capable engines (no engines /
        # proxy-only) is authoritative idle.
        metric_engines = 0
        measured_count = 0
        live_block_missing = False
        completion_delta = 0.0
        # the per-model token deltas of THIS window — only for models the
        # previous sample already carried (a model appearing mid-run has no
        # window delta; its tokens stay device-side only — a documented
        # residue class, never a lifetime-counter guess).
        model_deltas: dict[str, float] = {}
        # Live-world token flow over the current sampled_at span (display
        # pairing only — never the cumulative accounting accumulators).
        live_tokens_delta = 0.0
        # True when this tick actually consumed a NEW scrape (or dropped a
        # vanished server's state): the caller uses it to skip the fast-feed
        # listener nudge on duplicate-stamp ticks that changed nothing.
        consumed = False
        for sample in samples:
            key = sample.key
            if sample.proxy:
                # pure metadata — never rates, never deltas.
                if (
                    key in self._rates
                    or key in self._totals
                    or key in self._prev
                    or key in self._live.rates
                    or key in self._live.prev
                ):
                    consumed = True
                self._rates.pop(key, None)
                self._totals.pop(key, None)
                self._prev.pop(key, None)
                self._live.remove(key)
                continue
            if not sample.has_counters:
                # Previously measured engines hold on a transient scan gap;
                # permanently metric-less engines stay out of the denominator.
                if key in self._metric_capable:
                    metric_engines += 1
                if (
                    key in self._rates
                    or key in self._totals
                    or key in self._prev
                    or key in self._live.rates
                    or key in self._live.prev
                ):
                    consumed = True
                self._rates.pop(key, None)
                self._totals.pop(key, None)
                self._prev.pop(key, None)
                self._live.remove(key)
                continue
            self._metric_capable.add(key)
            metric_engines += 1
            previous = self._prev.get(key)
            if (
                previous is not None
                and previous.basis == sample.basis
                and sample.when < previous.when
            ):
                # Out-of-order/stale sample: ignore it entirely BEFORE any
                # baseline mutation so it can never regress `_prev` and
                # double-count the next completed delta.
                continue
            if (
                sample.stamp is not None  # only a STAMP can prove "no new sample"
                and previous is not None
                and previous.basis == sample.basis
                and previous.sampled_at == sample.stamp
            ):
                continue  # identical stamp: nothing new since the last tick
            if sample.live is None:
                if key in self._live_capable:
                    live_block_missing = True
            else:
                self._live_capable.add(key)
            consumed = True  # a fresh scrape landed for this engine
            live_tokens_delta += self._observe_live_sample(sample)
            assert sample.prompt is not None and sample.completion is not None
            sample_deltas = self._sample_deltas(sample, previous)
            if self._interval_invalid(sample, previous, sample_deltas):
                # Reset-guard sample: the interval is discarded, so the
                # lifetime totals drop to unknown alongside the rate.
                self._totals.pop(key, None)
            else:
                self._totals[key] = ServerTotals(
                    prompt=sample.prompt,
                    completion=sample.completion,
                )
            self._prev[key] = _PrevSample(
                when=sample.when,
                basis=sample.basis,
                sampled_at=sample.stamp,
                prompt=sample.prompt,
                completion=sample.completion,
                models=sample.models,
            )
            measured, d_tokens, d_completion, deltas_by_model = (
                self._observe_accounting_sample(sample, previous, sample_deltas)
            )
            if measured:
                measured_count += 1
                deltas[key] = d_tokens
                completion_delta += d_completion
                for name, delta_model in deltas_by_model.items():
                    merged = model_deltas.get(name, 0.0) + delta_model
                    if math.isfinite(merged):
                        model_deltas[name] = merged
            if sample.live is None:
                if measured and previous is not None:
                    delta = sample.when - previous.when
                    self._rates[key] = _server_rate(
                        prompt_tps=(sample.prompt - previous.prompt) / delta,
                        completion_tps=(sample.completion - previous.completion)
                        / delta,
                        previous=previous,
                        prompt=sample.prompt,
                        completion=sample.completion,
                        models=sample.models,
                        delta=delta,
                    )
                else:
                    self._rates.pop(key, None)  # first sample / basis switch / reset
        for key in set(self._rates) | set(self._prev) | set(self._totals):
            if key not in seen:
                consumed = True
                self._rates.pop(key, None)
                self._totals.pop(key, None)
                self._prev.pop(key, None)
        if set(self._live.rates) - seen or set(self._live.prev) - seen:
            consumed = True
        self._live.prune(seen)
        if not self._metric_capable <= seen:
            consumed = True
        if not self._live_capable <= seen:
            consumed = True
        self._metric_capable.intersection_update(seen)
        self._live_capable.intersection_update(seen)
        # Engines-only rollup — every counted rate IS an engine (the proxy
        # never enters), so the device-level integration sums all deltas with
        # no proxy de-dup.
        tokens_delta = sum(deltas.values())
        live_active = self._live.active
        price = self.price_per_kwh
        configured = self.cost_tracking and price is not None
        # Establish the accounting pairing baseline BEFORE flushing pre-token
        # energy into spend, so flushed kWh is paired with the next completed
        # window instead of becoming an excluded baseline.
        if configured and self._win_spend_ref is None:
            self._win_spend_ref = self._spend_total
        # Attribute any pre-first-token energy in this services window to
        # spend before closing the pairing window. Only an authoritative
        # measured-idle tick (every metric-capable engine produced a measured
        # delta and the device-summed token delta is 0.0, or no metric-capable
        # engine is present) may discard pending pre-token energy and close
        # the flow state; first-sample, basis-switch and partially-fresh/stale
        # engine ticks hold both for the next measured tick (which flushes on
        # a positive token delta). Live token flow also sets the flow flag and
        # flushes pending pre-token energy so energy during generation is
        # preserved.
        all_measured = measured_count == metric_engines
        authoritative_idle = all_measured and not live_block_missing
        split_before = (self._inference_kwh, self._idle_kwh)
        if not configured:
            self._unattributed_kwh = 0.0
        if tokens_delta > 0.0 or live_active:
            if configured:
                self._flush_unattributed(price)
            else:
                self._unattributed_kwh = 0.0
            self._tokens_flowing = True
        elif authoritative_idle:
            # Any still-pending window tokens flush pre-token energy before
            # the idle state closes the flow flag.
            if configured and self._win_tokens_pending > 0.0:
                self._flush_unattributed(price)
            else:
                self._unattributed_kwh = 0.0
            self._tokens_flowing = False
        if split_before != (self._inference_kwh, self._idle_kwh):
            consumed = True
        # Flow tracking + the raw energy split are independent of price and
        # cost-tracking; only the spend accrual inside the flush is priced.
        # A previously live-capable engine whose live block is missing cannot
        # prove idle: neither `_tokens_flowing` nor `_unattributed_kwh` changes
        # on this tick (pending energy flushes on tokens/completion or a real
        # live `tok_s == 0` observation).
        # Close (or honestly decline) this tick's marginal-cost window —
        # the savings/ledger accruals ride the pairing, not the raw tick,
        # so Σ savings == cloud$−energy$ over the same tokens.
        if self._pair_window(tokens_delta, completion_delta, model_deltas):
            consumed = True
        if self._live.update_window(live_tokens_delta, self._spend_total, configured):
            consumed = True
        return consumed

    def _flush_unattributed(self, price: float | None) -> None:
        """Move pending idle energy to inference (and spend when priced).

        The raw kWh split is maintained regardless of pricing; only the
        money accrual is gated on ``price`` (already None when cost tracking
        is off or the tariff is unresolved).
        """
        pending = self._unattributed_kwh
        self._unattributed_kwh = 0.0
        if pending <= 0.0:
            return
        self._idle_kwh = max(0.0, self._idle_kwh - pending)
        self._inference_kwh += pending
        if price is not None and self.cost_tracking:
            self._spend_total += pending * price

    def _observe_live_sample(self, sample: _ServerSample) -> float:
        """Feed one normalised sample's live block (display-only path)."""
        key = sample.key
        live = sample.live
        if live is None:
            self._live.remove(key)
            return 0.0
        update = self._live.observe(key, live)
        if update.accepted:
            self._rates[key] = _live_server_rate(
                prompt_tps=live.prefill_tps,
                completion_tps=live.decode_tps,
                counts=sample.models,
            )
        return update.delta_tokens

    @staticmethod
    def _sample_deltas(
        sample: _ServerSample, previous: _PrevSample | None
    ) -> _SampleDeltas | None:
        """Validated same-basis counter deltas, or ``None``.

        ``None`` means the interval is not comparable/valid: first sample or
        timestamp-basis switch (no same-basis baseline) or a reset-guard
        failure (non-positive interval, falling/non-finite counter delta, or
        finite deltas whose sum overflows to inf — e.g. 1e308 + 1e308).
        """
        if previous is None or previous.basis != sample.basis:
            return None
        assert sample.prompt is not None and sample.completion is not None
        delta = sample.when - previous.when
        d_prompt = sample.prompt - previous.prompt
        d_completion = sample.completion - previous.completion
        if (
            delta <= 0.0
            or d_prompt < 0.0
            or d_completion < 0.0
            or not math.isfinite(d_prompt)
            or not math.isfinite(d_completion)
            or not math.isfinite(d_prompt + d_completion)
        ):
            return None
        return _SampleDeltas(prompt=d_prompt, completion=d_completion)

    @staticmethod
    def _interval_invalid(
        sample: _ServerSample,
        previous: _PrevSample | None,
        deltas: _SampleDeltas | None,
    ) -> bool:
        """True when a same-basis sample's interval fails the reset guard.

        ``deltas`` is the precomputed :meth:`_sample_deltas` result so the
        delta arithmetic runs once per sample. First sample and timestamp-
        basis switch are not invalid.
        """
        return (
            previous is not None and previous.basis == sample.basis and deltas is None
        )

    def _observe_accounting_sample(
        self,
        sample: _ServerSample,
        previous: _PrevSample | None,
        deltas: _SampleDeltas | None,
    ) -> tuple[bool, float, float, dict[str, float]]:
        """Compute one sample's completed-counter delta (accounting path)."""
        if previous is None or deltas is None:
            return False, 0.0, 0.0, {}
        model_deltas: dict[str, float] = {}
        for name, (p_now, c_now, _cached) in sample.models.items():
            previous_counts = previous.models.get(name)
            if previous_counts is None:
                continue  # new model this window: no window delta
            d_model = (p_now + c_now) - (previous_counts[0] + previous_counts[1])
            if not math.isfinite(d_model):
                continue  # per-model sum overflow: drop this model's delta
            if d_model > 0.0:
                model_deltas[name] = model_deltas.get(name, 0.0) + d_model
        return True, deltas.tokens, deltas.completion, model_deltas

    def _pair_window(
        self,
        tokens_delta: float,
        completion_delta: float,
        model_deltas: Mapping[str, float],
    ) -> bool:
        """try to close a windowed-marginal-cost window.

        The current window is recomputed per tick (a stale number is never
        carried): ``local_window = Δspend / (Δtokens / 1e6)`` where Δspend
        is the spend accumulator's delta since the last SUCCESSFUL pairing
        and Δtokens the token deltas served over the same span. Pairing
        needs BOTH sides measurable:

        - money side not configured (tracking off / no price) ⇒ frozen,
          nothing accumulates (no stale pending pairs with later energy);
        - spend baseline unset (defensive — :meth:`note_services` seeds it
          before flushing pre-token energy) ⇒ establishes the baseline
          while STILL accumulating that tick's tokens/model deltas (never
          dropped);
        - Δtokens ≤ 0 (idle window) or Δspend ≤ 0 (no energy accrued yet —
          0.0 would assert the tokens were free) ⇒ ``None`` and the
          references HOLD: the next window spans the gap, so the pairing
          sum equals the accumulator's delta exactly (conservation);
        - Δspend < 0 (a restore anomaly) is covered by the ≤ 0 guard;
        - non-finite inputs/outputs ⇒ ``None`` (house guard).

        On a pair: the references advance, the lifetime accumulators take
        (Δspend, Δtokens, Δcompletion), the decode lens resolves when the
        window served completions, the per-model local/cloud/saved totals
        flush their pending deltas at this window's accounting marginal, and
        the savings accrue ``(cloud − marginal) × Δtokens / 1e6`` — summed
        over pairings that is exactly total cloud-$ minus total energy-$ on
        the same tokens. Display live tokens never enter this pairing.
        """
        changed = (
            self._accounting_window is not None
            or self._window_tokens is not None
            or self._decode_window is not None
        )
        self._accounting_window = None
        self._window_tokens = None
        self._decode_window = None
        if not self.cost_tracking or self.price_per_kwh is None:
            return changed
        # Accumulate BEFORE the baseline check: the first gated tick still
        # carries real token/model deltas that belong to the next pairing.
        # Mirror _LiveTracker.update_window: reject malformed incoming deltas
        # BEFORE accumulating so prior finite pending survives, and only
        # reset an accumulator that is itself already non-finite (defensive).
        if not math.isfinite(self._win_tokens_pending):
            changed = changed or self._win_tokens_pending != 0.0
            self._win_tokens_pending = 0.0
            return changed
        if not math.isfinite(tokens_delta):
            # Device-sum overflow tick (finite per-engine deltas summing to
            # inf): skip the malformed tick whole so prior finite pending
            # tokens/completions/model deltas survive and the spend baseline
            # holds (no reset path consumes spend).
            return changed
        if tokens_delta > 0.0:
            pending_tokens = self._win_tokens_pending + tokens_delta
            if (
                math.isfinite(pending_tokens)
                and pending_tokens != self._win_tokens_pending
            ):
                self._win_tokens_pending = pending_tokens
                changed = True
        if not math.isfinite(self._win_completion_pending):
            if self._win_completion_pending != 0.0:
                changed = True
            self._win_completion_pending = 0.0
        incoming_completion = (
            completion_delta
            if math.isfinite(completion_delta) and completion_delta > 0.0
            else 0.0
        )
        pending_completion = self._win_completion_pending + incoming_completion
        if (
            math.isfinite(pending_completion)
            and pending_completion != self._win_completion_pending
        ):
            self._win_completion_pending = pending_completion
            changed = True
        for name, delta_model in model_deltas.items():
            if not math.isfinite(delta_model) or delta_model <= 0.0:
                continue
            base = self._model_pending.get(name, 0.0)
            if not math.isfinite(base):
                base = 0.0
            pending_model = base + delta_model
            # A finite pair overflowing the accumulator keeps the finite
            # base (the malformed delta is skipped, never prior pending).
            if math.isfinite(pending_model) and pending_model != base:
                self._model_pending[name] = pending_model
                changed = True
        if self._win_spend_ref is None:
            # Defensive fallback: note_services seeds the baseline before the
            # pre-token flush, so this only guards direct callers.
            self._win_spend_ref = self._spend_total
            return True
        delta_spend = self._spend_total - self._win_spend_ref
        if self._win_tokens_pending <= 0.0 or delta_spend <= 0.0:
            return changed  # honest unknown: nothing to pair; references hold
        if not (math.isfinite(delta_spend) and math.isfinite(self._win_tokens_pending)):
            return changed
        marginal = delta_spend / (self._win_tokens_pending / 1_000_000.0)
        if not math.isfinite(marginal):
            return changed
        split_tokens = self._win_tokens_pending
        self._win_spend_ref = self._spend_total
        self._accounting_window = marginal
        self._window_tokens = split_tokens
        lifetime_spend = self._lifetime_spend + delta_spend
        if math.isfinite(lifetime_spend):
            self._lifetime_spend = lifetime_spend
        lifetime_tokens = self._lifetime_tokens + split_tokens
        if math.isfinite(lifetime_tokens):
            self._lifetime_tokens = lifetime_tokens
        lifetime_completion = self._lifetime_completion + self._win_completion_pending
        if math.isfinite(lifetime_completion):
            self._lifetime_completion = lifetime_completion
        if self._win_completion_pending > 0.0:
            decode = delta_spend / (self._win_completion_pending / 1_000_000.0)
            if math.isfinite(decode):
                self._decode_window = decode
        paired_tokens = self._win_tokens_pending
        self._win_tokens_pending = 0.0
        self._win_completion_pending = 0.0
        pending_models = dict(self._model_pending)
        self._model_pending.clear()
        self._accrue_model_totals(
            pending_models,
            marginal=marginal,
            delta_spend=delta_spend,
            paired_tokens=split_tokens,
        )
        cloud_display = self.cloud_per_mtok
        if cloud_display is not None:
            savings = cloud_display - marginal
            accrued = savings * (paired_tokens / 1_000_000.0)
            if math.isfinite(savings) and math.isfinite(accrued):
                total_savings = self._savings_total + accrued
                if math.isfinite(total_savings):
                    self._savings_total = total_savings
            self._savings_known = True
        return True

    def _accrue_model_totals(
        self,
        model_deltas: Mapping[str, float],
        *,
        marginal: float,
        delta_spend: float,
        paired_tokens: float,
    ) -> None:
        """Flush the paired window's per-model completed totals.

        Completion-accounted only: ``local_total`` allocates the paired
        window's energy spend proportionally to each model's delta tokens;
        ``cloud_total`` accrues the display-currency cloud cost at the
        model's litellm blend; ``saved_total`` is ``cloud − local`` (the
        signed ledger). A model whose cloud side cannot resolve (no local
        priced deployment or no FX) still receives its local energy
        allocation while cloud/saved stay honestly absent (None on the row)
        — the documented unpriced/totals-only residue.
        """
        fx = self.fx_rate
        for name, d_model in model_deltas.items():
            if paired_tokens > 0.0:
                # Divide before multiplying so a finite quotient is not lost
                # to an intermediate product overflow.
                local_delta = delta_spend * (d_model / paired_tokens)
                if math.isfinite(local_delta):
                    local_total = self._model_local.get(name, 0.0) + local_delta
                    if math.isfinite(local_total):
                        self._model_local[name] = local_total
            row = self._price_for_engine_model(name)
            blend = row.usd_per_mtok if row is not None and row.local else None
            if blend is None or fx is None:
                continue
            per_million = d_model / 1_000_000.0
            cloud_delta = (blend * fx) * per_million
            saved_delta = (blend * fx - marginal) * per_million
            if math.isfinite(cloud_delta):
                cloud_total = self._model_cloud.get(name, 0.0) + cloud_delta
                if math.isfinite(cloud_total):
                    self._model_cloud[name] = cloud_total
            if math.isfinite(saved_delta):
                saved_total = self._model_saved.get(name, 0.0) + saved_delta
                if math.isfinite(saved_total):
                    self._model_saved[name] = saved_total

    def set_pricing(
        self,
        prices: tuple[DeploymentPrice, ...] | None,
        *,
        proxy_host: str | None = None,
        proxy_is_local: bool | None = None,
    ) -> None:
        """Bind the litellm deployment prices (``None`` clears them)."""
        self._prices = prices if prices is not None else ()
        self._prices_set = prices is not None
        if prices is None:
            self._proxy_host = None
            self._proxy_is_local = None
        else:
            self._proxy_host = proxy_host
            self._proxy_is_local = proxy_is_local
        self._refresh_savings_known()

    @property
    def device_ip(self) -> str | None:
        """The telemetry board IP used for litellm local attribution."""
        return self._device_ip

    def _local_server_ports(self) -> frozenset[int]:
        """Ports of the engines detected on THIS device (never the proxy)."""
        ports = {port for kind, port in self._rates if kind != PROXY_KIND}
        ports.update(port for kind, port in self._prev if kind != PROXY_KIND)
        ports.update(port for kind, port in self._totals if kind != PROXY_KIND)
        return frozenset(ports)

    def _deployment_local(self, price: DeploymentPrice) -> bool:
        return price.local_to(
            self._device_ip,
            proxy_host=self._proxy_host,
            proxy_is_local=self._proxy_is_local,
            local_ports=self._local_server_ports(),
        )

    def _llm_deployments(self) -> tuple[DeploymentPrice, ...]:
        """LLM deployments, alias duplicates deduped by upstream + endpoint."""
        deduped: dict[tuple[str, str], DeploymentPrice] = {}
        order: list[tuple[str, str]] = []
        for price in self._prices:
            if not price.is_llm:
                continue
            key = (price.identity_key, price.endpoint)
            existing = deduped.get(key)
            if existing is None:
                deduped[key] = price
                order.append(key)
                continue
            aliases = tuple(
                dict.fromkeys(
                    (
                        *existing.aliases,
                        existing.model_name,
                        *price.aliases,
                        price.model_name,
                    )
                )
            )
            merged = DeploymentPrice(
                model_name=existing.model_name,
                api_base=existing.api_base,
                input_cost_per_token=(
                    existing.input_cost_per_token
                    if existing.input_cost_per_token is not None
                    else price.input_cost_per_token
                ),
                output_cost_per_token=(
                    existing.output_cost_per_token
                    if existing.output_cost_per_token is not None
                    else price.output_cost_per_token
                ),
                cache_read_input_token_cost=(
                    existing.cache_read_input_token_cost
                    if existing.cache_read_input_token_cost is not None
                    else price.cache_read_input_token_cost
                ),
                cache_creation_input_token_cost=(
                    existing.cache_creation_input_token_cost
                    if existing.cache_creation_input_token_cost is not None
                    else price.cache_creation_input_token_cost
                ),
                upstream_model=existing.upstream_model or price.upstream_model,
                aliases=aliases,
                mode=existing.mode or price.mode,
            )
            deduped[key] = merged
        return tuple(deduped[key] for key in order)

    def _engine_model_totals(
        self,
    ) -> dict[str, tuple[float, float, float, frozenset[int]]]:
        """Aggregate engine counts per reported model + their server ports."""
        totals: dict[str, list[float]] = {}
        ports: dict[str, set[int]] = {}
        for (kind, port), rate in self._rates.items():
            if kind == PROXY_KIND:
                continue
            for name, model in rate.models.items():
                acc = totals.get(name)
                if acc is None:
                    acc = [0.0, 0.0, 0.0]
                    totals[name] = acc
                    ports[name] = set()
                acc[0] += model.prompt
                acc[1] += model.completion
                acc[2] += model.cached
                ports[name].add(port)
        return {
            name: (acc[0], acc[1], acc[2], frozenset(ports[name]))
            for name, acc in totals.items()
        }

    def _match_deployment(
        self,
        engine_name: str,
        deps: Sequence[DeploymentPrice],
        ports: frozenset[int],
    ) -> DeploymentPrice | None:
        """Resolve one engine-reported model ID to its deployment (no guessing).

        Alias duplicates were already deduped; remaining ties are resolved
        via the upstream ``api_base`` port against the local engine ports and
        then local attribution. A still-ambiguous match is refused.
        """
        scored: list[tuple[int, DeploymentPrice]] = []
        for dep in deps:
            score = dep.match_score(engine_name)
            if score > 0:
                scored.append((score, dep))
        if not scored:
            return None
        best = max(score for score, _dep in scored)
        top = [dep for score, dep in scored if score == best]
        if len(top) > 1:
            port_hits = [
                dep
                for dep in top
                if dep.api_base_port is not None and dep.api_base_port in ports
            ]
            if port_hits:
                top = port_hits
            if len(top) > 1:
                local_hits = [dep for dep in top if self._deployment_local(dep)]
                if len(local_hits) == 1:
                    top = local_hits
            if len(top) != 1:
                return None  # ambiguous: refuse instead of guessing
        return top[0]

    def _resolve_engine_models(
        self,
        deployments: Sequence[DeploymentPrice] | None = None,
        totals: Mapping[str, tuple[float, float, float, frozenset[int]]] | None = None,
    ) -> dict[str, DeploymentPrice]:
        """Map each engine-reported model ID to its deployment (no guessing)."""
        deps = deployments if deployments is not None else self._llm_deployments()
        model_totals = totals if totals is not None else self._engine_model_totals()
        mapping: dict[str, DeploymentPrice] = {}
        for engine_name, (_prompt, _completion, _cached, ports) in model_totals.items():
            matched = self._match_deployment(engine_name, deps, ports)
            if matched is not None:
                mapping[engine_name] = matched
        return mapping

    def display_name(self, model_name: str) -> str:
        """Public display name for one engine-reported model ID.

        Prefers the matched LiteLLM deployment's public ``model_name``; when
        no deployment matches, falls back to the engine-reported name with
        the display-only suffix cleanup (``-DERISKED`` / ``-ABLITERATED``).
        Identity keys and matching inputs are never mutated.
        """
        entry = self._engine_model_totals().get(model_name)
        ports = entry[3] if entry is not None else frozenset()
        matched = self._match_deployment(model_name, self._llm_deployments(), ports)
        if matched is not None and matched.model_name:
            return matched.model_name
        return strip_display_suffixes(model_name)

    def _deployment_counts_map(
        self, deployments: Sequence[DeploymentPrice] | None = None
    ) -> dict[DeploymentPrice, tuple[float, float, float]]:
        deps = deployments if deployments is not None else self._llm_deployments()
        totals = self._engine_model_totals()
        mapping = self._resolve_engine_models(deps, totals)
        counts: dict[DeploymentPrice, list[float]] = {
            dep: [0.0, 0.0, 0.0] for dep in deps
        }
        for engine_name, dep in mapping.items():
            if dep not in counts or engine_name not in totals:
                continue
            prompt, completion, cached, _ports = totals[engine_name]
            acc = counts[dep]
            acc[0] += prompt
            acc[1] += completion
            acc[2] += cached
        return {dep: (acc[0], acc[1], acc[2]) for dep, acc in counts.items()}

    def _model_price_rows(
        self,
    ) -> list[
        tuple[
            str,
            DeploymentPrice,
            bool,
            tuple[float, float, float],
            ModelPriceView,
        ]
    ]:
        """All LLM deployment rows with unique keys + matched counts."""
        deployments = self._llm_deployments()
        counts_map = self._deployment_counts_map(deployments)
        by_base: dict[str, list[DeploymentPrice]] = {}
        for dep in deployments:
            by_base.setdefault(dep.canonical_name, []).append(dep)
        rows: list[
            tuple[
                str,
                DeploymentPrice,
                bool,
                tuple[float, float, float],
                ModelPriceView,
            ]
        ] = []
        for base, group in by_base.items():
            for index, dep in enumerate(group):
                if len(group) == 1:
                    key = base
                else:
                    suffix = dep.endpoint or f"row-{index}"
                    key = f"{base}@{suffix}"
                local = self._deployment_local(dep)
                prompt, completion, cached = counts_map.get(dep, (0.0, 0.0, 0.0))
                blend = _blend(dep, prompt, completion, cached) if local else None
                view = ModelPriceView(
                    local=local,
                    usd_per_mtok_in=dep.usd_per_mtok_in,
                    usd_per_mtok_out=dep.usd_per_mtok_out,
                    usd_per_mtok=blend,
                    cached=cached,
                    cloud_cache_usd_per_mtok=dep.usd_per_mtok_cache or 0.0,
                    cloud_cache_creation_usd_per_mtok=(
                        dep.usd_per_mtok_cache_creation or 0.0
                    ),
                    display_name=dep.model_name,
                )
                rows.append((key, dep, local, (prompt, completion, cached), view))
        return rows

    def _price_for_engine_model(self, model_name: str) -> ModelPriceView | None:
        deployments = self._llm_deployments()
        counts_map = self._deployment_counts_map(deployments)
        dep = self._resolve_engine_models(deployments).get(model_name)
        if dep is None or not self._deployment_local(dep):
            return None
        prompt, completion, cached = counts_map.get(dep, (0.0, 0.0, 0.0))
        return ModelPriceView(
            local=True,
            usd_per_mtok_in=dep.usd_per_mtok_in,
            usd_per_mtok_out=dep.usd_per_mtok_out,
            usd_per_mtok=_blend(dep, prompt, completion, cached),
            cached=cached,
            cloud_cache_usd_per_mtok=dep.usd_per_mtok_cache or 0.0,
            cloud_cache_creation_usd_per_mtok=(dep.usd_per_mtok_cache_creation or 0.0),
            display_name=dep.model_name,
        )

    # -- derived views (entity reads) ------------------------------------------

    @property
    def energy_kwh(self) -> float:
        return self._energy_kwh

    @property
    def inference_kwh(self) -> float:
        """Raw energy attributed to token flow (price/cost-tracking independent)."""
        return self._inference_kwh

    @property
    def idle_kwh(self) -> float:
        """Raw energy integrated while no token flow was attributed."""
        return self._idle_kwh

    def energy_cost(self, kwh: float | None) -> float | None:
        """Price a kWh quantity at the current tariff (full-cost view).

        Shared single implementation for the ``total_energy_cost`` sensor:
        passing the onboard integral yields the onboard full-cost basis,
        passing an external meter's kWh yields the wall-total basis.
        ``None`` while cost tracking is off, no tariff resolves, or the
        quantity is missing/non-finite.
        """
        if (
            not self.cost_tracking
            or self.price_per_kwh is None
            or kwh is None
            or not math.isfinite(kwh)
            or kwh < 0.0
        ):
            return None
        total = kwh * self.price_per_kwh
        return total if math.isfinite(total) else None

    @property
    def spend_total(self) -> float | None:
        """Cumulative inference spend; ``None`` until known.

        Unknown while cost tracking is off, the energy price is unresolved,
        or no real value was ever established (restored/priced). A real
        ``0.0`` once the price resolves is preserved.
        """
        if (
            not self.cost_tracking
            or self.price_per_kwh is None
            or not self._spend_known
        ):
            return None
        return self._spend_total

    @property
    def savings_total(self) -> float | None:
        """Cumulative savings; ``None`` until known.

        Unknown while cost tracking is off or while neither the local/cloud
        spread resolves nor an accrual/restore ever established a value.
        """
        if not self.cost_tracking:
            return None
        if (
            self._savings_known
            or self.savings_rate is not None
            or self._accounting_savings_rate is not None
        ):
            return self._savings_total
        return None

    @property
    def local_total(self) -> float | None:
        """Device-level cumulative local inference cost (display currency).

        Equals ``spend_total`` — the energy-derived local leg. ``None`` while
        unknown. Device ``cloud_total`` satisfies the conservation identity
        ``cloud_total == local_total + savings_total``.
        """
        return self.spend_total

    @property
    def cloud_total(self) -> float | None:
        """Device-level cumulative cloud-equivalent cost (display currency).

        Conservation: ``cloud_total == spend_total + savings_total`` (every
        paired window accrues ``savings = cloud − local`` over the same
        token population). ``None`` when either side is unknown.
        """
        spend = self.spend_total
        savings = self.savings_total
        if spend is None or savings is None:
            return None
        total = spend + savings
        return total if math.isfinite(total) else None

    @property
    def current_w(self) -> float | None:
        return self._current_w

    @property
    def server_rates(self) -> Mapping[ServerKey, ServerRate]:
        return self._rates

    @property
    def server_totals(self) -> Mapping[ServerKey, ServerTotals]:
        """Latest agent lifetime token counters per engine (read-only view)."""
        return MappingProxyType(self._totals)

    @property
    def local_tok_s(self) -> float:
        """Total tokens/s across the counted servers (engines only — all
        are local; the agent scans loopback only)."""
        total = sum(rate.total_tps for rate in self._rates.values())
        if not math.isfinite(total):
            return sys.float_info.max
        return total

    @property
    def joules_per_token(self) -> float | None:
        """J/token = W / local tok/s; ``None`` while no tokens flow (the
        ``unknown`` rendering: 0 would lie in statistics — an idle device
        served zero tokens).

        This is a raw PHYSICS indicator (an instant rail snapshot over a
        windowed rate) and is NOT the cost basis — the local price is the
        windowed marginal (:attr:`local_per_mtok`). Noisy at window edges
        by construction; judge trends, never reconcile it against money.
        """
        if self._current_w is None or self.local_tok_s <= 0.0:
            return None
        return self._current_w / self.local_tok_s

    @property
    def local_window(self) -> float | None:
        """DISPLAY currency per 1M tokens — the real-time marginal.

        While live generation is active this returns the LIVE window
        (live token flow paired with the spend delta over the same
        ``sampled_at`` span); otherwise it returns the completion-accounted
        window (cumulative finished counters paired with the same span's
        spend). ``None`` whenever the active window cannot be paired (idle,
        nothing accrued yet, money side unconfigured) — unknown between
        windows is the doctrine; a stale value is never carried."""
        if not self.cost_tracking or self.price_per_kwh is None:
            return None
        if self._live.active:
            return self._live.window
        return self._accounting_window

    @property
    def local_per_mtok(self) -> float | None:
        """The local cost side (token_cost_local state + savings): the
        windowed marginal (:attr:`local_window`) — NOT a
        ``(W_instant / tok_s) × price`` ratio (that mixed timescales).
        Parity compares total cloud-$ against total energy-$ over the same
        token population, and this is that energy side, window by window."""
        return self.local_window

    @property
    def local_lifetime(self) -> float | None:
        """The lifetime-converged companion marginal (a.k.a. the
        lifetime-converged local): ``ΣΔspend / (ΣΔtokens / 1e6)`` over the
        PAIRED windows only. Idle-only stretches never enter the
        denominator pairing — the honest conditional marginal the card can
        quote when the current window is unknown."""
        if not self.cost_tracking or self.price_per_kwh is None:
            return None
        if self._lifetime_tokens <= 0.0:
            return None
        rate = self._lifetime_spend / (self._lifetime_tokens / 1_000_000.0)
        return rate if math.isfinite(rate) else None

    @property
    def local_decode_window(self) -> float | None:
        """The DECODE-ONLY capacity lens: the same window's
        Δspend per 1M COMPLETION tokens. A planning view for the
        generation-bound phase — clearly labeled, attrs-only, NEVER summed
        into parity or savings. ``None`` when the window served no
        completions (prefill-only) or cannot be paired."""
        if not self.cost_tracking or self.price_per_kwh is None:
            return None
        return self._decode_window

    @property
    def local_decode_lifetime(self) -> float | None:
        """The decode lens, lifetime-converged: ``ΣΔspend /
        (ΣΔcompletion / 1e6)`` over the paired windows. Same label rules
        as :attr:`local_decode_window`."""
        if not self.cost_tracking or self.price_per_kwh is None:
            return None
        if self._lifetime_completion <= 0.0:
            return None
        rate = self._lifetime_spend / (self._lifetime_completion / 1_000_000.0)
        return rate if math.isfinite(rate) else None

    @property
    def window_tokens(self) -> float | None:
        """The Δtokens basis of the current window (auditability: the
        denominator the window marginal was paired against)."""
        if not self.cost_tracking or self.price_per_kwh is None:
            return None
        return self._window_tokens

    @property
    def savings_rate(self) -> float | None:
        """DISPLAY currency per 1M tokens saved (cloud − local); ``None``
        until both sides resolve. The local leg is the windowed marginal —
        and over the paired windows the ACCRUALS (savings_total, per-model
        ledger) sum to exactly total cloud-$ minus total energy-$ on the
        same token population."""
        local = self.local_per_mtok
        cloud = self.cloud_per_mtok
        if local is None or cloud is None:
            return None
        return cloud - local

    @property
    def cloud_per_mtok(self) -> float | None:
        """The cloud blend in DISPLAY currency (``None`` without FX)."""
        usd = self.cloud_usd_per_mtok
        if usd is None or self.fx_rate is None:
            return None
        return usd * self.fx_rate

    @property
    def cloud_usd_per_mtok(self) -> float | None:
        """The litellm blend weighted by the ACTUAL prompt/completion ratio
        of the locally served models (``None`` without key/prices/counts).

        each model's blend already splits prompt into NEW + CACHED tokens
        (new at the cache-creation price, cached at the cache-read price,
        each falling back to the input price when absent).
        """
        if not self.cost_tracking:
            return None
        rows: list[tuple[float, float, float]] = []
        for _key, _dep, local, counts, row in self._model_price_rows():
            if not local or row.usd_per_mtok is None:
                continue
            prompt, completion, _cached = counts
            if prompt + completion <= 0.0:
                continue
            rows.append((row.usd_per_mtok, prompt, completion))
        if not rows:
            return None
        # Scale by the largest token magnitude so finite 1e308 pairs cannot
        # overflow the weights (0/0 or inf/inf would otherwise yield nan).
        scale = max(max(prompt, completion) for _, prompt, completion in rows)
        if not math.isfinite(scale) or scale <= 0.0:
            scale = 1.0
        weighted = 0.0
        total_tokens = 0.0
        for blend_value, prompt, completion in rows:
            tokens = prompt / scale + completion / scale
            weighted += blend_value * tokens
            total_tokens += tokens
        if total_tokens <= 0.0:
            return None
        result = weighted / total_tokens
        return result if math.isfinite(result) else None

    @property
    def cloud_per_model(self) -> dict[str, ModelPriceView]:
        """Every LLM deployment as an attribute row; local ones carry the blend.

        Alias duplicates are deduped by upstream; non-LLM (TTS/STT) entries
        are excluded; same-name multi-host deployments get distinct keys.
        Gated on the cost-tracking toggle (empty map while off).
        """
        if not self.cost_tracking:
            return {}
        return {
            key: view for key, _dep, _local, _counts, view in self._model_price_rows()
        }

    def per_model_savings(self) -> dict[str, dict[str, float | None]]:
        """Each model's COMPLETED accounting totals (display currency).

        Completion-accounted only: ``local_total`` is the paired window's
        local energy cost allocated proportionally to the model's delta
        tokens, ``cloud_total`` is the display-currency cloud accrual at the
        model's litellm blend, ``saved_total`` is the signed ``cloud − local``
        accrual and ``tokens`` is the agent's lifetime completed token count.
        ``token_savings_total`` rows carry ``saved_total``, ``local_total``,
        ``cloud_total`` and ``tokens`` — each value is ``None`` where honest
        unknown (before accrual / no local priced deployment / no FX).

        Documented residue: tokens of a model without a local priced
        deployment receive local energy allocation but no cloud/saved row;
        totals-only or mid-window-appearing tokens count device-side without a
        model row; with heterogeneous prices the ledger's relation to the
        device total is unconstrained in sign — they differ by the residue at
        the current spread.
        """
        if not self.cost_tracking:
            return {}
        lifetime = self._model_lifetime()
        names = (
            set(lifetime)
            | set(self._model_saved)
            | set(self._model_local)
            | set(self._model_cloud)
        )
        out: dict[str, dict[str, float | None]] = {}
        for model in names:
            life = lifetime.get(model)
            tokens = (life[0] + life[1]) if life is not None else None
            if tokens is not None and not math.isfinite(tokens):
                tokens = sys.float_info.max  # finite-pair overflow guard
            out[model] = {
                "saved_total": self._model_saved.get(model),
                "local_total": self._model_local.get(model),
                "cloud_total": self._model_cloud.get(model),
                "tokens": tokens,
            }
        return out

    def model_usd_per_mtok(self, key: ServerKey, model_name: str) -> float | None:
        """Per-server attribute: the model's blended cloud price when it has
        a local litellm deployment (``None`` otherwise)."""
        row = self._price_for_engine_model(model_name)
        if row is None or not row.local:
            return None
        return row.usd_per_mtok

    def model_cloud_cache_usd_per_mtok(
        self, key: ServerKey, model_name: str
    ) -> float | None:
        """Per-server attribute: the model's CLOUD-leg effective cache-read
        price the blend uses when it has a local deployment (declared rate,
        input fallback, or 0.0 if both absent; ``None`` otherwise)."""
        row = self._price_for_engine_model(model_name)
        if row is None or not row.local:
            return None
        return row.cloud_cache_usd_per_mtok

    def model_cloud_cache_creation_usd_per_mtok(
        self, key: ServerKey, model_name: str
    ) -> float | None:
        """Per-server attribute: the model's CLOUD-leg effective
        cache-creation price the blend uses when it has a local deployment
        (declared rate, input fallback, or 0.0 if both absent; ``None``
        otherwise)."""
        row = self._price_for_engine_model(model_name)
        if row is None or not row.local:
            return None
        return row.cloud_cache_creation_usd_per_mtok

    def _model_lifetime(self) -> dict[str, tuple[float, float, float]]:
        """Per-model lifetime totals summed across the counted servers."""
        totals: dict[str, tuple[float, float, float]] = {}
        for rate in self._rates.values():
            for name, model in rate.models.items():
                prompt, completion, cached = totals.get(name, (0.0, 0.0, 0.0))
                totals[name] = (
                    prompt + model.prompt,
                    completion + model.completion,
                    cached + model.cached,
                )
        return totals


def _model_counts(per_model: Any) -> dict[str, tuple[float, float, float]]:
    """Normalise the metrics ``per_model`` block to (prompt, completion,
    cached) — ``cached`` absent in an older payload means 0 (backward
    compatible: the blend then prices every prompt token at the input
    price)."""
    counts: dict[str, tuple[float, float, float]] = {}
    if not isinstance(per_model, Mapping):
        return counts
    for name, entry in per_model.items():
        if not isinstance(entry, Mapping):
            continue
        prompt = _number(entry.get("prompt"))
        completion = _number(entry.get("completion"))
        if prompt is None or completion is None:
            continue
        cached = _number(entry.get("cached")) or 0.0
        # Defensive invariant: cached is a subset of prompt (vLLM's prompt
        # total includes the cache-hit source; older/foreign payloads may
        # still carry a transiently larger cached figure).
        cached = min(max(cached, 0.0), max(prompt, 0.0))
        counts[str(name)] = (prompt, completion, cached)
    return counts


def _live_values(
    metrics: Mapping[str, Any],
    block_sampled_at: Any,
    now: float,
) -> _LiveSample | None:
    """Parse one metrics block's optional ``live`` telemetry.

    Returns a :class:`_LiveSample` only when both live rates are finite
    non-negative numbers and their sum also stays finite; otherwise ``None``
    (cumulative-counter fallback applies). The timestamp basis is tracked
    explicitly: a parseable live
    ``sampled_at`` (else the block ``sampled_at``) yields the ``sampled``
    epoch basis; a missing/unparseable stamp falls back to the arrival
    ``now`` monotonic basis.
    """
    live = metrics.get("live")
    if not isinstance(live, Mapping):
        return None
    decode = _number(live.get("decode_tps"))
    prefill = _number(live.get("prefill_tps"))
    if decode is None or prefill is None:
        return None
    if decode < 0.0 or prefill < 0.0:
        return None
    if not math.isfinite(decode + prefill):
        return None
    raw_stamp = live.get("sampled_at")
    when = _sample_epoch(raw_stamp)
    if when is not None:
        stamp = raw_stamp if isinstance(raw_stamp, str) and raw_stamp else None
        basis = "sampled"
    else:
        block_stamp = block_sampled_at
        when = _sample_epoch(block_stamp)
        if when is not None:
            stamp = (
                block_stamp if isinstance(block_stamp, str) and block_stamp else None
            )
            basis = "sampled"
        else:
            when, stamp, basis = now, None, "arrival"
    return _LiveSample(
        decode_tps=decode,
        prefill_tps=prefill,
        when=when,
        basis=basis,
        stamp=stamp,
    )


def _normalise_server(
    key: ServerKey, metrics: Mapping[str, Any] | None, now: float
) -> _ServerSample:
    """Normalise one server's metrics block into a typed sample."""
    if key[0] == PROXY_KIND:
        return _ServerSample(
            key=key,
            proxy=True,
            prompt=None,
            completion=None,
            when=now,
            basis="arrival",
            stamp=None,
            models={},
            live=None,
        )
    block = metrics if isinstance(metrics, Mapping) else None
    prompt = _number(block.get("prompt_tokens")) if block is not None else None
    completion = _number(block.get("completion_tokens")) if block is not None else None
    if (
        block is None
        or prompt is None
        or completion is None
        or prompt < 0.0
        or completion < 0.0
    ):
        return _ServerSample(
            key=key,
            proxy=False,
            prompt=None,
            completion=None,
            when=now,
            basis="arrival",
            stamp=None,
            models={},
            live=None,
        )
    sampled_at = block.get("sampled_at")
    sampled_epoch = _sample_epoch(sampled_at)
    if sampled_epoch is None:
        when, basis, stamp = now, "arrival", None
    else:
        when, basis = sampled_epoch, "sampled"
        stamp = sampled_at if isinstance(sampled_at, str) and sampled_at else None
    return _ServerSample(
        key=key,
        proxy=False,
        prompt=prompt,
        completion=completion,
        when=when,
        basis=basis,
        stamp=stamp,
        models=_model_counts(block.get("per_model")),
        live=_live_values(block, sampled_at, now),
    )


def _live_server_rate(
    *,
    prompt_tps: float,
    completion_tps: float,
    counts: Mapping[str, tuple[float, float, float]],
) -> ServerRate:
    """Build a live ServerRate (available on the first live sample).

    A single attributed model receives the aggregate live ``tok_s``; a
    multi-model server keeps lifetime counts with ``tok_s`` honestly
    ``None`` (aggregate live rates cannot be split per model).
    """
    models: dict[str, ModelRate] = {}
    live_total = prompt_tps + completion_tps
    if not math.isfinite(live_total):
        live_total = sys.float_info.max
    single = len(counts) == 1
    for name, (model_prompt, model_completion, model_cached) in counts.items():
        models[name] = ModelRate(
            tok_s=live_total if single else None,
            prompt=model_prompt,
            completion=model_completion,
            cached=model_cached,
        )
    return ServerRate(
        prompt_tps=prompt_tps,
        completion_tps=completion_tps,
        total_tps=live_total,
        models=models,
    )


def _server_rate(
    *,
    prompt_tps: float,
    completion_tps: float,
    previous: _PrevSample,
    prompt: float,
    completion: float,
    models: Mapping[str, tuple[float, float, float]],
    delta: float,
) -> ServerRate:
    """Build one server's rate record; per-model rates mirror the totals."""
    model_rates: dict[str, ModelRate] = {}
    counts = models
    for name, (model_prompt, model_completion, model_cached) in counts.items():
        old = previous.models.get(name)
        if old is None:
            continue  # new model this interval: no rate yet
        d_prompt = model_prompt - old[0]
        d_completion = model_completion - old[1]
        d_cached = model_cached - old[2]
        if d_prompt < 0.0 or d_completion < 0.0 or d_cached < 0.0:
            continue  # per-model reset guard: drop that model's rate
        tok_s = (d_prompt + d_completion) / delta
        if not math.isfinite(tok_s):
            tok_s = sys.float_info.max  # finite-pair overflow guard
        model_rates[name] = ModelRate(
            tok_s=tok_s,
            prompt=model_prompt,
            completion=model_completion,
            cached=model_cached,
        )
    prompt_tps = prompt_tps if math.isfinite(prompt_tps) else sys.float_info.max
    completion_tps = (
        completion_tps if math.isfinite(completion_tps) else sys.float_info.max
    )
    total_tps = prompt_tps + completion_tps
    if not math.isfinite(total_tps):
        total_tps = sys.float_info.max
    return ServerRate(
        prompt_tps=prompt_tps,
        completion_tps=completion_tps,
        total_tps=total_tps,
        models=model_rates,
    )


def _blend(
    price: DeploymentPrice, prompt: float, completion: float, cached: float
) -> float | None:
    """The actual-ratio blend of one deployment's prices (USD per 1M tokens).

    Cache-aware pricing: ``prompt`` INCLUDES the cached tokens (the agent's
    counters keep the vLLM semantics), so the NEW tokens are
    ``prompt − cached`` priced at the effective cache-creation rate
    (declared ``cache_creation_input_token_cost`` else the input price), and
    the cached ones at the effective cache-read rate (declared
    ``cache_read_input_token_cost`` else the input price). The live-verified
    invariant ``cached <= prompt`` is enforced defensively here too (a
    foreign/old payload with cached > prompt would otherwise price more
    cache tokens than prompt tokens); both sides are clamped to the prompt
    span. Missing input/output prices count as zero too (a deployment may
    legitimately serve free output); without any token counts there is no
    ratio — ``None``.
    """
    tokens = prompt + completion
    if tokens <= 0.0:
        return None
    effective_cached = min(max(cached, 0.0), max(prompt, 0.0))
    new_prompt = max(prompt - effective_cached, 0.0)
    input_price = price.usd_per_mtok_in or 0.0
    output_price = price.usd_per_mtok_out or 0.0
    cache_creation_price = price.usd_per_mtok_cache_creation
    if cache_creation_price is None:
        cache_creation_price = input_price
    cache_price = price.usd_per_mtok_cache
    if cache_price is None:
        cache_price = input_price
    numerator = (
        new_prompt * cache_creation_price
        + effective_cached * cache_price
        + completion * output_price
    )
    if math.isfinite(tokens) and math.isfinite(numerator):
        return numerator / tokens
    # Finite 1e308 pairs can overflow the raw sums/products while the true
    # ratio stays finite: normalize by the largest magnitude first.
    scale = max(prompt, completion, 1.0)
    tokens_scaled = prompt / scale + completion / scale
    if tokens_scaled <= 0.0 or not math.isfinite(tokens_scaled):
        return None
    usd = (
        (new_prompt / scale) * cache_creation_price
        + (effective_cached / scale) * cache_price
        + (completion / scale) * output_price
    ) / tokens_scaled
    return usd if math.isfinite(usd) else None


__all__ = [
    "DEFAULT_CURRENCY",
    "PROXY_KIND",
    "ModelPriceView",
    "ModelRate",
    "ServerKey",
    "ServerRate",
    "ServerTotals",
    "TokenEconomics",
    "extract_device_ip",
    "extract_power_total",
]
