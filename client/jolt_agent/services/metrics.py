# SPDX-FileCopyrightText: 2026 Mieszko Syty
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# This file is part of jolt-agent, free software: you can redistribute
# it and/or modify it under the terms of the GNU Affero General Public
# License as published by the Free Software Foundation, either version 3
# of the License, or (at your option) any later version.

"""Loopback engine-counter scrape.

Each metrics cycle, every detected ENGINE that exposes token counters gets
its own cumulative counters scraped over loopback and merged into its
services record as a ``metrics`` block::

    {"prompt_tokens": float, "completion_tokens": float,
     "cached_tokens": float, "tokens_total": float,
     "per_model": {"<name>": {"prompt": float, "completion": float,
                              "cached": float, "total": float}},
     "sampled_at": iso8601}

The CACHED tokens ride alongside — vLLM counts prompt tokens by
source, and the cache-hit source IS the KV-cache read the cloud pricing
charges far below the input price. ``prompt_tokens`` KEEPS its vLLM
semantics (it INCLUDES the cached tokens); consumers split
``new = prompt - cached``. The live-verified invariant is
``0 <= cached <= prompt`` per model and in total; anomalous samples where
``cached > prompt`` are clamped rather than mis-priced.

Honesty rules:

- **vLLM** — Prometheus ``/metrics``: ``vllm:prompt_tokens_total`` /
  ``vllm:generation_tokens_total`` per ``model_name`` label, plus the
  cached counter in three shapes (live-verified 2026-12-16), never added
  together:
  1. EXPLICIT TOTAL (preferred): ``vllm:prompt_tokens_cached_total``
     ("local + external") — the exact cached count, preferred whenever the
     series is present;
  2. BY-SOURCE: ``vllm:prompt_tokens_by_source_total`` — BOTH
     ``local_cache_hit`` and ``external_kv_transfer`` are cached sources;
     used when the explicit total is absent. vLLM's invariant is
     ``local_cache_hit + external_kv_transfer - recomputed_tokens =
     cached_tokens`` (``recomputed_tokens`` adds one token per
     fully-cached request), so the by-source sum can slightly overshoot
     the exact cached total — hence the explicit total wins when present;
  3. GENEROUS FALLBACK: any other ``vllm:*cache*hit*_total`` counter
     (``vllm:prefix_cache_hits_total`` and
     ``vllm:external_prefix_cache_hits_total``) — used ONLY when neither
     higher-precedence shape is present. ``*_queries_total`` names are
     QUERIES, never hits, and never match (the name must mention both
     cache and hit); ``_created`` gauges never match either.
  Engines exposing none of the shapes report ``cached`` 0.0 — honest
  absence of observable cache reads. TTFT/E2E histograms are deliberately
  NOT parsed (not needed by the integration's rate math — keep the parse
  minimal).
- **Tensorfold** — Prometheus ``/metrics`` with the ``tensorfold:`` prefix:
  ``tensorfold:prompt_tokens_total`` (prompt),
  ``tensorfold:generation_tokens_total`` (completion) and
  ``tensorfold:prompt_tokens_cached_total`` (cached, a subset of prompt).
  The counters carry no per-model label; when the server serves exactly
  ONE model the aggregate counters are attributed to that model id, so
  the per-model card/rate split stays populated (multiple served models
  stay totals-only — never guessed).
- **llama.cpp** — Prometheus ``/metrics`` is only served when the server
  was started with ``--metrics`` (newer llama.cpp builds; older builds /
  no flag answer 404 or a model-error body, and ``/props`` carries no
  counters). When enabled the counters are ``llamacpp:prompt_tokens_total``
  and ``llamacpp:tokens_predicted_total`` (plus ``generation_tokens_total``
  on builds that spell it that way), with an optional
  ``llamacpp:prompt_tokens_cached_total``. No cached counter is exported on
  builds without one (honest 0.0). Label-less like tensorfold, so the same
  single-served-model attribution applies; multiple/no models stay
  totals-only.
- **Custom / operator probes** — the engine kind is user-chosen (e.g.
  ``jan``), so the scraper classifies the ``/metrics`` body by its
  counter-family prefix and applies the matching parser (vLLM, tensorfold,
  llama.cpp). This lets custom servers receive the same token accounting
  and HA economics as default-matrix engines without renaming the record.
- **litellm and every other kind** — litellm is NOT scraped (the proxy is
  metadata only; its records are skipped everywhere). Engines without a
  recognised counter family are skipped, never guessed.

Parser honesty: a 200 ``/metrics`` response only counts as a sample when
the engine's core counter families (prompt AND completion) are present.
Empty bodies, wrong routes, unrelated Prometheus exports and truncated
families return ``None`` — the record keeps its previous block and no
offsets move. ``_created`` gauges and ``process_start_time_seconds`` are
captured (not counted) keyed by full series identity as restart signals;
only a timestamp change on an already-existing same-key series is a restart
(series additions/removals are handled by presence logic, not misread as
restarts).

Reset-safety: engines restart (counters fall back toward zero). The scraper
keeps a per-(kind, port) OFFSET per counter (``prompt``, ``completion``,
``cached`` and per-model ``prompt:<name>``/``completion:<name>``/
``cached:<name>``) so the reported values are monotonically non-decreasing
across restarts — the integration can treat them as one continuous
cumulative series and still guard its own rate math. Offsets advance ONLY
on an explicit restart signal (same-series ``process_start_time_seconds`` or
``_created`` timestamp changed) or a clear threshold drop (≤ 50 % of the
last raw value) when the current engine-series set is a superset/equal to
the last healthy set; a partial engine set never triggers threshold/per-key
restart logic, so a vanished engine can never offset the full previous
aggregate. A small decrease without either signal degrades to ``None``
without touching the offsets. A repeated same-cause anomaly (permanent
model/cached/engine disappearance or drop) is confirmed and retired only
once the scrape is accepted: vanished models and engine series move their
last raw share into the offsets, and a confirmed cached family loss/drop
absorbs its previous cached lifetime into the cached offsets so the
reported cached series stays monotonic. Retired model, engine and cached
shares are remembered and conditionally re-bound when the same series /
model / cached family returns: a returning raw at or above the pre-drop
total (dropped baseline + absorbed share) means the counter continued (the
raw already includes its pre-drop lifetime) and the share is subtracted
from the offsets; a lower raw means it restarted from zero or only grew
from the dropped baseline and the retired share is kept for monotonicity.
Per-model cached shares for a partially returned cached family stay pending
(including a parser-filled zero bucket) so the aggregate offset reconciles
from the per-model outcomes and a later full return cannot double count.
The aggregate cached baseline not covered by per-model buckets (totals-only
samples) is tracked separately and absorbed when it disappears, so a
returning model cannot drop the aggregate offset covering it.
``_last_engines`` and retired keys are committed only on an accepted
scrape.

Scrape bounds: the metrics request uses its own timeout/connection budget
(default 5 s total / 2 s connect) distinct from the 1 s health-probe
budget, streams the body up to a bounded size (4 MiB) instead of buffering
unbounded text, and records a per-server outcome so scrape timeouts and
oversized bodies are distinguishable from "no counters".

The scrape rides a DEDICATED loop at the ``metrics_interval`` cadence
(decoupled from the slower fingerprint scan); the payload meta
carries ``metrics_interval``.
"""

from __future__ import annotations

import json
import logging
import math
import re
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any

from jolt_agent.timeutil import now_iso

if TYPE_CHECKING:  # pragma: no cover - typing only (probe.py owns the runtime import)
    from jolt_agent.services.probe import _ProbeContext

LOGGER = logging.getLogger("jolt_agent.services.metrics")

# Dedicated scrape budget (independent of the 1 s fingerprint/health probes).
METRICS_TIMEOUT = 5.0
METRICS_CONNECT_TIMEOUT = 2.0
MAX_METRICS_BODY_BYTES = 4 * 1024 * 1024
# Bounded live-health read (Tensorfold live decode/prefill rates). Separate
# from the core scrape: a broken/slow /health only omits the live block.
LIVE_HEALTH_TIMEOUT = 2.0
LIVE_HEALTH_CONNECT_TIMEOUT = 1.0
MAX_LIVE_HEALTH_BODY_BYTES = 64 * 1024

# A drop to <= half of the previous raw value is treated as a restart even
# without an explicit process-start/_created signal; smaller unexplained
# decreases are treated as transient partial scrapes (return None).
_RESET_DROP_RATIO = 0.5

# Minimum interval between repeated warnings for the same server/outcome.
_OUTCOME_WARN_INTERVAL = 60.0


@dataclass
class _CachedRetirement:
    """A cached offset share awaiting conditional re-bind on return.

    ``baseline`` is the raw value at/after the drop (``0`` for an absent
    cached family), so ``pre`` is the raw total before the drop. ``share`` is
    the offset still held for the aggregate key plus settled model shares;
    ``pending`` is the aggregate portion still awaiting per-model/aggregate
    resolution. ``unattributed`` (aggregate entry only) is the raw cached
    baseline not covered by per-model cached buckets, so totals-only samples
    can be reconciled separately from model shares.
    """

    baseline: float
    share: float
    pending: float
    pre: float
    unattributed: float = 0.0


# Prometheus text-format sample lines for the vLLM counters. The metric name
# carries a colon (legal in the text format); labels are a comma-separated
# ``key="value"`` list. Values may be scientific notation; ``NaN``/``Inf``
# samples are skipped as non-finite. The counter name is captured WHOLE and
# classified in Python (regex alternations mis-backtrack on overlapping
# names).
_VLLM_SAMPLE = re.compile(
    r"^vllm:(?P<counter>[A-Za-z0-9_]+)"
    r"(?:\{(?P<labels>[^}]*)\})?[ \t]+(?P<value>[-+0-9.eE]+)[ \t]*$"
)
_LABEL = re.compile(r'(?P<key>[A-Za-z_][A-Za-z0-9_]*)="(?P<value>[^"]*)"')

# Tensorfold sample lines share the Prometheus text grammar under its own
# ``tensorfold:`` prefix (counter names classified in Python, same reason
# as the vLLM parser).
_TENSORFOLD_SAMPLE = re.compile(
    r"^tensorfold:(?P<counter>[A-Za-z0-9_]+)"
    r"(?:\{(?P<labels>[^}]*)\})?[ \t]+(?P<value>[-+0-9.eE]+)[ \t]*$"
)

# llama.cpp's Prometheus surface (served only with ``--metrics``) uses the
# ``llamacpp:`` prefix; accept the alternative spelling defensively.
_LLAMACPP_SAMPLE = re.compile(
    r"^llama(?:cpp|_cpp):(?P<counter>[A-Za-z0-9_]+)"
    r"(?:\{(?P<labels>[^}]*)\})?[ \t]+(?P<value>[-+0-9.eE]+)[ \t]*$"
)

# Standard Prometheus process start-time gauge (bare or namespaced). Its
# value changing across scrapes is an explicit engine-restart signal.
_PROCESS_START_SAMPLE = re.compile(
    r"^(?:[A-Za-z_][A-Za-z0-9_]*:)?process_start_time_seconds"
    r"(?:\{(?P<labels>[^}]*)\})?[ \t]+(?P<value>[-+0-9.eE]+)[ \t]*$"
)

# The cached-source labels of the primary prompt_tokens_by_source family
# (live-verified; vLLM's invariant is local_cache_hit + external_kv_transfer
# == cached_tokens).
_CACHE_SOURCES = frozenset({"local_cache_hit", "external_kv_transfer"})

# Synthetic retirement key for aggregate cached tokens not attributed to any
# ``model_name`` (totals-only samples such as an unlabelled cached source).
_UNATTRIBUTED_CACHED_KEY = "cached:__unattributed__"


def _unattributed_cached(raw_now: Mapping[str, float]) -> float:
    """Aggregate cached raw not covered by per-model cached buckets."""
    raw_cached = raw_now.get("cached")
    if raw_cached is None:
        return 0.0
    model_cached = sum(
        value
        for key, value in raw_now.items()
        if key.startswith("cached:") and key != _UNATTRIBUTED_CACHED_KEY
    )
    return max(raw_cached - model_cached, 0.0)


def _series_key(counter: str, labels: Mapping[str, str]) -> str:
    """Canonical identity for one Prometheus series (name + sorted labels)."""
    if not labels:
        return counter
    rendered = ",".join(f"{key}={labels[key]!r}" for key in sorted(labels))
    return f"{counter}{{{rendered}}}"


def _parse_labels(raw: str | None) -> dict[str, str]:
    return {found.group("key"): found.group("value") for found in _LABEL.finditer(raw or "")}


def _parse_start_times(text: str) -> dict[str, float] | None:
    """Collect finite ``process_start_time_seconds`` values keyed by series identity."""
    values: dict[str, float] = {}
    for line in text.splitlines():
        match = _PROCESS_START_SAMPLE.match(line)
        if match is None:
            continue
        try:
            value = float(match.group("value"))
        except ValueError:
            continue
        if math.isfinite(value):
            labels = _parse_labels(match.group("labels"))
            values[_series_key("process_start_time_seconds", labels)] = value
    return values or None


def _record_created(
    created: dict[str, float], counter: str, labels: Mapping[str, str], value: float
) -> None:
    """Remember a ``_created`` gauge keyed by full series identity."""
    base = counter.removesuffix("_created")
    created[_series_key(base, labels)] = value


def _sample_value(match: re.Match[str]) -> float | None:
    try:
        value = float(match.group("value"))
    except ValueError:
        return None
    return value if math.isfinite(value) else None


def parse_vllm_counters(text: str) -> dict[str, Any] | None:
    """Parse vLLM Prometheus text into ``{"prompt": …, "completion": …,
    "cached": …, "models": {<model_name>: {"prompt": …, "completion": …,
    "cached": …}}}`` (RAW values) plus presence/restart metadata.

    Sums every sample (multi-engine/tensor-parallel deployments emit one
    series per ``engine`` label); samples without a ``model_name`` label
    count toward the totals only. Non-finite samples are dropped.
    ``prompt`` KEEPS its vLLM semantics — it INCLUDES the cached tokens;
    ``cached`` is the explicit ``prompt_tokens_cached_total`` when present,
    else the by-source sum of ``local_cache_hit`` + ``external_kv_transfer``,
    else the ``*cache*hit*`` fallback — the shapes never add together.
    ``cached`` is clamped to ``prompt`` (live-verified ``cached <= prompt``)
    so the downstream split can never price more cache tokens than prompt
    tokens. Returns ``None`` when the prompt or completion counter family is
    absent (empty/truncated/unrelated body).
    """
    totals = {"prompt": 0.0, "completion": 0.0}
    models: dict[str, dict[str, float]] = {}
    live_gauges: dict[str, float] = {}
    primary_cached = 0.0
    cached_total_cached = 0.0
    fallback_cached = 0.0
    by_source_seen = False
    cache_hit_seen = False
    cached_total_seen = False
    fallback_seen = False
    present: set[str] = set()
    created: dict[str, float] = {}
    # Engine-series identity -> (counter, model, value, source). Buckets are
    # assigned after the scan once the cached shape is known.
    engine_raw: dict[str, tuple[str, str | None, float, str | None]] = {}
    model_cached: dict[str, dict[str, float]] = {
        "primary": {},
        "cached_total": {},
        "fallback": {},
    }

    def bucket(name: str) -> dict[str, float]:
        return models.setdefault(name, {"prompt": 0.0, "completion": 0.0, "cached": 0.0})

    engine_tracked = {
        "prompt_tokens_total",
        "generation_tokens_total",
        "prompt_tokens_by_source_total",
        "prompt_tokens_cached_total",
    }

    for line in text.splitlines():
        match = _VLLM_SAMPLE.match(line)
        if match is None:
            continue
        counter = match.group("counter")
        value = _sample_value(match)
        if value is None:
            continue
        labels = _parse_labels(match.group("labels"))
        if counter.endswith("_created"):  # prometheus_client gauges, never samples
            _record_created(created, counter, labels, value)
            continue
        model = labels.get("model_name")
        if "engine" in labels and (
            counter in engine_tracked or ("cache" in counter and "hit" in counter)
        ):
            engine_raw[_series_key(counter, labels)] = (
                counter,
                model,
                value,
                labels.get("source"),
            )
        if counter == "prompt_tokens_total":
            present.add("prompt")
            totals["prompt"] += value
            if model:
                bucket(model)["prompt"] += value
        elif counter == "generation_tokens_total":
            present.add("completion")
            totals["completion"] += value
            if model:
                bucket(model)["completion"] += value
        elif counter == "prompt_tokens_by_source_total":
            # The source split exists — the authoritative cached shape only
            # when the explicit cached total is absent (lower-precedence
            # shapes stay off from here on). Both cached sources count.
            by_source_seen = True
            if labels.get("source") in _CACHE_SOURCES:
                cache_hit_seen = True
                primary_cached += value
                if model:
                    model_cached["primary"][model] = model_cached["primary"].get(model, 0.0) + value
        elif counter == "prompt_tokens_cached_total":
            # Explicit cached total ("local + external") — the preferred
            # cached shape (exact; vLLM's by-source sum can differ by the
            # recomputed-token edge).
            cached_total_seen = True
            cached_total_cached += value
            if model:
                model_cached["cached_total"][model] = (
                    model_cached["cached_total"].get(model, 0.0) + value
                )
        elif "cache" in counter and "hit" in counter:
            # The generous fallback family (prefix_cache_hits_total /
            # external_prefix_cache_hits_total) — bucketed separately: it
            # merges ONLY when neither higher-precedence shape appeared (no
            # double counting).
            fallback_seen = True
            fallback_cached += value
            if model:
                model_cached["fallback"][model] = model_cached["fallback"].get(model, 0.0) + value
        elif counter in ("num_requests_running", "num_requests_waiting") and value >= 0.0:
            # Live gauges ride alongside the counters for observability only;
            # they never enter the cumulative counter offsets.
            live_gauges[counter] = live_gauges.get(counter, 0.0) + value

    if "prompt" not in present or "completion" not in present:
        return None
    # The chosen cached shape must actually carry its cached series; a
    # missing cached source line is "no cached observation" rather than a
    # zero (so a transient series disappearance cannot look like a counter
    # reset).
    if cached_total_seen:
        chosen = model_cached["cached_total"]
        cached = cached_total_cached
        cached_present = True
    elif by_source_seen:
        chosen = model_cached["primary"]
        cached = primary_cached
        cached_present = cache_hit_seen
    else:
        chosen = model_cached["fallback"]
        cached = fallback_cached
        cached_present = fallback_seen
    if cached_present:
        present.add("cached")
    for name, value in chosen.items():
        bucket(name)["cached"] += value
    # Enforce the live-verified invariant: cached is a subset of prompt.
    cached = min(max(cached, 0.0), totals["prompt"])
    for values in models.values():
        values["cached"] = min(max(values["cached"], 0.0), values["prompt"])
    # Map each engine series to the aggregate counter bucket it contributed
    # to, so a permanently vanished engine can be retired without double
    # counting. Series that contribute to a non-chosen cached shape (or to
    # a non-cache source line) stay presence-only (bucket None).
    engine_series: dict[str, tuple[str | None, str | None, float]] = {}
    for series, (counter, model, value, source) in engine_raw.items():
        bucket_name: str | None
        if counter == "prompt_tokens_total":
            bucket_name = "prompt"
        elif counter == "generation_tokens_total":
            bucket_name = "completion"
        elif counter == "prompt_tokens_by_source_total":
            bucket_name = "cached" if not cached_total_seen and source in _CACHE_SOURCES else None
        elif counter == "prompt_tokens_cached_total":
            bucket_name = "cached"
        else:
            bucket_name = "cached" if not cached_total_seen and not by_source_seen else None
        engine_series[series] = (bucket_name, model, value)
    return {
        "prompt": totals["prompt"],
        "completion": totals["completion"],
        "cached": cached,
        "models": models,
        "present": frozenset(present),
        "engine_series": engine_series,
        "live_gauges": live_gauges,
        "start_time": _parse_start_times(text),
        "created": created,
    }


def parse_tensorfold_counters(text: str) -> dict[str, Any] | None:
    """Parse tensorfold Prometheus text into the same raw counter shape as
    :func:`parse_vllm_counters`.

    Tensorfold exports aggregate (label-less) counters:
    ``prompt_tokens_total`` / ``generation_tokens_total`` /
    ``prompt_tokens_cached_total`` (the cached counter is a subset of
    prompt, same semantics as vLLM's cached). ``models`` stays empty here —
    single-model attribution is applied by the scraper from the served
    model list. Non-finite samples and ``_created`` gauges are dropped from
    the counters (captured as restart signals). Returns ``None`` when the
    prompt or completion family is absent; ``cached`` is clamped to
    ``prompt``.
    """
    prompt = 0.0
    completion = 0.0
    cached = 0.0
    live_gauges: dict[str, float] = {}
    present: set[str] = set()
    created: dict[str, float] = {}
    for line in text.splitlines():
        if not line.startswith("tensorfold:"):
            continue
        match = _TENSORFOLD_SAMPLE.match(line)
        if match is None:
            continue
        counter = match.group("counter")
        value = _sample_value(match)
        if value is None:
            continue
        labels = _parse_labels(match.group("labels"))
        if counter.endswith("_created"):
            _record_created(created, counter, labels, value)
            continue
        if counter == "prompt_tokens_total":
            present.add("prompt")
            prompt += value
        elif counter == "generation_tokens_total":
            present.add("completion")
            completion += value
        elif counter == "prompt_tokens_cached_total":
            present.add("cached")
            cached += value
        elif (
            counter
            in (
                "requests_running",
                "requests_waiting",
                "generation_tokens_running",
            )
            and value >= 0.0
        ):
            live_gauges[counter] = live_gauges.get(counter, 0.0) + value
    if "prompt" not in present or "completion" not in present:
        return None
    cached = min(max(cached, 0.0), prompt) if "cached" in present else 0.0
    return {
        "prompt": prompt,
        "completion": completion,
        "cached": cached,
        "models": {},
        "label_less": True,
        "present": frozenset(present),
        "engine_series": {},
        "live_gauges": live_gauges,
        "start_time": _parse_start_times(text),
        "created": created,
    }


def parse_llamacpp_counters(text: str) -> dict[str, Any] | None:
    """Parse llama.cpp Prometheus text (``/metrics`` requires ``--metrics``).

    llama.cpp exports label-less counters:
    ``llamacpp:prompt_tokens_total`` (prompt) and
    ``llamacpp:tokens_predicted_total`` (completion; some builds spell it
    ``generation_tokens_total``), with an optional
    ``llamacpp:prompt_tokens_cached_total`` cached counter. ``models`` stays
    empty here — the scraper attributes totals to the single served model
    when there is exactly one. Returns ``None`` when the prompt or
    completion family is absent; ``cached`` is clamped to ``prompt``.
    """
    prompt = 0.0
    completion = 0.0
    cached = 0.0
    present: set[str] = set()
    created: dict[str, float] = {}
    for line in text.splitlines():
        match = _LLAMACPP_SAMPLE.match(line)
        if match is None:
            continue
        counter = match.group("counter")
        value = _sample_value(match)
        if value is None:
            continue
        labels = _parse_labels(match.group("labels"))
        if counter.endswith("_created"):
            _record_created(created, counter, labels, value)
            continue
        if counter == "prompt_tokens_total":
            present.add("prompt")
            prompt += value
        elif counter in ("tokens_predicted_total", "generation_tokens_total"):
            present.add("completion")
            completion += value
        elif counter == "prompt_tokens_cached_total":
            present.add("cached")
            cached += value
    if "prompt" not in present or "completion" not in present:
        return None
    cached = min(max(cached, 0.0), prompt) if "cached" in present else 0.0
    return {
        "prompt": prompt,
        "completion": completion,
        "cached": cached,
        "models": {},
        "label_less": True,
        "present": frozenset(present),
        "engine_series": {},
        "live_gauges": {},
        "start_time": _parse_start_times(text),
        "created": created,
    }


def _finite_nonneg(value: object) -> float | None:
    """Parse a finite non-negative number (bool excluded), else ``None``.

    ``float(value)`` can raise ``OverflowError`` for arbitrary-precision
    JSON integers; that degrades to ``None`` instead of escaping the
    health/live parser.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        number = float(value)
    except (OverflowError, TypeError, ValueError):
        return None
    if not math.isfinite(number) or number < 0.0:
        return None
    return number


def parse_tensorfold_health_live(text: str) -> dict[str, float] | None:
    """Parse Tensorfold ``/health`` live rates.

    Returns ``{"decode_tps": ..., "prefill_tps": ...}`` (plus optional
    ``connections``/``waiting`` when present). Missing/malformed JSON, a
    missing ``live`` object or either non-finite/negative/overflowing rate
    degrades to ``None`` — the live block is then omitted, never invented.
    The parser is guaranteed never to raise on attacker-controlled input.
    """
    try:
        obj = json.loads(text)
        if not isinstance(obj, dict):
            return None
        live = obj.get("live")
        if not isinstance(live, dict):
            return None
        decode = _finite_nonneg(live.get("decode_tokens_per_second"))
        prefill = _finite_nonneg(live.get("prefill_tokens_per_second"))
        if decode is None or prefill is None:
            return None
        parsed: dict[str, float] = {"decode_tps": decode, "prefill_tps": prefill}
        connections = _finite_nonneg(obj.get("connections"))
        waiting = _finite_nonneg(obj.get("waiting"))
        if connections is not None:
            parsed["connections"] = connections
        if waiting is not None:
            parsed["waiting"] = waiting
        return parsed
    except (OverflowError, RecursionError, TypeError, ValueError):
        return None


_PARSERS = {
    "vllm": parse_vllm_counters,
    "tensorfold": parse_tensorfold_counters,
    "llamacpp": parse_llamacpp_counters,
}


def _parse_counters(text: str, kind: str) -> tuple[dict[str, Any] | None, str | None]:
    """Parse one body; custom/unknown kinds are classified by metric prefix."""
    parser = _PARSERS.get(kind)
    if parser is not None:
        return parser(text), kind
    # Custom probe kinds are user-chosen names: classify by the counter
    # family present in the body (first recognised wins).
    for detected, candidate in _PARSERS.items():
        counters = candidate(text)
        if counters is not None:
            return counters, detected
    return None, None


class MetricsScraper:
    """Per-(kind, port) cumulative token counters, reset-safe.

    State is the reset OFFSET per counter (``prompt``, ``completion``,
    ``cached`` and per-model ``prompt:<name>``/``completion:<name>``/
    ``cached:<name>``) plus the last raw sample and restart-signal
    snapshots (``process_start_time_seconds`` / ``_created`` gauges keyed
    by full series identity, plus vLLM engine-series presence). One instance
    per prober (the dedicated metrics loop is the only writer).
    """

    def __init__(self) -> None:
        self._offsets: dict[tuple[str, int], dict[str, float]] = {}
        self._last_raw: dict[tuple[str, int], dict[str, float]] = {}
        self._last_start: dict[tuple[str, int], dict[str, float]] = {}
        self._last_created: dict[tuple[str, int], dict[str, float]] = {}
        # Accepted engine-series map: series identity -> (bucket, model, raw).
        self._last_engines: dict[
            tuple[str, int], dict[str, tuple[str | None, str | None, float]]
        ] = {}
        # Vanished engine series currently folded into the offsets (so a
        # returning series can be re-bound instead of double counted).
        self._retired_engines: dict[
            tuple[str, int], dict[str, tuple[str | None, str | None, float]]
        ] = {}
        # Vanished model shares (model name -> {counter: share}) currently
        # folded into the offsets, for conditional re-bind on return.
        self._retired_models: dict[tuple[str, int], dict[str, dict[str, float]]] = {}
        # Cached shares currently folded into the offsets: cached-family
        # disappearance (series absent) and absorbed cached drops.
        self._retired_cached_missing: dict[tuple[str, int], dict[str, _CachedRetirement]] = {}
        self._retired_cached_drops: dict[tuple[str, int], dict[str, _CachedRetirement]] = {}
        # Presence/series anomalies seen on the previous scrape: a repeat of
        # the same cause is accepted as a permanent change (with the stale
        # baseline pruned) so a one-off anomaly cannot freeze metrics forever.
        self._pending: dict[tuple[str, int], frozenset[str]] = {}
        self._outcomes: dict[tuple[str, int], str] = {}
        self._last_warn: dict[tuple[tuple[str, int], str], float] = {}

    @property
    def outcomes(self) -> dict[tuple[str, int], str]:
        """Last scrape outcome per server: ``ok``, ``no_counters``,
        ``timeout``, ``connection_error``, ``auth_required``, ``too_large``,
        ``http_<status>`` or ``anomaly``."""
        return dict(self._outcomes)

    def outcome(self, kind: str, port: int) -> str | None:
        return self._outcomes.get((kind, port))

    def _set_outcome(
        self, identity: tuple[str, int], outcome: str, kind: str, port: int, detail: str = ""
    ) -> None:
        self._outcomes[identity] = outcome
        if outcome in ("ok", "no_counters", "auth_required"):
            for key in [key for key in self._last_warn if key[0] == identity]:
                self._last_warn.pop(key, None)
            return
        key = (identity, outcome)
        now = time.monotonic()
        last = self._last_warn.get(key)
        if last is not None and now - last < _OUTCOME_WARN_INTERVAL:
            return
        self._last_warn[key] = now
        suffix = f" ({detail})" if detail else ""
        LOGGER.warning("metrics scrape %s for %s:%s%s", outcome, kind, port, suffix)

    async def collect(
        self,
        ctx: _ProbeContext,
        kind: str,
        port: int,
        *,
        model_ids: Sequence[str] = (),
        auth_headers: Mapping[str, str] | None = None,
    ) -> dict[str, Any] | None:
        """Scrape one server; ``None`` when the engine has no counters.

        Every non-litellm record is scraped; the body's metric prefix
        selects the parser so custom probe kinds still receive token
        accounting. ``model_ids`` is the served-model list from the scan
        record; label-less tensorfold/llama.cpp counters are attributed to
        the single served model when there is exactly one. ``auth_headers``
        enables one keyed retry of the optional Tensorfold ``/health`` live
        read after a 401/403 (the open ``/metrics`` scrape stays anonymous).
        A 401/403, a connection failure, a timeout, an oversized body, an
        anomalous partial scrape or a body without core counters all degrade
        to ``None`` — the record keeps its previous block. The per-server
        outcome records which case happened (timeouts are distinguishable
        from no-counters).
        """
        identity = (kind, port)
        if kind == "litellm":
            self._set_outcome(identity, "no_counters", kind, port)
            return None  # proxy is metadata, never token accounting
        resp, reason = await ctx.get_metrics(
            "/metrics",
            timeout=METRICS_TIMEOUT,
            connect_timeout=METRICS_CONNECT_TIMEOUT,
            max_body_bytes=MAX_METRICS_BODY_BYTES,
        )
        if resp is None:
            if reason == "timeout":
                self._set_outcome(identity, "timeout", kind, port)
            else:
                self._set_outcome(identity, "connection_error", kind, port)
            return None
        if resp.status in (401, 403):
            self._set_outcome(identity, "auth_required", kind, port)
            return None
        if resp.status != 200:
            self._set_outcome(identity, f"http_{resp.status}", kind, port)
            return None
        if resp.truncated:
            self._set_outcome(identity, "too_large", kind, port)
            return None
        counters, detected = _parse_counters(resp.body, kind)
        if counters is None:
            self._set_outcome(identity, "no_counters", kind, port)
            return None
        if (
            detected in ("tensorfold", "llamacpp")
            and not counters["models"]
            and len(model_ids) == 1
        ):
            model_id = model_ids[0]
            counters["models"] = {
                model_id: {
                    "prompt": counters["prompt"],
                    "completion": counters["completion"],
                    "cached": counters["cached"],
                }
            }
        metrics = self._adjusted(kind, port, counters)
        if metrics is None:
            return None
        live = await self._live_block(ctx, detected, counters, auth_headers)
        if live is not None:
            metrics["live"] = live
        self._set_outcome(identity, "ok", kind, port)
        return metrics

    async def _live_block(
        self,
        ctx: _ProbeContext,
        detected: str | None,
        counters: Mapping[str, Any],
        auth_headers: Mapping[str, str] | None = None,
    ) -> dict[str, Any] | None:
        """Optional live telemetry block (never alters cumulative counters).

        Tensorfold: fetch bounded ``/health`` for live decode/prefill rates
        and combine with the live gauges parsed from ``/metrics``. Any
        failure/malformed/partial health omits the live block (the core
        counter scrape is unaffected). An auth-gated ``/health`` gets one
        keyed retry only after a 401/403 challenge when ``auth_headers`` is
        available (open health reads stay anonymous; a wrong key still
        degrades to no live block). vLLM: running/waiting gauges only
        (rates stay counter-based). Other engines: no live block.
        """
        gauges = counters.get("live_gauges")
        raw_gauges = gauges if isinstance(gauges, Mapping) else {}
        if detected == "tensorfold":
            resp, _reason = await ctx.get_metrics(
                "/health",
                timeout=LIVE_HEALTH_TIMEOUT,
                connect_timeout=LIVE_HEALTH_CONNECT_TIMEOUT,
                max_body_bytes=MAX_LIVE_HEALTH_BODY_BYTES,
            )
            if (
                resp is not None
                and resp.status in (401, 403)
                and auth_headers
                and dict(ctx.headers or {}) != dict(auth_headers)
            ):
                resp, _reason = await replace(ctx, headers=auth_headers).get_metrics(
                    "/health",
                    timeout=LIVE_HEALTH_TIMEOUT,
                    connect_timeout=LIVE_HEALTH_CONNECT_TIMEOUT,
                    max_body_bytes=MAX_LIVE_HEALTH_BODY_BYTES,
                )
            if resp is None or resp.status != 200 or resp.truncated:
                return None
            health = parse_tensorfold_health_live(resp.body)
            if health is None:
                return None
            running = _finite_nonneg(raw_gauges.get("requests_running"))
            if running is None:
                running = health.get("connections")
            waiting = _finite_nonneg(raw_gauges.get("requests_waiting"))
            if waiting is None:
                waiting = health.get("waiting")
            return {
                "decode_tps": health["decode_tps"],
                "prefill_tps": health["prefill_tps"],
                "requests_running": running,
                "requests_waiting": waiting,
                "generation_tokens_running": _finite_nonneg(
                    raw_gauges.get("generation_tokens_running")
                ),
                "sampled_at": now_iso(),
                "source": "health",
            }
        if detected == "vllm":
            running = _finite_nonneg(raw_gauges.get("num_requests_running"))
            waiting = _finite_nonneg(raw_gauges.get("num_requests_waiting"))
            if running is None and waiting is None:
                return None
            return {
                "decode_tps": None,
                "prefill_tps": None,
                "requests_running": running,
                "requests_waiting": waiting,
                "generation_tokens_running": None,
                "sampled_at": now_iso(),
                "source": "metrics",
            }
        return None

    def _adjusted(self, kind: str, port: int, counters: dict[str, Any]) -> dict[str, Any] | None:
        """Apply reset offsets to one raw scrape and build the payload.

        Returns ``None`` when the scrape is an unexplained partial decrease /
        first-seen series disappearance: the record then keeps its previous
        block and the next healthy scrape is compared with the last raw
        values. A repeated same-cause anomaly is confirmed as a permanent
        model/cached/engine change: vanished model/engine series are retired
        into the offsets (and rebound if they return), stale cached keys are
        absorbed, and the scrape is accepted so metrics do not freeze
        permanently. State snapshots are committed only on acceptance.
        """
        identity = (kind, port)
        present = counters.get("present")
        if not isinstance(present, frozenset):
            present = frozenset({"prompt", "completion", "cached"})
        offsets = self._offsets.setdefault(identity, {})
        last = self._last_raw.setdefault(identity, {})
        unattributed_lost = 0.0

        start_time = counters.get("start_time")
        prev_start = self._last_start.get(identity)
        start_changed = _timestamp_changed(prev_start, start_time)
        created = counters.get("created") or {}
        prev_created = self._last_created.get(identity) or {}
        created_changed = _timestamp_changed(prev_created, created)
        restart_signal = start_changed or created_changed

        raw_now: dict[str, float] = {}
        if "prompt" in present:
            raw_now["prompt"] = float(counters.get("prompt", 0.0))
        if "completion" in present:
            raw_now["completion"] = float(counters.get("completion", 0.0))
        if "cached" in present:
            raw_now["cached"] = float(counters.get("cached", 0.0))
        current_models = counters.get("models") or {}
        for name, values in current_models.items():
            raw_now[f"prompt:{name}"] = float(values.get("prompt", 0.0))
            raw_now[f"completion:{name}"] = float(values.get("completion", 0.0))
            if "cached" in present:
                raw_now[f"cached:{name}"] = float(values.get("cached", 0.0))

        prev_models = _models_in_keys(last)
        vanished_models = prev_models - set(current_models)
        label_less = bool(counters.get("label_less"))
        current_engine_map = _normalise_engines(counters.get("engine_series"))
        current_engines = frozenset(current_engine_map)
        prev_engine_map = self._last_engines.get(identity, {})
        prev_engines = frozenset(prev_engine_map)
        vanished_engines = prev_engines - current_engines
        # Threshold/per-key restart logic is only safe when the current
        # engine-series set is a superset of the last healthy set: a strict
        # subset makes the aggregate raw fall naturally and must never be
        # mistaken for a restart drop.
        engines_complete = prev_engines <= current_engines

        prev_pending = self._pending.get(identity, frozenset())
        presence_causes: set[str] = set()
        if vanished_models and not label_less and not restart_signal:
            presence_causes.update(f"model:{name}" for name in vanished_models)
        if vanished_engines and not restart_signal:
            presence_causes.update(f"engine:{series}" for series in vanished_engines)
        unconfirmed_presence = presence_causes - prev_pending
        presence_confirmed = bool(presence_causes) and not unconfirmed_presence
        working_last = (
            _working_last_after_retirement(presence_causes, prev_engine_map, last)
            if presence_confirmed
            else last
        )

        restart_advance: set[str] = set()
        threshold_restart = False
        if not restart_signal and engines_complete:
            for key, raw in raw_now.items():
                previous = working_last.get(key)
                if previous is None or raw >= previous:
                    continue
                if key == "cached" or key.startswith("cached:"):
                    continue
                if _is_reset_drop(raw, previous):
                    threshold_restart = True
                    break

        drop_causes: set[str] = set()
        if not restart_signal:
            # A previously-seen cached family vanishing is a series
            # disappearance; only an explicit/threshold restart may collapse
            # it to zero.
            if "cached" in working_last and "cached" not in raw_now:
                if threshold_restart:
                    restart_advance.add("cached")
                    raw_now["cached"] = 0.0
                else:
                    drop_causes.add("cached_missing")
            if engines_complete:
                for key, raw in raw_now.items():
                    previous = working_last.get(key)
                    if previous is None or raw >= previous:
                        continue
                    is_cached = key == "cached" or key.startswith("cached:")
                    if is_cached:
                        # A cached-only drop is a series anomaly unless the core
                        # prompt/completion counters also show a threshold reset.
                        if threshold_restart and _is_reset_drop(raw, previous):
                            restart_advance.add(key)
                        else:
                            drop_causes.add(f"drop:{key}")
                    elif _is_reset_drop(raw, previous):
                        restart_advance.add(key)
                    else:
                        drop_causes.add(f"drop:{key}")

        cause_set = set(presence_causes) if unconfirmed_presence else set()
        cause_set |= drop_causes
        if cause_set and (unconfirmed_presence or not cause_set <= prev_pending):
            self._pending[identity] = frozenset(presence_causes | drop_causes)
            self._set_outcome(identity, "anomaly", kind, port)
            return None

        # Accepted scrape: commit presence retirement / avoided baseline
        # changes only now, so a rejected confirmation leaves state intact.
        self._pending.pop(identity, None)

        if restart_signal:
            # An explicit restart resets every raw counter: retired shares
            # stay in the offsets permanently (no continued-raw re-bind).
            self._retired_engines.pop(identity, None)
            self._retired_models.pop(identity, None)
            self._retired_cached_missing.pop(identity, None)
            self._retired_cached_drops.pop(identity, None)
        else:
            retired = self._retired_engines.get(identity)
            if retired:
                for series in [series for series in retired if series in current_engine_map]:
                    _rebind_engine_series(retired.pop(series), current_engine_map[series], offsets)
                if not retired:
                    self._retired_engines.pop(identity, None)

            retired_models = self._retired_models.get(identity)
            if retired_models:
                for name in [name for name in retired_models if name in current_models]:
                    remaining = _rebind_model_shares(
                        name, retired_models.pop(name), raw_now, offsets
                    )
                    if remaining:
                        retired_models[name] = remaining
                if not retired_models:
                    self._retired_models.pop(identity, None)

            retired_missing = self._retired_cached_missing.get(identity)
            if retired_missing:
                _rebind_cached_retirements(retired_missing, raw_now, offsets)
                if not retired_missing:
                    self._retired_cached_missing.pop(identity, None)

            retired_drops = self._retired_cached_drops.get(identity)
            if retired_drops:
                unattributed_lost = _rebind_cached_retirements(retired_drops, raw_now, offsets)
                if not retired_drops:
                    self._retired_cached_drops.pop(identity, None)

        if presence_confirmed:
            for cause in sorted(presence_causes):
                if not cause.startswith("engine:"):
                    continue
                series = cause[len("engine:") :]
                detail = prev_engine_map.get(series)
                if detail is None:
                    continue
                _retire_engine_series(detail, last, offsets)
                if detail[0] is not None and detail[2] > 0.0:
                    self._retired_engines.setdefault(identity, {})[series] = detail
            for cause in sorted(presence_causes):
                if cause.startswith("model:"):
                    name = cause[len("model:") :]
                    shares = _retire_model(name, last, offsets)
                    if shares:
                        entry = self._retired_models.setdefault(identity, {}).setdefault(name, {})
                        for counter, share in shares.items():
                            entry[counter] = entry.get(counter, 0.0) + share

        for cause in sorted(drop_causes):
            if cause == "cached_missing":
                retired_missing = self._retired_cached_missing.setdefault(identity, {})
                missing_unattributed = _unattributed_cached(last)
                for key in [
                    key for key in list(last) if key == "cached" or key.startswith("cached:")
                ]:
                    previous = last.pop(key, None)
                    if previous is not None and previous > 0.0:
                        offsets[key] = offsets.get(key, 0.0) + previous
                        _merge_cached_retirement(retired_missing, key, 0.0, previous)
                if missing_unattributed > 0.0:
                    offsets[_UNATTRIBUTED_CACHED_KEY] = (
                        offsets.get(_UNATTRIBUTED_CACHED_KEY, 0.0) + missing_unattributed
                    )
                    _merge_cached_retirement(
                        retired_missing, _UNATTRIBUTED_CACHED_KEY, 0.0, missing_unattributed
                    )
                if not retired_missing:
                    self._retired_cached_missing.pop(identity, None)
            elif cause.startswith("drop:"):
                key = cause[len("drop:") :]
                if key not in raw_now:
                    last.pop(key, None)
        absorbed = _absorb_cached_drop(drop_causes, last, raw_now, offsets, unattributed_lost)
        if absorbed:
            retired_drops = self._retired_cached_drops.setdefault(identity, {})
            for key, (baseline, share) in absorbed.items():
                _merge_cached_retirement(
                    retired_drops,
                    key,
                    baseline,
                    share,
                    _unattributed_cached(raw_now) if key == "cached" else 0.0,
                )

        # Label-less attribution (tensorfold/llama.cpp) can change model id
        # without a series-presence anomaly; rebind by dropping stale keys.
        if label_less:
            for name in vanished_models:
                for prefix in ("prompt:", "completion:", "cached:"):
                    last.pop(f"{prefix}{name}", None)

        if not restart_signal and threshold_restart:
            for key, previous in list(last.items()):
                if key in raw_now:
                    continue
                raw_now[key] = 0.0
                if previous > 0.0:
                    restart_advance.add(key)

        # Commit restart-signal snapshots only on a healthy scrape.
        if start_time is not None:
            self._last_start[identity] = dict(start_time)
        else:
            self._last_start.pop(identity, None)
        self._last_created[identity] = dict(created)
        self._last_engines[identity] = dict(current_engine_map)

        if restart_signal:
            # Explicit restart: every previously-seen counter restarts from
            # zero, so carry its entire last raw value into the offset.
            # Replace the raw snapshot with the current series (dropping
            # vanished model keys) so they cannot freeze later scrapes.
            for key, previous in list(last.items()):
                offsets[key] = offsets.get(key, 0.0) + previous
            last.clear()
            for key, raw in raw_now.items():
                last[key] = raw
        else:
            for key, raw in raw_now.items():
                previous = last.get(key)
                if previous is not None and key in restart_advance and raw < previous:
                    offsets[key] = offsets.get(key, 0.0) + previous
                last[key] = raw

        def reported(key: str) -> float:
            return raw_now.get(key, 0.0) + offsets.get(key, 0.0)

        prompt = reported("prompt")
        completion = reported("completion")
        cached = min(max(reported("cached"), 0.0), prompt)
        per_model: dict[str, Any] = {}
        for name in current_models:
            model_prompt = reported(f"prompt:{name}")
            model_completion = reported(f"completion:{name}")
            model_cached = min(max(reported(f"cached:{name}"), 0.0), model_prompt)
            per_model[name] = {
                "prompt": model_prompt,
                "completion": model_completion,
                "cached": model_cached,
                "total": model_prompt + model_completion,
            }
        return {
            "prompt_tokens": prompt,
            "completion_tokens": completion,
            "cached_tokens": cached,
            "tokens_total": prompt + completion,
            "per_model": per_model,
            "sampled_at": now_iso(),
        }


def _timestamp_changed(
    previous: Mapping[str, float] | None, current: Mapping[str, float] | None
) -> bool:
    """True only when a same-key timestamp series changed value.

    Series additions and removals are ignored: presence is handled by the
    series-anomaly logic, never misread as a restart.
    """
    if not previous or not current:
        return False
    for key, value in current.items():
        old = previous.get(key)
        if old is not None and old != value:
            return True
    return False


EngineSeriesDetail = tuple[str | None, str | None, float]


def _normalise_engines(value: object) -> dict[str, EngineSeriesDetail]:
    """Coerce parser engine-series data into ``series -> (bucket, model, value)``."""
    if isinstance(value, (set, frozenset, list, tuple)):
        # Presence-only legacy shape (series identities without values): can
        # still drive anomaly detection and rebase without double counting.
        return {series: (None, None, 0.0) for series in value if isinstance(series, str)}
    if not isinstance(value, Mapping):
        return {}
    engines: dict[str, EngineSeriesDetail] = {}
    for series, detail in value.items():
        if not isinstance(series, str):
            continue
        if isinstance(detail, (tuple, list)) and len(detail) == 3:
            bucket, model, raw_value = detail
        elif isinstance(detail, Mapping):
            bucket = detail.get("bucket")
            model = detail.get("model")
            raw_value = detail.get("value")
        else:
            continue
        if not isinstance(bucket, str):
            bucket = None
        if not isinstance(model, str):
            model = None
        if isinstance(raw_value, bool) or not isinstance(raw_value, (int, float)):
            continue
        try:
            number = float(raw_value)
        except (OverflowError, TypeError, ValueError):
            continue
        if not math.isfinite(number):
            continue
        engines[series] = (bucket, model, number)
    return engines


def _working_last_after_retirement(
    presence_causes: set[str],
    prev_engine_map: Mapping[str, EngineSeriesDetail],
    last: Mapping[str, float],
) -> dict[str, float]:
    """Copy of ``last`` with confirmed vanished model/engine shares subtracted."""
    working = dict(last)
    for cause in presence_causes:
        if not cause.startswith("engine:"):
            continue
        detail = prev_engine_map.get(cause[len("engine:") :])
        if detail is None:
            continue
        bucket, model, value = detail
        if bucket is None or value <= 0.0:
            continue
        if bucket in working:
            working[bucket] = max(working[bucket] - value, 0.0)
        if model is not None:
            key = f"{bucket}:{model}"
            if key in working:
                working[key] = max(working[key] - value, 0.0)
    for cause in presence_causes:
        if not cause.startswith("model:"):
            continue
        name = cause[len("model:") :]
        for prefix, total_key in (
            ("prompt:", "prompt"),
            ("completion:", "completion"),
            ("cached:", "cached"),
        ):
            key = f"{prefix}{name}"
            previous = working.pop(key, None)
            if previous is not None and total_key in working:
                working[total_key] = max(working[total_key] - previous, 0.0)
    return working


def _retire_engine_series(
    detail: EngineSeriesDetail, last: dict[str, float], offsets: dict[str, float]
) -> None:
    """Retire one vanished engine series into the offsets (lifetime continuity)."""
    bucket, model, value = detail
    if bucket is None or value <= 0.0:
        return
    offsets[bucket] = offsets.get(bucket, 0.0) + value
    if bucket in last:
        last[bucket] = max(last[bucket] - value, 0.0)
    if model is not None:
        key = f"{bucket}:{model}"
        offsets[key] = offsets.get(key, 0.0) + value
        if key in last:
            last[key] = max(last[key] - value, 0.0)


def _subtract_offset(key: str, amount: float, offsets: dict[str, float]) -> None:
    """Subtract a retired share from one offset, never going negative."""
    offsets[key] = max(offsets.get(key, 0.0) - amount, 0.0)


def _rebind_engine_series(
    retired: EngineSeriesDetail, current: EngineSeriesDetail, offsets: dict[str, float]
) -> None:
    """Re-bind a retired engine series when it returns.

    A returning raw value at or above the retired share means the engine
    continued and the raw already includes its lifetime, so the retired
    share is removed from the offsets. A lower raw means the engine
    restarted from zero, so the retired share is kept for monotonicity.
    """
    bucket, model, value = retired
    if bucket is None or value <= 0.0:
        return
    if current[2] < value:
        return
    _subtract_offset(bucket, value, offsets)
    if model is not None:
        _subtract_offset(f"{bucket}:{model}", value, offsets)


def _rebind_model_shares(
    name: str,
    shares: Mapping[str, float],
    raw_now: Mapping[str, float],
    offsets: dict[str, float],
) -> dict[str, float]:
    """Re-bind retired shares for one returning model.

    Returns the shares that could not be evaluated yet (their counter family
    is absent from this scrape, e.g. a cached family that has not returned).
    """
    remaining: dict[str, float] = {}
    for counter, share in shares.items():
        per_key = f"{counter}:{name}"
        raw = raw_now.get(per_key)
        if raw is None:
            remaining[counter] = share
            continue
        if counter == "cached" and raw <= 0.0:
            # A zero cached bucket can mean the cache series is absent from a
            # partial family response; keep the share pending, never settle it.
            remaining[counter] = share
            continue
        if raw >= share:
            _subtract_offset(counter, share, offsets)
            _subtract_offset(per_key, share, offsets)
        # raw < share: the model restarted from zero; keep the offsets.
    return remaining


def _merge_cached_retirement(
    retirements: dict[str, _CachedRetirement],
    key: str,
    baseline: float,
    share: float,
    unattributed: float = 0.0,
) -> None:
    """Fold a newly absorbed cached share into the retirement ledger."""
    existing = retirements.get(key)
    if existing is None:
        retirements[key] = _CachedRetirement(
            baseline=baseline,
            share=share,
            pending=share,
            pre=baseline + share,
            unattributed=unattributed,
        )
        return
    existing.share += share
    existing.pending += share
    existing.baseline = baseline
    existing.pre = baseline + existing.share
    existing.unattributed = unattributed


def _rebind_cached_retirements(
    retirements: dict[str, _CachedRetirement],
    raw_now: Mapping[str, float],
    offsets: dict[str, float],
) -> float:
    """Reconcile retired cached shares against a returning cached family.

    Per-model shares settle independently (continued when the returning raw
    reached the pre-drop total; otherwise the offset is kept permanently for
    monotonicity). Shares whose cached bucket is zero in a partially present
    family stay pending so a later full return cannot double count. The
    aggregate offset is reconciled from the per-model outcomes; an unattributed
    aggregate share is only subtracted once the family raw reaches the
    pre-drop aggregate total. Returns any unattributed baseline loss absorbed
    in this call so a concurrent aggregate drop is not counted twice.
    """
    if not retirements:
        return 0.0
    raw_cached = raw_now.get("cached")
    if raw_cached is None:
        return 0.0
    aggregate = retirements.get("cached")
    unattributed_lost = 0.0
    for key in [key for key in retirements if key.startswith("cached:")]:
        raw = _unattributed_cached(raw_now) if key == _UNATTRIBUTED_CACHED_KEY else raw_now.get(key)
        if raw is None:
            continue
        entry = retirements[key]
        if raw <= entry.baseline:
            # Still at the dropped baseline (or 0 in a partial family):
            # keep waiting for a real return.
            continue
        if raw >= entry.pre:
            _subtract_offset(key, entry.share, offsets)
            _subtract_offset("cached", entry.share, offsets)
            if aggregate is not None:
                aggregate.share = max(aggregate.share - entry.share, 0.0)
                aggregate.pending = max(aggregate.pending - entry.share, 0.0)
        else:
            # Returned between the dropped baseline and the pre-drop total:
            # restarted/baseline growth, so the retained offset stays forever.
            if aggregate is not None:
                aggregate.pending = max(aggregate.pending - entry.share, 0.0)
        retirements.pop(key, None)

    if aggregate is not None and aggregate.unattributed > 0.0:
        current_unattributed = _unattributed_cached(raw_now)
        if current_unattributed < aggregate.unattributed:
            lost = aggregate.unattributed - current_unattributed
            unattributed_lost += lost
            offsets["cached"] = offsets.get("cached", 0.0) + lost
            offsets[_UNATTRIBUTED_CACHED_KEY] = offsets.get(_UNATTRIBUTED_CACHED_KEY, 0.0) + lost
            aggregate.share += lost
            aggregate.pending += lost
            sentinel = retirements.get(_UNATTRIBUTED_CACHED_KEY)
            if sentinel is None:
                retirements[_UNATTRIBUTED_CACHED_KEY] = _CachedRetirement(
                    baseline=current_unattributed,
                    share=lost,
                    pending=lost,
                    pre=aggregate.unattributed,
                )
            else:
                sentinel.share += lost
                sentinel.pending += lost
                sentinel.baseline = current_unattributed
                sentinel.pre = sentinel.baseline + sentinel.share
        aggregate.unattributed = current_unattributed

    if any(key.startswith("cached:") for key in retirements):
        return unattributed_lost
    if aggregate is None or raw_cached <= aggregate.baseline:
        return unattributed_lost
    if aggregate.pending > 0.0 and raw_cached >= aggregate.pre:
        _subtract_offset("cached", aggregate.pending, offsets)
    retirements.pop("cached", None)
    return unattributed_lost


def _absorb_cached_drop(
    drop_causes: set[str],
    last: Mapping[str, float],
    raw_now: Mapping[str, float],
    offsets: dict[str, float],
    unattributed_lost: float = 0.0,
) -> dict[str, tuple[float, float]]:
    """Absorb confirmed permanent cached drops into offsets (monotonic cached).

    Returns ``(baseline, share)`` per offset key — the dropped raw baseline and
    the absorbed difference — so a later return can be compared against the
    pre-drop total (``baseline + share``) instead of the absorbed diff alone.
    Unattributed totals-only cached loss is returned under the sentinel key
    (its own baseline/pre total) rather than folded into the generic aggregate
    share. ``unattributed_lost`` was already absorbed from the aggregate
    baseline by the retirement reconciliation and is excluded from the new
    aggregate diff.
    """
    absorbed: dict[str, tuple[float, float]] = {}
    model_drop_total = 0.0
    aggregate_drop = False
    for cause in drop_causes:
        if cause == "drop:cached":
            aggregate_drop = True
            continue
        if not cause.startswith("drop:cached:"):
            continue
        key = cause[len("drop:") :]
        previous = last.get(key)
        raw = raw_now.get(key)
        if previous is not None and raw is not None and raw < previous:
            diff = previous - raw
            offsets[key] = offsets.get(key, 0.0) + diff
            prior_share = absorbed.get(key, (raw, 0.0))[1]
            absorbed[key] = (raw, prior_share + diff)
            model_drop_total += diff
    aggregate_diff = 0.0
    unattributed_diff = 0.0
    current_unattributed = _unattributed_cached(raw_now)
    if aggregate_drop:
        previous = last.get("cached")
        raw = raw_now.get("cached")
        if previous is not None and raw is not None and raw < previous:
            aggregate_diff = previous - raw
        # An unattributed (totals-only) cached share can disappear in the
        # same confirmed drop as a model cached drop (or before it): absorb
        # that loss under its own sentinel rather than leaving it inside the
        # generic aggregate share, so a later return reconciles against the
        # sentinel baseline/pre total. ``unattributed_lost`` was already
        # absorbed by the retirement reconciliation on this scrape.
        previous_unattributed = _unattributed_cached(last)
        lost_total = max(previous_unattributed - current_unattributed, 0.0)
        unattributed_diff = max(lost_total - unattributed_lost, 0.0)
    if unattributed_diff > 0.0:
        offsets[_UNATTRIBUTED_CACHED_KEY] = (
            offsets.get(_UNATTRIBUTED_CACHED_KEY, 0.0) + unattributed_diff
        )
        prior_unattributed = absorbed.get(_UNATTRIBUTED_CACHED_KEY, (current_unattributed, 0.0))[1]
        absorbed[_UNATTRIBUTED_CACHED_KEY] = (
            current_unattributed,
            prior_unattributed + unattributed_diff,
        )
    remaining_aggregate_drop = max(aggregate_diff - unattributed_lost, 0.0)
    add_total = max(model_drop_total + unattributed_diff, remaining_aggregate_drop)
    if add_total > 0.0:
        baseline = raw_now.get("cached", 0.0)
        offsets["cached"] = offsets.get("cached", 0.0) + add_total
        prior_total = absorbed.get("cached", (baseline, 0.0))[1]
        absorbed["cached"] = (baseline, prior_total + add_total)
    return absorbed


def _retire_model(name: str, last: dict[str, float], offsets: dict[str, float]) -> dict[str, float]:
    """Permanently retire a vanished model, keeping aggregate totals continuous.

    Returns the retired per-counter shares so the caller can re-bind them if
    the model returns. Existing per-model offsets (e.g. from a retired engine
    re-bind) are preserved and the vanished raw share is added to them so a
    restarted model return keeps per-model continuity.
    """
    shares: dict[str, float] = {}
    for prefix, total_key in (
        ("prompt:", "prompt"),
        ("completion:", "completion"),
        ("cached:", "cached"),
    ):
        key = f"{prefix}{name}"
        previous = last.pop(key, None)
        if previous is None:
            continue
        offsets[total_key] = offsets.get(total_key, 0.0) + previous
        if total_key in last:
            last[total_key] = max(last[total_key] - previous, 0.0)
        if previous > 0.0:
            offsets[key] = offsets.get(key, 0.0) + previous
            shares[total_key] = shares.get(total_key, 0.0) + previous
    return shares


def _models_in_keys(last: Mapping[str, float]) -> set[str]:
    """Model names represented by the stored per-model raw keys."""
    names: set[str] = set()
    for key in last:
        for prefix in ("prompt:", "completion:", "cached:"):
            if key.startswith(prefix):
                names.add(key[len(prefix) :])
                break
    return names


def _is_reset_drop(raw: float, previous: float) -> bool:
    """Threshold restart rule: a drop to ≤ half the last raw value."""
    return previous > 0.0 and raw <= previous * _RESET_DROP_RATIO


__all__ = [
    "MAX_METRICS_BODY_BYTES",
    "METRICS_CONNECT_TIMEOUT",
    "METRICS_TIMEOUT",
    "MetricsScraper",
    "parse_llamacpp_counters",
    "parse_tensorfold_counters",
    "parse_vllm_counters",
]
