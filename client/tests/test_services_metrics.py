# SPDX-FileCopyrightText: 2026 Mieszko Syty
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# This file is part of jolt-agent, free software: you can redistribute
# it and/or modify it under the terms of the GNU Affero General Public
# License as published by the Free Software Foundation, either version 3
# of the License, or (at your option) any later version.

"""Engine-counter scrape — vLLM
Prometheus parse (INCLUDING the cached counters), reset-safe
offsets, honesty skips (ollama/auth-gated), payload shape, and the
DEDICATED metrics-loop wiring (the scrape is decoupled from the
fingerprint scan; litellm is not scraped at all).

Recorded shapes mirror the live probes (2026-12-16): vLLM
(``vllm:prompt_tokens_total`` with ``model_name``/``engine`` labels;
``vllm:prompt_tokens_by_source_total`` with a ``source`` label —
``local_cache_hit`` and ``external_kv_transfer`` are the cached sources;
``vllm:prompt_tokens_cached_total`` is the explicit cached total and
``vllm:prefix_cache_hits_total`` / ``external_prefix_cache_hits_total``
serve the generous fallback).
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

import aiohttp
import pytest
from aiohttp import web

from jolt_agent.services import metrics as metrics_module
from jolt_agent.services.metrics import (
    MetricsScraper,
    parse_llamacpp_counters,
    parse_tensorfold_counters,
    parse_tensorfold_health_live,
    parse_vllm_counters,
)
from jolt_agent.services.probe import (
    CustomProbe,
    ScanTarget,
    ServicesProber,
    _ProbeContext,
)

# --------------------------------------------------------------------------
# Recorded Prometheus body (live :6001 shape, trimmed — cache lines)
# --------------------------------------------------------------------------

VLLM_METRICS = """# HELP vllm:prompt_tokens_total Number of prefill tokens processed.
# TYPE vllm:prompt_tokens_total counter
vllm:prompt_tokens_total{engine="0",model_name="Qwen4-35B"} 8.42959747e+08
vllm:prompt_tokens_total{engine="1",model_name="Qwen4-35B"} 1.0e+07
# HELP vllm:generation_tokens_total Number of generation tokens processed.
# TYPE vllm:generation_tokens_total counter
vllm:generation_tokens_total{engine="0",model_name="Qwen4-35B"} 6.136196e+06
vllm:generation_tokens_total{engine="1",model_name="other/model"} 5.0
# HELP vllm:prompt_tokens_by_source_total Number of prompt tokens by source.
# TYPE vllm:prompt_tokens_by_source_total counter
vllm:prompt_tokens_by_source_total{model_name="Qwen4-35B",source="local_compute"} 1.4688491e+07
vllm:prompt_tokens_by_source_total{model_name="Qwen4-35B",source="local_cache_hit"} 8.38096384e+08
vllm:prompt_tokens_by_source_total{model_name="Qwen4-35B",source="external_kv_transfer"} 0.0
# HELP vllm:prefix_cache_hits_total Prefix cache hits, in terms of number of cached tokens.
# TYPE vllm:prefix_cache_hits_total counter
vllm:prefix_cache_hits_total{model_name="Qwen4-35B"} 8.38096384e+08
# HELP vllm:request_success_total Some unrelated counter.
# TYPE vllm:request_success_total counter
vllm:request_success_total{model_name="Qwen4-35B"} 42
vllm:prompt_tokens_total{model_name="weird"} NaN
"""

QWEN = "Qwen4-35B"

# The same body WITHOUT the by-source family — the fallback shape serves.
VLLM_METRICS_FALLBACK = """vllm:prompt_tokens_total{model_name="m"} 100
vllm:generation_tokens_total{model_name="m"} 10
vllm:prefix_cache_hits_total{model_name="m"} 60
vllm:prefix_cache_queries_total{model_name="m"} 90
"""

# Recorded tensorfold shape (live :8888, trimmed): label-less aggregate
# counters under the tensorfold: prefix + unrelated counters/histograms.
TENSORFOLD_METRICS = """# HELP tensorfold:prompt_tokens_total Prompt tokens of finished requests.
# TYPE tensorfold:prompt_tokens_total counter
tensorfold:prompt_tokens_total 6257868
# HELP tensorfold:prompt_tokens_cached_total Prompt tokens restored from kept prompt states.
# TYPE tensorfold:prompt_tokens_cached_total counter
tensorfold:prompt_tokens_cached_total 5693024
# HELP tensorfold:generation_tokens_total Generated tokens of finished requests.
# TYPE tensorfold:generation_tokens_total counter
tensorfold:generation_tokens_total 50042
# HELP tensorfold:requests_started_total Requests admitted.
# TYPE tensorfold:requests_started_total counter
tensorfold:requests_started_total 41
# HELP tensorfold:prompt_cache_lookups_total Finished requests by cache reason.
# TYPE tensorfold:prompt_cache_lookups_total counter
tensorfold:prompt_cache_lookups_total{reason="none"} 12
# HELP tensorfold:request_latency_seconds Seconds from arrival to reply.
# TYPE tensorfold:request_latency_seconds histogram
tensorfold:request_latency_seconds_bucket{le="+Inf"} 41
tensorfold:request_latency_seconds_count 41
tensorfold:request_latency_seconds_sum 1031.05
# HELP tensorfold:process_start_time_seconds Process start.
# TYPE tensorfold:process_start_time_seconds gauge
tensorfold:process_start_time_seconds 1798110275
tensorfold:prompt_tokens_total 1.0
tensorfold:prompt_tokens_total{model_name="ignored"} NaN
tensorfold:prompt_tokens_created 1.8e9
"""
TENSORFOLD_MODEL = "DeepSeek-V4.1-Flash-1214-DERISKED"


# --------------------------------------------------------------------------
# Parser
# --------------------------------------------------------------------------


def test_parse_vllm_counters_sums_engines_and_models() -> None:
    counters = parse_vllm_counters(VLLM_METRICS)
    assert counters is not None
    # 8.42959747e8 + 1.0e7 (same model, two engines); NaN sample dropped.
    assert counters["prompt"] == 8.42959747e8 + 1.0e7
    assert counters["completion"] == 6.136196e6 + 5.0
    # the PRIMARY cached source wins — the identical fallback value
    # never double-counts, and the other sources stay out of the cached sum.
    assert counters["cached"] == 8.38096384e8
    assert counters["cached"] <= counters["prompt"]  # verified live invariant
    assert counters["models"][QWEN] == {
        "prompt": 8.42959747e8 + 1.0e7,
        "completion": 6.136196e6,
        "cached": 8.38096384e8,
    }
    assert counters["models"]["other/model"] == {"prompt": 0.0, "completion": 5.0, "cached": 0.0}
    assert "cached" in counters["present"]
    assert counters["start_time"] is None


def test_parse_vllm_counters_fallback_when_by_source_absent() -> None:
    counters = parse_vllm_counters(VLLM_METRICS_FALLBACK)
    assert counters is not None
    assert counters["cached"] == 60.0  # the hits counter — NOT the queries
    assert counters["models"]["m"]["cached"] == 60.0


def test_parse_vllm_counters_counts_external_kv_transfer_as_cached() -> None:
    body = (
        'vllm:prompt_tokens_total{model_name="m"} 100\n'
        'vllm:generation_tokens_total{model_name="m"} 5\n'
        'vllm:prompt_tokens_by_source_total{engine="0",model_name="m",'
        'source="local_compute"} 50\n'
        'vllm:prompt_tokens_by_source_total{engine="0",model_name="m",'
        'source="local_cache_hit"} 30\n'
        'vllm:prompt_tokens_by_source_total{engine="0",model_name="m",'
        'source="external_kv_transfer"} 20\n'
        'vllm:prefix_cache_hits_total{engine="0",model_name="m"} 30\n'
        'vllm:external_prefix_cache_hits_total{engine="0",model_name="m"} 20\n'
    )
    counters = parse_vllm_counters(body)
    assert counters is not None
    assert counters["cached"] == 50.0  # local_cache_hit + external_kv_transfer
    assert counters["models"]["m"]["cached"] == 50.0
    assert "cached" in counters["present"]
    external_series = next(
        series for series in counters["engine_series"] if "external_kv_transfer" in series
    )
    assert counters["engine_series"][external_series][0] == "cached"
    local_series = next(
        series for series in counters["engine_series"] if "local_cache_hit" in series
    )
    assert counters["engine_series"][local_series][0] == "cached"
    fallback_series = next(
        series for series in counters["engine_series"] if "prefix_cache_hits" in series
    )
    assert counters["engine_series"][fallback_series][0] is None


def test_parse_vllm_counters_explicit_cached_total_preferred_over_hits() -> None:
    body = (
        'vllm:prompt_tokens_total{model_name="m"} 100\n'
        'vllm:generation_tokens_total{model_name="m"} 5\n'
        'vllm:prompt_tokens_cached_total{engine="0",model_name="m"} 70\n'
        'vllm:prefix_cache_hits_total{model_name="m"} 40\n'
        'vllm:external_prefix_cache_hits_total{model_name="m"} 20\n'
    )
    counters = parse_vllm_counters(body)
    assert counters is not None
    # Explicit total wins; the cache-hit families are not added on top.
    assert counters["cached"] == 70.0
    assert counters["models"]["m"]["cached"] == 70.0
    assert "cached" in counters["present"]
    cached_total_series = next(
        series for series in counters["engine_series"] if "prompt_tokens_cached_total" in series
    )
    assert counters["engine_series"][cached_total_series][0] == "cached"


def test_parse_vllm_counters_explicit_cached_total_preferred_over_by_source() -> None:
    # The explicit total wins when present — its 49 differs from the
    # by-source sum 30 + 20 = 50 (the vLLM recomputed-token edge); the
    # shapes never add together and the by-source lines stay out of the
    # chosen cached bucket.
    body = (
        'vllm:prompt_tokens_total{model_name="m"} 100\n'
        'vllm:generation_tokens_total{model_name="m"} 5\n'
        'vllm:prompt_tokens_by_source_total{engine="0",model_name="m",'
        'source="local_cache_hit"} 30\n'
        'vllm:prompt_tokens_by_source_total{engine="0",model_name="m",'
        'source="external_kv_transfer"} 20\n'
        'vllm:prompt_tokens_cached_total{engine="0",model_name="m"} 49\n'
        'vllm:prefix_cache_hits_total{engine="0",model_name="m"} 80\n'
    )
    counters = parse_vllm_counters(body)
    assert counters is not None
    assert counters["cached"] == 49.0
    assert counters["models"]["m"]["cached"] == 49.0
    assert "cached" in counters["present"]
    for series, (bucket_name, _model, _value) in counters["engine_series"].items():
        if "prompt_tokens_cached_total" in series:
            assert bucket_name == "cached"
        else:
            assert bucket_name is None


def test_parse_vllm_counters_explicit_cached_total_wins_over_empty_by_source() -> None:
    # The by-source family exists but serves only a non-cached source: the
    # explicit cached total is still preferred (not read as 0).
    body = (
        'vllm:prompt_tokens_total{model_name="m"} 100\n'
        'vllm:generation_tokens_total{model_name="m"} 5\n'
        'vllm:prompt_tokens_by_source_total{model_name="m",source="local_compute"} 100\n'
        'vllm:prompt_tokens_cached_total{model_name="m"} 25\n'
        'vllm:prefix_cache_hits_total{model_name="m"} 60\n'
    )
    counters = parse_vllm_counters(body)
    assert counters is not None
    assert counters["cached"] == 25.0
    assert counters["models"]["m"]["cached"] == 25.0


def test_parse_vllm_counters_cached_total_absent_uses_by_source_sum() -> None:
    # Without prompt_tokens_cached_total the by-source sum (including the
    # nonzero external source) is the chosen cached shape; the cache-hit
    # fallback is never added on top.
    body = (
        'vllm:prompt_tokens_total{model_name="m"} 100\n'
        'vllm:generation_tokens_total{model_name="m"} 5\n'
        'vllm:prompt_tokens_by_source_total{model_name="m",source="local_compute"} 40\n'
        'vllm:prompt_tokens_by_source_total{model_name="m",source="local_cache_hit"} 30\n'
        'vllm:prompt_tokens_by_source_total{model_name="m",source="external_kv_transfer"} 20\n'
        'vllm:prefix_cache_hits_total{model_name="m"} 30\n'
        'vllm:external_prefix_cache_hits_total{model_name="m"} 20\n'
    )
    counters = parse_vllm_counters(body)
    assert counters is not None
    assert counters["cached"] == 50.0  # 30 + 20, hits not double-counted
    assert counters["models"]["m"]["cached"] == 50.0


def test_parse_vllm_counters_fallback_sums_local_and_external_hits() -> None:
    body = (
        'vllm:prompt_tokens_total{model_name="m"} 100\n'
        'vllm:generation_tokens_total{model_name="m"} 5\n'
        'vllm:prefix_cache_hits_total{model_name="m"} 60\n'
        'vllm:external_prefix_cache_hits_total{model_name="m"} 25\n'
    )
    counters = parse_vllm_counters(body)
    assert counters is not None
    assert counters["cached"] == 85.0
    assert counters["models"]["m"]["cached"] == 85.0


def test_parse_vllm_counters_by_source_family_disables_fallback() -> None:
    # The by-source family EXISTS but serves no cache hits: the authoritative
    # answer is 0 — the fallback family must not resurrect a phantom value.
    body = (
        'vllm:prompt_tokens_total{model_name="m"} 100\n'
        'vllm:generation_tokens_total{model_name="m"} 0\n'
        'vllm:prompt_tokens_by_source_total{model_name="m",source="local_compute"} 100\n'
        'vllm:prefix_cache_hits_total{model_name="m"} 60\n'
    )
    counters = parse_vllm_counters(body)
    assert counters is not None
    assert counters["cached"] == 0.0


def test_parse_vllm_counters_without_labels_or_bodies() -> None:
    counters = parse_vllm_counters(
        "vllm:prompt_tokens_total 12\nvllm:generation_tokens_total 3\nnot a metric\n"
    )
    assert counters is not None
    assert {k: counters[k] for k in ("prompt", "completion", "cached", "models")} == {
        "prompt": 12.0,
        "completion": 3.0,
        "cached": 0.0,
        "models": {},
    }
    assert "cached" not in counters["present"]  # no cache family observed
    assert parse_vllm_counters("# empty") is None


def test_parse_vllm_counters_requires_core_families() -> None:
    # Missing a core family is a transient/partial body: None, never zeros.
    assert parse_vllm_counters('vllm:prompt_tokens_total{model_name="m"} 100\n') is None
    assert parse_vllm_counters('vllm:generation_tokens_total{model_name="m"} 10\n') is None
    assert parse_vllm_counters("vllm:request_success_total 42\n") is None


def test_parse_vllm_counters_clamps_cached_to_prompt() -> None:
    # A transient/foreign sample with cached > prompt is clamped to the
    # prompt span so the downstream split never over-prices cache reads.
    body = (
        'vllm:prompt_tokens_total{model_name="m"} 100\n'
        'vllm:generation_tokens_total{model_name="m"} 5\n'
        'vllm:prompt_tokens_by_source_total{model_name="m",source="local_cache_hit"} 140\n'
    )
    counters = parse_vllm_counters(body)
    assert counters is not None
    assert counters["cached"] == 100.0
    assert counters["models"]["m"]["cached"] == 100.0


def test_parse_tensorfold_counters_sums_and_ignores_other_series() -> None:
    counters = parse_tensorfold_counters(TENSORFOLD_METRICS)
    assert counters is not None
    assert {k: counters[k] for k in ("prompt", "completion", "cached", "models")} == {
        "prompt": 6257868.0 + 1.0,
        "completion": 50042.0,
        "cached": 5693024.0,
        "models": {},
    }
    assert counters["start_time"] == {"process_start_time_seconds": 1798110275.0}
    assert counters["created"] == {"prompt_tokens": 1.8e9}
    assert "cached" in counters["present"]
    assert parse_tensorfold_counters("# empty") is None


def test_parse_tensorfold_live_gauges_leave_counters_unchanged() -> None:
    body = (
        "tensorfold:prompt_tokens_total 100\n"
        "tensorfold:generation_tokens_total 20\n"
        "tensorfold:prompt_tokens_cached_total 60\n"
        "tensorfold:requests_running 1\n"
        "tensorfold:requests_waiting 2\n"
        "tensorfold:generation_tokens_running 37\n"
    )
    counters = parse_tensorfold_counters(body)
    assert counters is not None
    assert counters["prompt"] == 100.0
    assert counters["completion"] == 20.0
    assert counters["cached"] == 60.0
    assert counters["live_gauges"] == {
        "requests_running": 1.0,
        "requests_waiting": 2.0,
        "generation_tokens_running": 37.0,
    }
    assert "live_gauges" in counters
    assert parse_tensorfold_counters("# empty") is None


def test_parse_tensorfold_health_live_valid_and_invalid() -> None:
    valid = (
        '{"model_ids": ["m"], "warming": false, '
        '"live": {"decode_tokens_per_second": 42.5, '
        '"prefill_tokens_per_second": 120.0}, '
        '"connections": 1, "waiting": 3}'
    )
    parsed = parse_tensorfold_health_live(valid)
    assert parsed == {
        "decode_tps": 42.5,
        "prefill_tps": 120.0,
        "connections": 1.0,
        "waiting": 3.0,
    }
    # Partial/malformed/negative rate degrades to None (no live block).
    assert parse_tensorfold_health_live("not json") is None
    assert parse_tensorfold_health_live("[]") is None
    assert parse_tensorfold_health_live('{"live": {}}') is None
    assert parse_tensorfold_health_live('{"live": {"decode_tokens_per_second": 1.0}}') is None
    assert (
        parse_tensorfold_health_live(
            '{"live": {"decode_tokens_per_second": -1.0, "prefill_tokens_per_second": 2.0}}'
        )
        is None
    )
    assert (
        parse_tensorfold_health_live(
            '{"live": {"decode_tokens_per_second": NaN, "prefill_tokens_per_second": 2.0}}'
        )
        is None
    )


def test_parse_vllm_counters_created_gauges_never_match() -> None:
    # The prometheus_client ``_created`` gauges of BOTH cached families must
    # never leak into the counters (captured only as restart signals).
    body = (
        'vllm:prompt_tokens_by_source_created{model_name="m",source="local_cache_hit"} 1.8e+09\n'
        'vllm:prefix_cache_hits_created{model_name="m"} 1.8e+09\n'
        'vllm:prompt_tokens_total{model_name="m"} 5\n'
        'vllm:generation_tokens_total{model_name="m"} 0\n'
    )
    counters = parse_vllm_counters(body)
    assert counters is not None
    assert {k: counters[k] for k in ("prompt", "completion", "cached", "models")} == {
        "prompt": 5.0,
        "completion": 0.0,
        "cached": 0.0,
        "models": {"m": {"prompt": 5.0, "completion": 0.0, "cached": 0.0}},
    }
    assert counters["created"] == {
        "prompt_tokens_by_source{model_name='m',source='local_cache_hit'}": 1.8e9,
        "prefix_cache_hits{model_name='m'}": 1.8e9,
    }


LLAMACPP_METRICS = """# HELP llamacpp:prompt_tokens_total Number of prompt tokens processed.
# TYPE llamacpp:prompt_tokens_total counter
llamacpp:prompt_tokens_total 12500
# HELP llamacpp:tokens_predicted_total Number of generation tokens processed.
# TYPE llamacpp:tokens_predicted_total counter
llamacpp:tokens_predicted_total 3400
# HELP llamacpp:n_decode_total Total decode calls.
# TYPE llamacpp:n_decode_total counter
llamacpp:n_decode_total 17
# HELP llamacpp:process_start_time_seconds Process start.
# TYPE llamacpp:process_start_time_seconds gauge
llamacpp:process_start_time_seconds 1798110999
"""


def test_parse_llamacpp_counters_supported_when_metrics_enabled() -> None:
    counters = parse_llamacpp_counters(LLAMACPP_METRICS)
    assert counters is not None
    assert counters["prompt"] == 12500.0
    assert counters["completion"] == 3400.0
    assert counters["cached"] == 0.0
    assert counters["models"] == {}
    assert counters["start_time"] == {"process_start_time_seconds": 1798110999.0}
    assert "cached" not in counters["present"]
    assert parse_llamacpp_counters("# empty") is None


# --------------------------------------------------------------------------
# Reset-safe offsets
# --------------------------------------------------------------------------


def _raw(
    prompt: float,
    completion: float,
    models: dict[str, tuple[float, float, float]],
    cached: float = 0.0,
    *,
    start_time: dict[str, float] | None = None,
    created: dict[str, float] | None = None,
    label_less: bool = False,
    present: frozenset[str] | None = None,
    engine_series: dict[str, tuple[str | None, str | None, float]] | None = None,
) -> dict[str, Any]:
    return {
        "prompt": prompt,
        "completion": completion,
        "cached": cached,
        "models": {
            name: {"prompt": t[0], "completion": t[1], "cached": t[2]} for name, t in models.items()
        },
        "present": present or frozenset({"prompt", "completion", "cached"}),
        "engine_series": engine_series or {},
        "start_time": start_time,
        "created": created or {},
        "label_less": label_less,
    }


async def test_reset_absorbs_engine_restart_as_offset() -> None:
    scraper = MetricsScraper()
    models = {QWEN: (100.0, 40.0, 30.0)}
    first = scraper._adjusted(
        "vllm",
        6001,
        _raw(
            100.0,
            40.0,
            models,
            cached=30.0,
            start_time={"process_start_time_seconds": 1000.0},
        ),
    )
    assert first is not None
    assert (first["prompt_tokens"], first["completion_tokens"]) == (100.0, 40.0)
    assert first["cached_tokens"] == 30.0

    # Explicit restart signal: process_start_time_seconds changed.
    second = scraper._adjusted(
        "vllm",
        6001,
        _raw(
            5.0,
            2.0,
            {QWEN: (5.0, 2.0, 1.0)},
            cached=1.0,
            start_time={"process_start_time_seconds": 2000.0},
        ),
    )
    assert second is not None
    # Reported values stay monotonic: the offset absorbed the drop.
    assert second["prompt_tokens"] == 105.0
    assert second["completion_tokens"] == 42.0
    assert second["cached_tokens"] == 31.0  # the cached offset too
    assert second["per_model"][QWEN]["total"] == 147.0
    assert second["per_model"][QWEN]["cached"] == 31.0
    assert second["tokens_total"] == 147.0


async def test_restart_signal_advances_offset_even_when_raw_grew() -> None:
    scraper = MetricsScraper()
    first = scraper._adjusted(
        "vllm",
        6001,
        _raw(100.0, 10.0, {}, start_time={"process_start_time_seconds": 1000.0}),
    )
    assert first is not None
    # New process already accumulated more than the old raw total before the
    # scrape: the explicit start-time change still offsets by the old value.
    second = scraper._adjusted(
        "vllm",
        6001,
        _raw(150.0, 15.0, {}, start_time={"process_start_time_seconds": 2000.0}),
    )
    assert second is not None
    assert second["prompt_tokens"] == 250.0
    assert second["completion_tokens"] == 25.0


async def test_restart_created_gauge_change_advances_offset() -> None:
    scraper = MetricsScraper()
    created = {"prompt_tokens_total{model_name='m'}": 1.8e9}
    first = scraper._adjusted("vllm", 6001, _raw(100.0, 10.0, {}, created=created))
    assert first is not None
    # Small decrease (not a threshold drop) — only the _created change can
    # explain it as a restart.
    second = scraper._adjusted(
        "vllm",
        6001,
        _raw(90.0, 9.0, {}, created={"prompt_tokens_total{model_name='m'}": 1.9e9}),
    )
    assert second is not None
    assert second["prompt_tokens"] == 190.0
    assert second["completion_tokens"] == 19.0


async def test_start_time_series_presence_change_does_not_restart() -> None:
    scraper = MetricsScraper()
    start = {"process_start_time_seconds": 1000.0}
    first = scraper._adjusted("vllm", 6001, _raw(100.0, 10.0, {}, start_time=start))
    assert first is not None
    # A labelled process_start_time series appearing/disappearing must not be
    # mistaken for a restart (same-key timestamps did not change).
    labelled = {
        "process_start_time_seconds": 1000.0,
        "process_start_time_seconds{instance='b'}": 900.0,
    }
    second = scraper._adjusted("vllm", 6001, _raw(110.0, 11.0, {}, start_time=labelled))
    assert second is not None
    assert second["prompt_tokens"] == 110.0
    without = {"process_start_time_seconds{instance='b'}": 900.0}
    third = scraper._adjusted("vllm", 6001, _raw(120.0, 12.0, {}, start_time=without))
    assert third is not None
    assert third["prompt_tokens"] == 120.0


async def test_restart_with_model_removal_resumes_next_scrape() -> None:
    scraper = MetricsScraper()
    start = {"process_start_time_seconds": 1000.0}
    models = {"a": (60.0, 10.0, 0.0), "b": (40.0, 10.0, 0.0)}
    first = scraper._adjusted("vllm", 6001, _raw(100.0, 20.0, models, start_time=start))
    assert first is not None
    restarted = scraper._adjusted(
        "vllm",
        6001,
        _raw(
            50.0,
            5.0,
            {"a": (50.0, 5.0, 0.0)},
            start_time={"process_start_time_seconds": 2000.0},
        ),
    )
    assert restarted is not None
    assert restarted["prompt_tokens"] == 150.0
    # Next healthy scrape with the new process/model set must not freeze on
    # the vanished model b keys from before the restart.
    resumed = scraper._adjusted(
        "vllm",
        6001,
        _raw(
            60.0,
            6.0,
            {"a": (60.0, 6.0, 0.0)},
            start_time={"process_start_time_seconds": 2000.0},
        ),
    )
    assert resumed is not None
    assert resumed["prompt_tokens"] == 160.0
    assert set(resumed["per_model"]) == {"a"}


async def test_false_reset_without_signal_does_not_inflate_offset() -> None:
    scraper = MetricsScraper()
    start = {"process_start_time_seconds": 1000.0}
    first = scraper._adjusted("vllm", 6001, _raw(100.0, 10.0, {}, start_time=start))
    assert first is not None
    # Small decrease with no restart signal: treated as transient partial
    # scrape, no state/offset mutation, previous block retained by caller.
    anomalous = scraper._adjusted("vllm", 6001, _raw(90.0, 9.0, {}, start_time=start))
    assert anomalous is None
    assert scraper.outcome("vllm", 6001) == "anomaly"
    # Next healthy scrape returns the true raw lifetime — no inflated offset.
    healthy = scraper._adjusted("vllm", 6001, _raw(120.0, 12.0, {}, start_time=start))
    assert healthy is not None
    assert healthy["prompt_tokens"] == 120.0
    assert healthy["completion_tokens"] == 12.0


async def test_threshold_drop_without_signal_advances_offset() -> None:
    scraper = MetricsScraper()
    first = scraper._adjusted("vllm", 6001, _raw(1000.0, 100.0, {}))
    assert first is not None
    # 20 % of previous raw (<= 50 % threshold) is a restart indicator.
    second = scraper._adjusted("vllm", 6001, _raw(200.0, 20.0, {}))
    assert second is not None
    assert second["prompt_tokens"] == 1200.0
    assert second["completion_tokens"] == 120.0


async def test_genuine_zero_counters_are_reported_not_none() -> None:
    scraper = MetricsScraper()
    zeros = scraper._adjusted("vllm", 6001, _raw(0.0, 0.0, {QWEN: (0.0, 0.0, 0.0)}))
    assert zeros is not None
    assert zeros["prompt_tokens"] == 0.0
    assert zeros["completion_tokens"] == 0.0
    assert zeros["cached_tokens"] == 0.0
    assert scraper.outcome("vllm", 6001) is None  # direct helper call


async def test_series_disappearance_does_not_inflate_offsets() -> None:
    scraper = MetricsScraper()
    models = {QWEN: (60.0, 20.0, 10.0), "other/model": (40.0, 5.0, 0.0)}
    first = scraper._adjusted("vllm", 6001, _raw(100.0, 25.0, models, cached=10.0))
    assert first is not None
    # A model series vanishes for one scrape: partial totals must not look
    # like a reset (no offset inflation, previous block kept).
    partial = scraper._adjusted(
        "vllm", 6001, _raw(60.0, 20.0, {QWEN: (60.0, 20.0, 10.0)}, cached=10.0)
    )
    assert partial is None
    assert scraper.outcome("vllm", 6001) == "anomaly"
    healthy_models = {QWEN: (70.0, 25.0, 12.0), "other/model": (45.0, 6.0, 0.0)}
    healthy = scraper._adjusted("vllm", 6001, _raw(115.0, 31.0, healthy_models, cached=12.0))
    assert healthy is not None
    assert healthy["prompt_tokens"] == 115.0
    assert healthy["completion_tokens"] == 31.0
    assert set(healthy["per_model"]) == {QWEN, "other/model"}


async def test_cached_series_disappearance_does_not_inflate_cached_offset() -> None:
    scraper = MetricsScraper()
    models = {QWEN: (100.0, 20.0, 80.0)}
    first = scraper._adjusted("vllm", 6001, _raw(100.0, 20.0, models, cached=80.0))
    assert first is not None
    # Prompt/completion unchanged; only cached dropped to zero (transient
    # cache-hit series omission) — no core threshold reset, keep old block.
    anomaly = scraper._adjusted(
        "vllm", 6001, _raw(100.0, 20.0, {QWEN: (100.0, 20.0, 0.0)}, cached=0.0)
    )
    assert anomaly is None
    assert scraper.outcome("vllm", 6001) == "anomaly"
    # Recovery with true lifetime cached value: no inflated offset.
    healthy = scraper._adjusted(
        "vllm", 6001, _raw(110.0, 22.0, {QWEN: (110.0, 22.0, 85.0)}, cached=85.0)
    )
    assert healthy is not None
    assert healthy["cached_tokens"] == 85.0
    assert healthy["per_model"][QWEN]["cached"] == 85.0


async def test_created_series_presence_changes_do_not_inflate_offsets() -> None:
    # vLLM by-source cached series disappearing for one scrape changes the
    # _created gauge set, but must not be mistaken for a process restart.
    scraper = MetricsScraper()
    body_both = (
        'vllm:prompt_tokens_total{model_name="m"} 100\n'
        'vllm:generation_tokens_total{model_name="m"} 0\n'
        'vllm:prompt_tokens_by_source_total{model_name="m",source="local_compute"} 20\n'
        'vllm:prompt_tokens_by_source_total{model_name="m",source="local_cache_hit"} 80\n'
        'vllm:prompt_tokens_by_source_created{model_name="m",source="local_compute"} 1.79e9\n'
        'vllm:prompt_tokens_by_source_created{model_name="m",source="local_cache_hit"} 1.80e9\n'
    )
    first_counters = parse_vllm_counters(body_both)
    assert first_counters is not None
    first = scraper._adjusted("vllm", 6001, first_counters)
    assert first is not None
    assert (first["prompt_tokens"], first["cached_tokens"]) == (100.0, 80.0)

    body_partial = (
        'vllm:prompt_tokens_total{model_name="m"} 105\n'
        'vllm:generation_tokens_total{model_name="m"} 0\n'
        'vllm:prompt_tokens_by_source_total{model_name="m",source="local_compute"} 30\n'
        'vllm:prompt_tokens_by_source_created{model_name="m",source="local_compute"} 1.79e9\n'
    )
    partial_counters = parse_vllm_counters(body_partial)
    assert partial_counters is not None
    partial = scraper._adjusted("vllm", 6001, partial_counters)
    assert partial is None
    assert scraper.outcome("vllm", 6001) == "anomaly"

    body_recovered = (
        'vllm:prompt_tokens_total{model_name="m"} 110\n'
        'vllm:generation_tokens_total{model_name="m"} 0\n'
        'vllm:prompt_tokens_by_source_total{model_name="m",source="local_compute"} 25\n'
        'vllm:prompt_tokens_by_source_total{model_name="m",source="local_cache_hit"} 85\n'
        'vllm:prompt_tokens_by_source_created{model_name="m",source="local_compute"} 1.79e9\n'
        'vllm:prompt_tokens_by_source_created{model_name="m",source="local_cache_hit"} 1.80e9\n'
    )
    recovered_counters = parse_vllm_counters(body_recovered)
    assert recovered_counters is not None
    recovered = scraper._adjusted("vllm", 6001, recovered_counters)
    assert recovered is not None
    assert recovered["prompt_tokens"] == 110.0
    assert recovered["cached_tokens"] == 85.0


async def test_new_model_created_gauge_does_not_trigger_restart() -> None:
    scraper = MetricsScraper()
    body_one = (
        'vllm:prompt_tokens_total{model_name="a"} 100\n'
        'vllm:generation_tokens_total{model_name="a"} 10\n'
        'vllm:prompt_tokens_total_created{model_name="a"} 1.80e9\n'
    )
    first_counters = parse_vllm_counters(body_one)
    assert first_counters is not None
    first = scraper._adjusted("vllm", 6001, first_counters)
    assert first is not None
    assert first["prompt_tokens"] == 100.0

    body_two = (
        'vllm:prompt_tokens_total{model_name="a"} 120\n'
        'vllm:generation_tokens_total{model_name="a"} 12\n'
        'vllm:prompt_tokens_total{model_name="b"} 50\n'
        'vllm:generation_tokens_total{model_name="b"} 5\n'
        'vllm:prompt_tokens_total_created{model_name="a"} 1.80e9\n'
        'vllm:prompt_tokens_total_created{model_name="b"} 1.81e9\n'
    )
    second_counters = parse_vllm_counters(body_two)
    assert second_counters is not None
    second = scraper._adjusted("vllm", 6001, second_counters)
    assert second is not None
    assert second["prompt_tokens"] == 170.0
    assert second["completion_tokens"] == 17.0
    assert set(second["per_model"]) == {"a", "b"}


async def test_model_created_series_disappearance_recovers_without_offset() -> None:
    scraper = MetricsScraper()
    body_both = (
        'vllm:prompt_tokens_total{model_name="a"} 120\n'
        'vllm:prompt_tokens_total{model_name="b"} 80\n'
        'vllm:generation_tokens_total{model_name="a"} 12\n'
        'vllm:generation_tokens_total{model_name="b"} 8\n'
        'vllm:prompt_tokens_total_created{model_name="a"} 1.79e9\n'
        'vllm:prompt_tokens_total_created{model_name="b"} 1.80e9\n'
    )
    first_counters = parse_vllm_counters(body_both)
    assert first_counters is not None
    first = scraper._adjusted("vllm", 6001, first_counters)
    assert first is not None
    assert first["prompt_tokens"] == 200.0

    body_a_only = (
        'vllm:prompt_tokens_total{model_name="a"} 121\n'
        'vllm:generation_tokens_total{model_name="a"} 13\n'
        'vllm:prompt_tokens_total_created{model_name="a"} 1.79e9\n'
    )
    partial_counters = parse_vllm_counters(body_a_only)
    assert partial_counters is not None
    partial = scraper._adjusted("vllm", 6001, partial_counters)
    assert partial is None
    assert scraper.outcome("vllm", 6001) == "anomaly"

    body_both_recovered = (
        'vllm:prompt_tokens_total{model_name="a"} 125\n'
        'vllm:prompt_tokens_total{model_name="b"} 82\n'
        'vllm:generation_tokens_total{model_name="a"} 13\n'
        'vllm:generation_tokens_total{model_name="b"} 9\n'
        'vllm:prompt_tokens_total_created{model_name="a"} 1.79e9\n'
        'vllm:prompt_tokens_total_created{model_name="b"} 1.80e9\n'
    )
    recovered_counters = parse_vllm_counters(body_both_recovered)
    assert recovered_counters is not None
    recovered = scraper._adjusted("vllm", 6001, recovered_counters)
    assert recovered is not None
    assert recovered["prompt_tokens"] == 207.0
    assert recovered["completion_tokens"] == 22.0
    assert set(recovered["per_model"]) == {"a", "b"}


async def test_permanent_model_removal_prunes_baseline_and_resumes() -> None:
    scraper = MetricsScraper()
    models = {"a": (60.0, 10.0, 0.0), "b": (40.0, 10.0, 0.0)}
    first = scraper._adjusted("vllm", 6001, _raw(100.0, 20.0, models))
    assert first is not None
    assert (first["prompt_tokens"], first["completion_tokens"]) == (100.0, 20.0)

    # Model b disappears: first scrape is an anomaly, no offsets move.
    second = scraper._adjusted("vllm", 6001, _raw(60.0, 10.0, {"a": (60.0, 10.0, 0.0)}))
    assert second is None
    assert scraper.outcome("vllm", 6001) == "anomaly"

    # Still gone on the next scrape: confirmed permanent — prune b and the
    # metrics resume continuously (aggregate offsets absorb b's last value).
    third = scraper._adjusted("vllm", 6001, _raw(70.0, 12.0, {"a": (70.0, 12.0, 0.0)}))
    assert third is not None
    assert third["prompt_tokens"] == 110.0
    assert third["completion_tokens"] == 22.0
    assert set(third["per_model"]) == {"a"}
    last = scraper._last_raw[("vllm", 6001)]
    assert not any(key.startswith(("prompt:b", "completion:b", "cached:b")) for key in last)

    # Subsequent healthy scrapes keep working (no permanent anomaly freeze).
    fourth = scraper._adjusted("vllm", 6001, _raw(80.0, 13.0, {"a": (80.0, 13.0, 0.0)}))
    assert fourth is not None
    assert fourth["prompt_tokens"] == 120.0


async def test_permanent_cached_family_removal_resumes_with_zero_cached() -> None:
    scraper = MetricsScraper()
    models = {"a": (100.0, 10.0, 80.0)}
    first = scraper._adjusted("vllm", 6001, _raw(100.0, 10.0, models, cached=80.0))
    assert first is not None
    assert first["cached_tokens"] == 80.0

    no_cache_present = frozenset({"prompt", "completion"})
    second = scraper._adjusted(
        "vllm",
        6001,
        _raw(100.0, 10.0, models, present=no_cache_present),
    )
    assert second is None
    assert scraper.outcome("vllm", 6001) == "anomaly"

    third = scraper._adjusted(
        "vllm",
        6001,
        _raw(110.0, 12.0, {"a": (110.0, 12.0, 0.0)}, present=no_cache_present),
    )
    assert third is not None
    assert third["prompt_tokens"] == 110.0
    # Confirmed cached-family removal absorbs the previous cached lifetime
    # into the offsets, keeping the reported cached series monotonic.
    assert third["cached_tokens"] == 80.0
    assert third["per_model"]["a"]["cached"] == 80.0
    last = scraper._last_raw[("vllm", 6001)]
    assert "cached" not in last
    assert not any(key.startswith("cached:") for key in last)

    fourth = scraper._adjusted(
        "vllm",
        6001,
        _raw(120.0, 13.0, {"a": (120.0, 13.0, 0.0)}, present=no_cache_present),
    )
    assert fourth is not None
    assert fourth["prompt_tokens"] == 120.0
    assert fourth["cached_tokens"] == 80.0


async def test_permanent_cached_drop_resumes() -> None:
    scraper = MetricsScraper()
    models = {"a": (100.0, 10.0, 80.0), "b": (20.0, 2.0, 20.0)}
    first = scraper._adjusted("vllm", 6001, _raw(120.0, 12.0, models, cached=100.0))
    assert first is not None
    assert first["cached_tokens"] == 100.0

    # Cached for model a drops to 0 and stays there while core totals hold:
    # first scrape is anomalous, repeated scrape is accepted and the lost
    # cached lifetime is absorbed into the offsets so cached stays monotonic.
    dropped = {"a": (100.0, 10.0, 0.0), "b": (20.0, 2.0, 20.0)}
    second = scraper._adjusted("vllm", 6001, _raw(120.0, 12.0, dropped, cached=20.0))
    assert second is None
    assert scraper.outcome("vllm", 6001) == "anomaly"
    third = scraper._adjusted("vllm", 6001, _raw(121.0, 12.0, dropped, cached=20.0))
    assert third is not None
    assert third["cached_tokens"] == 100.0
    assert third["per_model"]["a"]["cached"] == 80.0
    assert third["per_model"]["b"]["cached"] == 20.0
    fourth = scraper._adjusted("vllm", 6001, _raw(122.0, 12.0, dropped, cached=20.0))
    assert fourth is not None
    assert fourth["prompt_tokens"] == 122.0
    assert fourth["cached_tokens"] == 100.0


async def test_engine_series_disappearance_is_anomaly_and_recovers() -> None:
    scraper = MetricsScraper()
    both_engines = (
        'vllm:prompt_tokens_total{engine="0",model_name="m"} 400\n'
        'vllm:prompt_tokens_total{engine="1",model_name="m"} 600\n'
        'vllm:generation_tokens_total{engine="0",model_name="m"} 40\n'
        'vllm:generation_tokens_total{engine="1",model_name="m"} 60\n'
        "vllm:prompt_tokens_by_source_total"
        '{engine="0",model_name="m",source="local_cache_hit"} 10\n'
        "vllm:prompt_tokens_by_source_total"
        '{engine="1",model_name="m",source="local_cache_hit"} 50\n'
    )
    first_counters = parse_vllm_counters(both_engines)
    assert first_counters is not None
    first = scraper._adjusted("vllm", 6001, first_counters)
    assert first is not None
    assert (first["prompt_tokens"], first["completion_tokens"], first["cached_tokens"]) == (
        1000.0,
        100.0,
        60.0,
    )

    engine_one_missing = (
        'vllm:prompt_tokens_total{engine="0",model_name="m"} 401\n'
        'vllm:generation_tokens_total{engine="0",model_name="m"} 41\n'
        "vllm:prompt_tokens_by_source_total"
        '{engine="0",model_name="m",source="local_cache_hit"} 11\n'
    )
    partial_counters = parse_vllm_counters(engine_one_missing)
    assert partial_counters is not None
    partial = scraper._adjusted("vllm", 6001, partial_counters)
    assert partial is None
    assert scraper.outcome("vllm", 6001) == "anomaly"

    both_engines_again = (
        'vllm:prompt_tokens_total{engine="0",model_name="m"} 402\n'
        'vllm:prompt_tokens_total{engine="1",model_name="m"} 602\n'
        'vllm:generation_tokens_total{engine="0",model_name="m"} 42\n'
        'vllm:generation_tokens_total{engine="1",model_name="m"} 62\n'
        "vllm:prompt_tokens_by_source_total"
        '{engine="0",model_name="m",source="local_cache_hit"} 12\n'
        "vllm:prompt_tokens_by_source_total"
        '{engine="1",model_name="m",source="local_cache_hit"} 52\n'
    )
    recovered_counters = parse_vllm_counters(both_engines_again)
    assert recovered_counters is not None
    recovered = scraper._adjusted("vllm", 6001, recovered_counters)
    assert recovered is not None
    assert (
        recovered["prompt_tokens"],
        recovered["completion_tokens"],
        recovered["cached_tokens"],
    ) == (
        1004.0,
        104.0,
        64.0,
    )


async def test_two_scrape_engine_outage_recovers_without_double_count() -> None:
    scraper = MetricsScraper()
    both = (
        'vllm:prompt_tokens_total{engine="0",model_name="m"} 400\n'
        'vllm:prompt_tokens_total{engine="1",model_name="m"} 600\n'
        'vllm:generation_tokens_total{engine="0",model_name="m"} 40\n'
        'vllm:generation_tokens_total{engine="1",model_name="m"} 60\n'
        "vllm:prompt_tokens_by_source_total"
        '{engine="0",model_name="m",source="local_cache_hit"} 10\n'
        "vllm:prompt_tokens_by_source_total"
        '{engine="1",model_name="m",source="local_cache_hit"} 50\n'
    )
    engine_one_missing_1 = (
        'vllm:prompt_tokens_total{engine="0",model_name="m"} 401\n'
        'vllm:generation_tokens_total{engine="0",model_name="m"} 41\n'
        "vllm:prompt_tokens_by_source_total"
        '{engine="0",model_name="m",source="local_cache_hit"} 11\n'
    )
    engine_one_missing_2 = (
        'vllm:prompt_tokens_total{engine="0",model_name="m"} 402\n'
        'vllm:generation_tokens_total{engine="0",model_name="m"} 42\n'
        "vllm:prompt_tokens_by_source_total"
        '{engine="0",model_name="m",source="local_cache_hit"} 12\n'
    )
    both_return = (
        'vllm:prompt_tokens_total{engine="0",model_name="m"} 403\n'
        'vllm:prompt_tokens_total{engine="1",model_name="m"} 603\n'
        'vllm:generation_tokens_total{engine="0",model_name="m"} 43\n'
        'vllm:generation_tokens_total{engine="1",model_name="m"} 63\n'
        "vllm:prompt_tokens_by_source_total"
        '{engine="0",model_name="m",source="local_cache_hit"} 13\n'
        "vllm:prompt_tokens_by_source_total"
        '{engine="1",model_name="m",source="local_cache_hit"} 53\n'
    )

    first = scraper._adjusted("vllm", 6001, parse_vllm_counters(both))
    assert first is not None
    assert (first["prompt_tokens"], first["completion_tokens"], first["cached_tokens"]) == (
        1000.0,
        100.0,
        60.0,
    )

    missing_1 = scraper._adjusted("vllm", 6001, parse_vllm_counters(engine_one_missing_1))
    assert missing_1 is None
    assert scraper.outcome("vllm", 6001) == "anomaly"
    assert (
        scraper._last_engines[("vllm", 6001)].keys()
        == parse_vllm_counters(both)["engine_series"].keys()
    )

    # Second missing scrape confirms the outage; engine 1's prior lifetime is
    # retired into offsets (never the whole previous aggregate).
    missing_2 = scraper._adjusted("vllm", 6001, parse_vllm_counters(engine_one_missing_2))
    assert missing_2 is not None
    assert (missing_2["prompt_tokens"], missing_2["completion_tokens"]) == (1002.0, 102.0)
    assert missing_2["cached_tokens"] == 62.0
    assert scraper._offsets[("vllm", 6001)]["prompt"] == 600.0
    assert scraper._offsets[("vllm", 6001)]["completion"] == 60.0

    # Engine 1 returns: its retired contribution is re-bound, so the raw
    # aggregate already contains it and is not counted twice.
    returned = scraper._adjusted("vllm", 6001, parse_vllm_counters(both_return))
    assert returned is not None
    assert (returned["prompt_tokens"], returned["completion_tokens"]) == (1006.0, 106.0)
    assert returned["cached_tokens"] == 66.0


async def test_permanent_engine_series_removal_resumes_without_double_count() -> None:
    scraper = MetricsScraper()
    both = (
        'vllm:prompt_tokens_total{engine="0",model_name="m"} 400\n'
        'vllm:prompt_tokens_total{engine="1",model_name="m"} 600\n'
        'vllm:generation_tokens_total{engine="0",model_name="m"} 40\n'
        'vllm:generation_tokens_total{engine="1",model_name="m"} 60\n'
        "vllm:prompt_tokens_by_source_total"
        '{engine="0",model_name="m",source="local_cache_hit"} 10\n'
        "vllm:prompt_tokens_by_source_total"
        '{engine="1",model_name="m",source="local_cache_hit"} 50\n'
    )

    def engine_zero(prompt: float, completion: float, cached: float) -> dict[str, Any] | None:
        body = (
            f'vllm:prompt_tokens_total{{engine="0",model_name="m"}} {prompt}\n'
            f'vllm:generation_tokens_total{{engine="0",model_name="m"}} {completion}\n'
            "vllm:prompt_tokens_by_source_total"
            f'{{engine="0",model_name="m",source="local_cache_hit"}} {cached}\n'
        )
        return parse_vllm_counters(body)

    first = scraper._adjusted("vllm", 6001, parse_vllm_counters(both))
    assert first is not None
    second = scraper._adjusted("vllm", 6001, engine_zero(401, 41, 11))
    assert second is None
    third = scraper._adjusted("vllm", 6001, engine_zero(402, 42, 12))
    assert third is not None
    assert (third["prompt_tokens"], third["completion_tokens"]) == (1002.0, 102.0)

    # Engine 1 stays gone permanently: the remaining engine resumes without
    # re-offsetting the full previous aggregate or double counting.
    fourth = scraper._adjusted("vllm", 6001, engine_zero(403, 43, 13))
    assert fourth is not None
    assert (fourth["prompt_tokens"], fourth["completion_tokens"]) == (1003.0, 103.0)
    assert fourth["cached_tokens"] == 63.0
    assert scraper._offsets[("vllm", 6001)]["prompt"] == 600.0

    fifth = scraper._adjusted("vllm", 6001, engine_zero(404, 44, 14))
    assert fifth is not None
    assert (fifth["prompt_tokens"], fifth["completion_tokens"]) == (1004.0, 104.0)


async def test_two_scrape_model_outage_return_continues_without_double_count() -> None:
    scraper = MetricsScraper()

    def models_body(a_prompt: float, a_completion: float, b: tuple[float, float] | None) -> str:
        lines = [
            f'vllm:prompt_tokens_total{{model_name="a"}} {a_prompt}',
            f'vllm:generation_tokens_total{{model_name="a"}} {a_completion}',
        ]
        if b is not None:
            lines.extend(
                [
                    f'vllm:prompt_tokens_total{{model_name="b"}} {b[0]}',
                    f'vllm:generation_tokens_total{{model_name="b"}} {b[1]}',
                ]
            )
        return "\n".join(lines) + "\n"

    first = scraper._adjusted("vllm", 6001, parse_vllm_counters(models_body(60, 10, (40, 10))))
    assert first is not None
    assert (first["prompt_tokens"], first["completion_tokens"]) == (100.0, 20.0)

    # Model b disappears for two scrapes: first is an anomaly, second retires
    # b's prior lifetime into the offsets and resumes.
    missing_1 = scraper._adjusted("vllm", 6001, parse_vllm_counters(models_body(60, 10, None)))
    assert missing_1 is None
    missing_2 = scraper._adjusted("vllm", 6001, parse_vllm_counters(models_body(70, 12, None)))
    assert missing_2 is not None
    assert (missing_2["prompt_tokens"], missing_2["completion_tokens"]) == (110.0, 22.0)
    assert scraper._offsets[("vllm", 6001)]["prompt"] == 40.0
    assert scraper._offsets[("vllm", 6001)]["completion"] == 10.0

    # Model b returns with a continued raw counter (already includes its old
    # lifetime): the retired share is re-bound, so nothing is double counted.
    returned = scraper._adjusted("vllm", 6001, parse_vllm_counters(models_body(80, 14, (50, 10))))
    assert returned is not None
    assert (returned["prompt_tokens"], returned["completion_tokens"]) == (130.0, 24.0)
    assert returned["per_model"]["b"]["prompt"] == 50.0
    assert returned["per_model"]["b"]["completion"] == 10.0
    assert scraper._offsets[("vllm", 6001)].get("prompt", 0.0) == 0.0
    assert scraper._offsets[("vllm", 6001)].get("completion", 0.0) == 0.0


async def test_two_scrape_model_outage_return_restarted_keeps_lifetime() -> None:
    scraper = MetricsScraper()

    def models_body(a_prompt: float, a_completion: float, b: tuple[float, float] | None) -> str:
        lines = [
            f'vllm:prompt_tokens_total{{model_name="a"}} {a_prompt}',
            f'vllm:generation_tokens_total{{model_name="a"}} {a_completion}',
        ]
        if b is not None:
            lines.extend(
                [
                    f'vllm:prompt_tokens_total{{model_name="b"}} {b[0]}',
                    f'vllm:generation_tokens_total{{model_name="b"}} {b[1]}',
                ]
            )
        return "\n".join(lines) + "\n"

    first = scraper._adjusted("vllm", 6001, parse_vllm_counters(models_body(60, 10, (40, 10))))
    assert first is not None
    assert scraper._adjusted("vllm", 6001, parse_vllm_counters(models_body(60, 10, None))) is None
    accepted = scraper._adjusted("vllm", 6001, parse_vllm_counters(models_body(70, 12, None)))
    assert accepted is not None
    assert (accepted["prompt_tokens"], accepted["completion_tokens"]) == (110.0, 22.0)

    # Model b returns restarted from zero (raw lower than its retired share):
    # the retired lifetime stays in the offsets and the reported value is
    # monotonic.
    restarted = scraper._adjusted("vllm", 6001, parse_vllm_counters(models_body(80, 14, (5, 2))))
    assert restarted is not None
    assert restarted["prompt_tokens"] == 80.0 + 5.0 + 40.0
    assert restarted["completion_tokens"] == 14.0 + 2.0 + 10.0
    assert restarted["per_model"]["b"]["prompt"] == 5.0 + 40.0
    assert restarted["per_model"]["b"]["completion"] == 2.0 + 10.0


async def test_cached_family_return_continues_and_restarts_without_double_count() -> None:
    no_cache = frozenset({"prompt", "completion"})

    # Continued return: raw cached includes the pre-absence lifetime.
    continued = MetricsScraper()
    models = {"a": (100.0, 10.0, 80.0)}
    assert continued._adjusted("vllm", 6001, _raw(100.0, 10.0, models, cached=80.0)) is not None
    assert continued._adjusted("vllm", 6001, _raw(100.0, 10.0, models, present=no_cache)) is None
    accepted = continued._adjusted(
        "vllm", 6001, _raw(110.0, 12.0, {"a": (110.0, 12.0, 0.0)}, present=no_cache)
    )
    assert accepted is not None
    assert accepted["cached_tokens"] == 80.0
    returned = continued._adjusted(
        "vllm", 6001, _raw(120.0, 13.0, {"a": (120.0, 13.0, 90.0)}, cached=90.0)
    )
    assert returned is not None
    assert returned["cached_tokens"] == 90.0
    assert returned["per_model"]["a"]["cached"] == 90.0

    # Restarted return: raw cached is below the retired share, so the
    # absorbed offset stays and the reported series remains monotonic.
    restarted = MetricsScraper()
    assert restarted._adjusted("vllm", 6001, _raw(100.0, 10.0, models, cached=80.0)) is not None
    assert restarted._adjusted("vllm", 6001, _raw(100.0, 10.0, models, present=no_cache)) is None
    accepted = restarted._adjusted(
        "vllm", 6001, _raw(110.0, 12.0, {"a": (110.0, 12.0, 0.0)}, present=no_cache)
    )
    assert accepted is not None and accepted["cached_tokens"] == 80.0
    returned = restarted._adjusted(
        "vllm", 6001, _raw(120.0, 13.0, {"a": (120.0, 13.0, 20.0)}, cached=20.0)
    )
    assert returned is not None
    assert returned["cached_tokens"] == 20.0 + 80.0
    assert returned["per_model"]["a"]["cached"] == 20.0 + 80.0


async def test_cached_drop_return_continues_and_restarts_without_double_count() -> None:
    single_model = {"m": (120.0, 12.0, 100.0)}

    continued = MetricsScraper()
    assert (
        continued._adjusted("vllm", 6001, _raw(120.0, 12.0, single_model, cached=100.0)) is not None
    )
    dropped = {"m": (120.0, 12.0, 0.0)}
    assert continued._adjusted("vllm", 6001, _raw(120.0, 12.0, dropped, cached=0.0)) is None
    accepted = continued._adjusted("vllm", 6001, _raw(121.0, 12.0, dropped, cached=0.0))
    assert accepted is not None and accepted["cached_tokens"] == 100.0
    returned = continued._adjusted(
        "vllm",
        6001,
        _raw(130.0, 13.0, {"m": (130.0, 13.0, 110.0)}, cached=110.0),
    )
    assert returned is not None
    assert returned["cached_tokens"] == 110.0
    assert returned["per_model"]["m"]["cached"] == 110.0

    restarted = MetricsScraper()
    assert (
        restarted._adjusted("vllm", 6001, _raw(120.0, 12.0, single_model, cached=100.0)) is not None
    )
    assert restarted._adjusted("vllm", 6001, _raw(120.0, 12.0, dropped, cached=0.0)) is None
    accepted = restarted._adjusted("vllm", 6001, _raw(121.0, 12.0, dropped, cached=0.0))
    assert accepted is not None and accepted["cached_tokens"] == 100.0
    returned = restarted._adjusted(
        "vllm",
        6001,
        _raw(130.0, 13.0, {"m": (130.0, 13.0, 30.0)}, cached=30.0),
    )
    assert returned is not None
    assert returned["cached_tokens"] == 30.0 + 100.0
    assert returned["per_model"]["m"]["cached"] == 30.0 + 100.0


async def test_cached_drop_return_nonzero_baseline_compares_pre_drop_total() -> None:
    # Drop baseline is 80 (not zero): the absorbed diff is 20 but the pre-drop
    # raw total is 100, so a return at 85 must be treated as restarted/baseline
    # growth (offset kept), never as a continued counter (reported < previous).
    def run(returned_cached: float) -> dict[str, Any]:
        scraper = MetricsScraper()
        first = scraper._adjusted(
            "vllm", 6001, _raw(300.0, 20.0, {"m": (300.0, 20.0, 100.0)}, cached=100.0)
        )
        assert first is not None and first["cached_tokens"] == 100.0
        dropped = _raw(300.0, 20.0, {"m": (300.0, 20.0, 80.0)}, cached=80.0)
        assert scraper._adjusted("vllm", 6001, dropped) is None
        accepted = scraper._adjusted("vllm", 6001, dropped)
        assert accepted is not None and accepted["cached_tokens"] == 100.0
        returned = scraper._adjusted(
            "vllm",
            6001,
            _raw(300.0, 20.0, {"m": (300.0, 20.0, returned_cached)}, cached=returned_cached),
        )
        assert returned is not None
        return returned

    # Continued: raw reached the pre-drop total -> offset subtracted, value equal.
    continued = run(105.0)
    assert continued["cached_tokens"] == 105.0
    assert continued["per_model"]["m"]["cached"] == 105.0

    # Baseline growth: raw 85 >= baseline 80 but < pre-drop 100 -> offset kept,
    # reported value stays monotonic and aggregate matches the per-model value.
    restarted = run(85.0)
    assert restarted["cached_tokens"] == 85.0 + 20.0
    assert restarted["per_model"]["m"]["cached"] == 85.0 + 20.0
    assert restarted["cached_tokens"] >= 100.0


async def test_cached_drop_return_multi_model_reconciles_aggregate_per_model() -> None:
    models = {"a": (200.0, 20.0, 80.0), "b": (200.0, 20.0, 20.0)}

    def dropped() -> dict[str, Any]:
        return _raw(
            400.0,
            20.0,
            {"a": (200.0, 20.0, 0.0), "b": (200.0, 20.0, 20.0)},
            cached=20.0,
        )

    def run(returned_a: float) -> dict[str, Any]:
        scraper = MetricsScraper()
        first = scraper._adjusted("vllm", 6001, _raw(400.0, 20.0, models, cached=100.0))
        assert first is not None and first["cached_tokens"] == 100.0
        assert scraper._adjusted("vllm", 6001, dropped()) is None
        accepted = scraper._adjusted("vllm", 6001, dropped())
        assert accepted is not None and accepted["cached_tokens"] == 100.0
        returned = scraper._adjusted(
            "vllm",
            6001,
            _raw(
                400.0,
                20.0,
                {"a": (200.0, 20.0, returned_a), "b": (200.0, 20.0, 20.0)},
                cached=returned_a + 20.0,
            ),
        )
        assert returned is not None
        return returned

    # Model a continues at/above its pre-drop raw (80): its offset is
    # subtracted and the aggregate offset is reconciled with it.
    continued = run(90.0)
    assert continued["cached_tokens"] == 110.0
    assert continued["per_model"]["a"]["cached"] == 90.0
    assert continued["per_model"]["b"]["cached"] == 20.0
    assert continued["cached_tokens"] == (
        continued["per_model"]["a"]["cached"] + continued["per_model"]["b"]["cached"]
    )
    assert continued["cached_tokens"] >= 100.0

    # Model a returns between baseline and pre-drop total (70 < 80): the
    # absorbed offset stays, so the reported aggregate and per-model sum agree
    # and never fall below the previously reported 100.
    restarted = run(70.0)
    assert restarted["cached_tokens"] == 90.0 + 80.0
    assert restarted["per_model"]["a"]["cached"] == 70.0 + 80.0
    assert restarted["per_model"]["b"]["cached"] == 20.0
    assert restarted["cached_tokens"] == (
        restarted["per_model"]["a"]["cached"] + restarted["per_model"]["b"]["cached"]
    )
    assert restarted["cached_tokens"] >= 100.0


async def test_unattributed_cached_baseline_survives_model_drop_return() -> None:
    def body(a_cached: float, b_cached: float, unattributed: float | None) -> str:
        lines = [
            'vllm:prompt_tokens_total{model_name="a"} 200',
            'vllm:prompt_tokens_total{model_name="b"} 100',
            'vllm:generation_tokens_total{model_name="a"} 20',
            'vllm:generation_tokens_total{model_name="b"} 10',
            "vllm:prompt_tokens_by_source_total"
            f'{{model_name="a",source="local_cache_hit"}} {a_cached}',
            "vllm:prompt_tokens_by_source_total"
            f'{{model_name="b",source="local_cache_hit"}} {b_cached}',
        ]
        if unattributed is not None:
            lines.append(
                f'vllm:prompt_tokens_by_source_total{{source="local_cache_hit"}} {unattributed}'
            )
        return "\n".join(lines) + "\n"

    scraper = MetricsScraper()
    first = scraper._adjusted("vllm", 6001, parse_vllm_counters(body(50.0, 30.0, 20.0)))
    assert first is not None and first["cached_tokens"] == 100.0

    # Confirmed model-a cached drop while the totals-only cached line holds.
    dropped = body(0.0, 30.0, 20.0)
    assert scraper._adjusted("vllm", 6001, parse_vllm_counters(dropped)) is None
    accepted = scraper._adjusted("vllm", 6001, parse_vllm_counters(dropped))
    assert accepted is not None and accepted["cached_tokens"] == 100.0

    # Model a continues at/above its pre-drop total and the unattributed line
    # disappears on a healthy scrape; reported cached must not fall below 100.
    returned = scraper._adjusted("vllm", 6001, parse_vllm_counters(body(55.0, 30.0, None)))
    assert returned is not None
    assert returned["cached_tokens"] == 105.0
    assert returned["per_model"]["a"]["cached"] == 55.0
    assert returned["per_model"]["b"]["cached"] == 30.0
    assert returned["cached_tokens"] >= accepted["cached_tokens"]

    # The unattributed counter returns continued: its retained baseline is
    # re-bound instead of double counted.
    reconciled = scraper._adjusted("vllm", 6001, parse_vllm_counters(body(60.0, 30.0, 20.0)))
    assert reconciled is not None
    assert reconciled["cached_tokens"] == 110.0
    assert reconciled["cached_tokens"] >= returned["cached_tokens"]


@pytest.mark.parametrize("unattributed_disappears_first", [False, True])
async def test_unattributed_cached_disappearance_across_model_drop_reconciles(
    unattributed_disappears_first: bool,
) -> None:
    def body(a_cached: float, b_cached: float, unattributed: float | None) -> str:
        lines = [
            'vllm:prompt_tokens_total{model_name="a"} 200',
            'vllm:prompt_tokens_total{model_name="b"} 100',
            'vllm:generation_tokens_total{model_name="a"} 20',
            'vllm:generation_tokens_total{model_name="b"} 10',
            "vllm:prompt_tokens_by_source_total"
            f'{{model_name="a",source="local_cache_hit"}} {a_cached}',
            "vllm:prompt_tokens_by_source_total"
            f'{{model_name="b",source="local_cache_hit"}} {b_cached}',
        ]
        if unattributed is not None:
            lines.append(
                f'vllm:prompt_tokens_by_source_total{{source="local_cache_hit"}} {unattributed}'
            )
        return "\n".join(lines) + "\n"

    scraper = MetricsScraper()
    first = scraper._adjusted("vllm", 6001, parse_vllm_counters(body(50.0, 30.0, 20.0)))
    assert first is not None and first["cached_tokens"] == 100.0

    if unattributed_disappears_first:
        # The totals-only cached line disappears alone and is accepted as a
        # permanent baseline loss before the model cached drop.
        no_unattributed = body(50.0, 30.0, None)
        assert scraper._adjusted("vllm", 6001, parse_vllm_counters(no_unattributed)) is None
        alone = scraper._adjusted("vllm", 6001, parse_vllm_counters(no_unattributed))
        assert alone is not None and alone["cached_tokens"] == 100.0

    # Confirmed model-a cached drop with the unattributed line absent.
    dropped = body(0.0, 30.0, None)
    assert scraper._adjusted("vllm", 6001, parse_vllm_counters(dropped)) is None
    accepted = scraper._adjusted("vllm", 6001, parse_vllm_counters(dropped))
    assert accepted is not None and accepted["cached_tokens"] == 100.0

    # The unattributed line returns while model a's cached share is still
    # pending: reconcile it against its own baseline/pre share so it is not
    # double-counted on top of the aggregate offset.
    returned = scraper._adjusted("vllm", 6001, parse_vllm_counters(body(0.0, 30.0, 20.0)))
    assert returned is not None
    assert returned["cached_tokens"] == 100.0
    assert returned["per_model"]["a"]["cached"] == 50.0
    assert returned["per_model"]["b"]["cached"] == 30.0
    assert returned["cached_tokens"] == (
        returned["per_model"]["a"]["cached"] + returned["per_model"]["b"]["cached"] + 20.0
    )
    assert returned["cached_tokens"] >= accepted["cached_tokens"]

    # Model a returns continued: reported cached stays monotonic (no drop from
    # the unattributed return's double-counted value) and aggregate matches
    # per-model plus the raw unattributed share.
    model_return = scraper._adjusted("vllm", 6001, parse_vllm_counters(body(55.0, 30.0, 20.0)))
    assert model_return is not None
    assert model_return["cached_tokens"] == 105.0
    assert model_return["per_model"]["a"]["cached"] == 55.0
    assert model_return["per_model"]["b"]["cached"] == 30.0
    assert model_return["cached_tokens"] == (
        model_return["per_model"]["a"]["cached"] + model_return["per_model"]["b"]["cached"] + 20.0
    )
    assert model_return["cached_tokens"] >= returned["cached_tokens"]


async def test_cached_family_partial_return_reconciles_without_double_count() -> None:
    no_cache = frozenset({"prompt", "completion"})
    models = {"a": (200.0, 20.0, 50.0), "b": (200.0, 20.0, 50.0)}

    def partial_family(scraper: MetricsScraper) -> dict[str, Any]:
        first = scraper._adjusted("vllm", 6001, _raw(400.0, 20.0, models, cached=100.0))
        assert first is not None and first["cached_tokens"] == 100.0
        absent = _raw(
            400.0,
            20.0,
            {"a": (200.0, 20.0, 0.0), "b": (200.0, 20.0, 0.0)},
            present=no_cache,
        )
        assert scraper._adjusted("vllm", 6001, absent) is None
        accepted = scraper._adjusted("vllm", 6001, absent)
        assert accepted is not None and accepted["cached_tokens"] == 100.0
        # Cached family returns for a only; b's bucket is a parser-filled 0.
        partial = scraper._adjusted(
            "vllm",
            6001,
            _raw(
                400.0,
                20.0,
                {"a": (200.0, 20.0, 55.0), "b": (200.0, 20.0, 0.0)},
                cached=55.0,
            ),
        )
        assert partial is not None
        return partial

    # Continued full return: b's pending share is resolved on its real return,
    # leaving no persistent aggregate double count.
    continued = MetricsScraper()
    partial = partial_family(continued)
    assert partial["cached_tokens"] == 55.0 + 50.0
    assert partial["per_model"]["a"]["cached"] == 55.0
    assert partial["per_model"]["b"]["cached"] == 50.0
    assert partial["cached_tokens"] == (
        partial["per_model"]["a"]["cached"] + partial["per_model"]["b"]["cached"]
    )
    assert partial["cached_tokens"] >= 100.0
    full = continued._adjusted(
        "vllm",
        6001,
        _raw(
            400.0,
            20.0,
            {"a": (200.0, 20.0, 60.0), "b": (200.0, 20.0, 60.0)},
            cached=120.0,
        ),
    )
    assert full is not None
    assert full["cached_tokens"] == 120.0
    assert full["per_model"]["a"]["cached"] == 60.0
    assert full["per_model"]["b"]["cached"] == 60.0
    assert full["cached_tokens"] == (
        full["per_model"]["a"]["cached"] + full["per_model"]["b"]["cached"]
    )
    assert full["cached_tokens"] >= partial["cached_tokens"]
    assert continued._offsets[("vllm", 6001)].get("cached", 0.0) == 0.0

    # Restarted lower return for b: its retained share settles permanently,
    # aggregate and per-model stay consistent and monotonic.
    restarted = MetricsScraper()
    partial_restarted = partial_family(restarted)
    lower = restarted._adjusted(
        "vllm",
        6001,
        _raw(
            400.0,
            20.0,
            {"a": (200.0, 20.0, 60.0), "b": (200.0, 20.0, 20.0)},
            cached=80.0,
        ),
    )
    assert lower is not None
    assert lower["cached_tokens"] == 80.0 + 50.0
    assert lower["per_model"]["a"]["cached"] == 60.0
    assert lower["per_model"]["b"]["cached"] == 20.0 + 50.0
    assert lower["cached_tokens"] == (
        lower["per_model"]["a"]["cached"] + lower["per_model"]["b"]["cached"]
    )
    assert lower["cached_tokens"] >= partial_restarted["cached_tokens"]


async def test_engine_return_restarted_lower_keeps_retired_lifetime() -> None:
    scraper = MetricsScraper()
    both = (
        'vllm:prompt_tokens_total{engine="0",model_name="m"} 400\n'
        'vllm:prompt_tokens_total{engine="1",model_name="m"} 600\n'
        'vllm:generation_tokens_total{engine="0",model_name="m"} 40\n'
        'vllm:generation_tokens_total{engine="1",model_name="m"} 60\n'
        "vllm:prompt_tokens_by_source_total"
        '{engine="0",model_name="m",source="local_cache_hit"} 10\n'
        "vllm:prompt_tokens_by_source_total"
        '{engine="1",model_name="m",source="local_cache_hit"} 50\n'
    )
    engine_one_missing_1 = (
        'vllm:prompt_tokens_total{engine="0",model_name="m"} 401\n'
        'vllm:generation_tokens_total{engine="0",model_name="m"} 41\n'
        "vllm:prompt_tokens_by_source_total"
        '{engine="0",model_name="m",source="local_cache_hit"} 11\n'
    )
    engine_one_missing_2 = (
        'vllm:prompt_tokens_total{engine="0",model_name="m"} 402\n'
        'vllm:generation_tokens_total{engine="0",model_name="m"} 42\n'
        "vllm:prompt_tokens_by_source_total"
        '{engine="0",model_name="m",source="local_cache_hit"} 12\n'
    )
    restarted_return = (
        'vllm:prompt_tokens_total{engine="0",model_name="m"} 403\n'
        'vllm:prompt_tokens_total{engine="1",model_name="m"} 5\n'
        'vllm:generation_tokens_total{engine="0",model_name="m"} 43\n'
        'vllm:generation_tokens_total{engine="1",model_name="m"} 1\n'
        "vllm:prompt_tokens_by_source_total"
        '{engine="0",model_name="m",source="local_cache_hit"} 13\n'
        "vllm:prompt_tokens_by_source_total"
        '{engine="1",model_name="m",source="local_cache_hit"} 0\n'
    )

    first = scraper._adjusted("vllm", 6001, parse_vllm_counters(both))
    assert first is not None
    assert scraper._adjusted("vllm", 6001, parse_vllm_counters(engine_one_missing_1)) is None
    missing = scraper._adjusted("vllm", 6001, parse_vllm_counters(engine_one_missing_2))
    assert missing is not None
    assert (missing["prompt_tokens"], missing["completion_tokens"]) == (1002.0, 102.0)
    assert missing["cached_tokens"] == 62.0

    # Engine 1 returns restarted lower than its retired 600/60/50 share: the
    # retired lifetime is kept, so reported counters stay monotonic.
    returned = scraper._adjusted("vllm", 6001, parse_vllm_counters(restarted_return))
    assert returned is not None
    assert (returned["prompt_tokens"], returned["completion_tokens"]) == (1008.0, 104.0)
    assert returned["cached_tokens"] == 63.0
    assert returned["prompt_tokens"] >= missing["prompt_tokens"]
    assert returned["completion_tokens"] >= missing["completion_tokens"]
    assert returned["cached_tokens"] >= missing["cached_tokens"]


def test_retire_model_preserves_engine_owned_per_model_offset() -> None:
    from jolt_agent.services.metrics import _retire_model

    last = {
        "prompt": 410.0,
        "prompt:m": 402.0,
        "completion": 45.0,
        "completion:m": 42.0,
    }
    offsets = {
        "prompt": 600.0,
        "prompt:m": 600.0,
        "completion": 60.0,
        "completion:m": 60.0,
    }
    shares = _retire_model("m", last, offsets)
    assert shares == {"prompt": 402.0, "completion": 42.0}
    assert offsets["prompt"] == 1002.0
    assert offsets["prompt:m"] == 1002.0
    assert offsets["completion"] == 102.0
    assert offsets["completion:m"] == 102.0


async def test_collect_returns_none_for_kinds_without_recognised_counters() -> None:
    # litellm is metadata-only (never scraped); custom/unknown kinds are
    # classified by their /metrics prefix, and a body without a recognised
    # counter family degrades to None (never zeros).
    async def no_counters(_: web.Request) -> web.Response:
        return web.Response(text="some_other_metric_total 3\n")

    app = web.Application()
    app.router.add_get("/metrics", no_counters)
    runner, port = await _serve(app)
    scraper = MetricsScraper()
    session = aiohttp.ClientSession()
    try:
        ctx = _ProbeContext(
            session=session, semaphore=asyncio.Semaphore(4), base=f"http://127.0.0.1:{port}"
        )
        assert await scraper.collect(ctx, "litellm", port) is None
        assert scraper.outcome("litellm", port) == "no_counters"
        for kind in ("ollama", "unknown"):
            assert await scraper.collect(ctx, kind, port) is None
            assert scraper.outcome(kind, port) == "no_counters"
    finally:
        await session.close()
        await runner.cleanup()


async def test_tensorfold_single_model_attribution_and_no_models() -> None:
    async def metrics(_: web.Request) -> web.Response:
        return web.Response(text=TENSORFOLD_METRICS)

    async def health(_: web.Request) -> web.Response:
        return web.json_response(
            {
                "model_ids": ["m"],
                "warming": False,
                "live": {
                    "decode_tokens_per_second": 12.0,
                    "prefill_tokens_per_second": 30.0,
                },
                "connections": 1,
                "waiting": 0,
            }
        )

    web_app = web.Application()
    web_app.router.add_get("/metrics", metrics)
    web_app.router.add_get("/health", health)
    runner, port = await _serve(web_app)
    try:
        scraper = MetricsScraper()
        session = aiohttp.ClientSession()
        try:
            ctx = _ProbeContext(
                session=session,
                semaphore=asyncio.Semaphore(4),
                base=f"http://127.0.0.1:{port}",
            )
            # One served model: the label-less counters attribute to it.
            single = await scraper.collect(ctx, "tensorfold", port, model_ids=[TENSORFOLD_MODEL])
            assert single is not None
            assert single["prompt_tokens"] == 6257869.0
            assert single["completion_tokens"] == 50042.0
            assert single["cached_tokens"] == 5693024.0
            assert single["per_model"][TENSORFOLD_MODEL]["total"] == 6307911.0
            # Live block rides alongside; counters stay authoritative.
            assert single["live"]["decode_tps"] == 12.0
            assert single["live"]["prefill_tps"] == 30.0
            assert single["live"]["requests_running"] == 1.0
            assert single["live"]["source"] == "health"
            assert "sampled_at" in single["live"]
            # No/multiple model ids: totals only, per_model stays empty.
            no_model = await scraper.collect(ctx, "tensorfold", port)
            assert no_model is not None
            assert no_model["per_model"] == {}
            multi = await scraper.collect(ctx, "tensorfold", port, model_ids=["a", "b"])
            assert multi is not None
            assert multi["per_model"] == {}
            # Aggregate live block still present for multi-model servers.
            assert multi["live"]["decode_tps"] == 12.0
        finally:
            await session.close()
    finally:
        await runner.cleanup()


TENSORFOLD_LIVE_METRICS = (
    TENSORFOLD_METRICS
    + "tensorfold:requests_running 1\n"
    + "tensorfold:requests_waiting 2\n"
    + "tensorfold:generation_tokens_running 55\n"
)


HealthHandler = Callable[[web.Request], Awaitable[web.Response]]


async def _collect_tensorfold_live(
    *, health_handler: HealthHandler | None, headers: dict[str, str] | None = None
) -> dict[str, Any] | None:
    async def metrics(_: web.Request) -> web.Response:
        return web.Response(text=TENSORFOLD_LIVE_METRICS)

    app = web.Application()
    app.router.add_get("/metrics", metrics)
    if health_handler is not None:
        app.router.add_get("/health", health_handler)
    runner, port = await _serve(app)
    try:
        scraper = MetricsScraper()
        session = aiohttp.ClientSession()
        try:
            ctx = _ProbeContext(
                session=session,
                semaphore=asyncio.Semaphore(4),
                base=f"http://127.0.0.1:{port}",
                headers=headers,
            )
            block = await scraper.collect(ctx, "tensorfold", port, model_ids=[TENSORFOLD_MODEL])
            assert scraper.outcome("tensorfold", port) == "ok"
            return block
        finally:
            await session.close()
    finally:
        await runner.cleanup()


async def test_tensorfold_live_block_combines_health_and_gauges() -> None:
    async def health(_: web.Request) -> web.Response:
        return web.json_response(
            {
                "live": {
                    "decode_tokens_per_second": 25.5,
                    "prefill_tokens_per_second": 80.0,
                },
                "connections": 9,
                "waiting": 4,
            }
        )

    block = await _collect_tensorfold_live(health_handler=health)
    assert block is not None
    assert block["live"]["decode_tps"] == 25.5
    assert block["live"]["prefill_tps"] == 80.0
    # Metrics gauges are authoritative when present; health fills gaps.
    assert block["live"]["requests_running"] == 1.0
    assert block["live"]["requests_waiting"] == 2.0
    assert block["live"]["generation_tokens_running"] == 55.0
    assert block["live"]["source"] == "health"
    # Cumulative counters untouched.
    assert block["prompt_tokens"] == 6257869.0
    assert block["completion_tokens"] == 50042.0


async def test_tensorfold_live_block_health_fallback_connections() -> None:
    async def health(_: web.Request) -> web.Response:
        return web.json_response(
            {
                "live": {
                    "decode_tokens_per_second": 25.5,
                    "prefill_tokens_per_second": 80.0,
                },
                "connections": 9,
                "waiting": 4,
            }
        )

    async def metrics(_: web.Request) -> web.Response:
        return web.Response(
            text="tensorfold:prompt_tokens_total 10\ntensorfold:generation_tokens_total 2\n"
        )

    app = web.Application()
    app.router.add_get("/metrics", metrics)
    app.router.add_get("/health", health)
    runner, port = await _serve(app)
    try:
        scraper = MetricsScraper()
        session = aiohttp.ClientSession()
        try:
            ctx = _ProbeContext(
                session=session,
                semaphore=asyncio.Semaphore(4),
                base=f"http://127.0.0.1:{port}",
            )
            block = await scraper.collect(ctx, "tensorfold", port)
            assert block is not None
            assert block["live"]["requests_running"] == 9.0
            assert block["live"]["requests_waiting"] == 4.0
            assert block["live"]["generation_tokens_running"] is None
        finally:
            await session.close()
    finally:
        await runner.cleanup()


async def _health_404(_: web.Request) -> web.Response:
    return web.json_response({"error": "nope"}, status=404)


async def _health_empty_live(_: web.Request) -> web.Response:
    return web.json_response({"live": {}})


async def _health_bad_json(_: web.Request) -> web.Response:
    return web.Response(text="not json")


async def _health_one_rate(_: web.Request) -> web.Response:
    return web.json_response({"live": {"decode_tokens_per_second": 1.0}})


@pytest.mark.parametrize(
    "health_handler",
    [
        None,
        _health_404,
        _health_empty_live,
        _health_bad_json,
        _health_one_rate,
    ],
    ids=["missing", "404", "empty-live", "bad-json", "one-rate"],
)
async def test_tensorfold_live_block_missing_or_malformed_health_degrades(
    health_handler: HealthHandler | None,
) -> None:
    block = await _collect_tensorfold_live(health_handler=health_handler)
    assert block is not None
    assert "live" not in block
    # Core counter scrape never fails because of the live read.
    assert block["prompt_tokens"] == 6257869.0
    assert block["completion_tokens"] == 50042.0


async def test_tensorfold_live_health_auth_and_timeout_degrade() -> None:
    async def health_auth(request: web.Request) -> web.Response:
        if request.headers.get("Authorization") != "Bearer key":
            return web.json_response({"error": "auth"}, status=401)
        return web.json_response(
            {
                "live": {
                    "decode_tokens_per_second": 5.0,
                    "prefill_tokens_per_second": 6.0,
                }
            }
        )

    # Without the bearer header the health read is 401 → no live block.
    assert "live" not in (await _collect_tensorfold_live(health_handler=health_auth) or {})
    # With the bearer header the live block parses.
    authed = await _collect_tensorfold_live(
        health_handler=health_auth, headers={"Authorization": "Bearer key"}
    )
    assert authed is not None
    assert authed["live"]["decode_tps"] == 5.0

    async def slow_health(_: web.Request) -> web.Response:
        await asyncio.sleep(0.5)
        return web.json_response(
            {
                "live": {
                    "decode_tokens_per_second": 1.0,
                    "prefill_tokens_per_second": 2.0,
                }
            }
        )

    original = metrics_module.LIVE_HEALTH_TIMEOUT
    metrics_module.LIVE_HEALTH_TIMEOUT = 0.05
    try:
        timed_out = await _collect_tensorfold_live(health_handler=slow_health)
    finally:
        metrics_module.LIVE_HEALTH_TIMEOUT = original
    assert timed_out is not None
    assert "live" not in timed_out
    assert timed_out["prompt_tokens"] == 6257869.0


async def test_vllm_running_gauges_form_live_block_without_changing_counters() -> None:
    body = (
        'vllm:prompt_tokens_total{model_name="m"} 100\n'
        'vllm:generation_tokens_total{model_name="m"} 10\n'
        'vllm:num_requests_running{model_name="m"} 2\n'
        'vllm:num_requests_waiting{model_name="m"} 1\n'
    )

    async def metrics(_: web.Request) -> web.Response:
        return web.Response(text=body)

    app = web.Application()
    app.router.add_get("/metrics", metrics)
    runner, port = await _serve(app)
    try:
        scraper = MetricsScraper()
        session = aiohttp.ClientSession()
        try:
            ctx = _ProbeContext(
                session=session,
                semaphore=asyncio.Semaphore(4),
                base=f"http://127.0.0.1:{port}",
            )
            block = await scraper.collect(ctx, "vllm", port)
            assert block is not None
            assert block["prompt_tokens"] == 100.0
            assert block["completion_tokens"] == 10.0
            assert block["live"] == {
                "decode_tps": None,
                "prefill_tps": None,
                "requests_running": 2.0,
                "requests_waiting": 1.0,
                "generation_tokens_running": None,
                "sampled_at": block["live"]["sampled_at"],
                "source": "metrics",
            }
        finally:
            await session.close()
    finally:
        await runner.cleanup()


LIVE_BLOCK_KEYS = {
    "decode_tps",
    "prefill_tps",
    "requests_running",
    "requests_waiting",
    "generation_tokens_running",
    "sampled_at",
    "source",
}


@pytest.mark.parametrize(
    (
        "kind",
        "body",
        "health_live",
        "model_ids",
        "expected_prompt",
        "expected_completion",
        "expect_live",
        "expect_models",
    ),
    [
        (
            "vllm",
            VLLM_METRICS
            + 'vllm:num_requests_running{model_name="Qwen4-35B"} 1\n'
            + 'vllm:num_requests_waiting{model_name="Qwen4-35B"} 0\n',
            None,
            [],
            8.42959747e8 + 1.0e7,
            6.136196e6 + 5.0,
            True,
            {QWEN, "other/model"},
        ),
        (
            "tensorfold",
            TENSORFOLD_LIVE_METRICS,
            {
                "live": {
                    "decode_tokens_per_second": 40.0,
                    "prefill_tokens_per_second": 10.0,
                }
            },
            [TENSORFOLD_MODEL],
            6257869.0,
            50042.0,
            True,
            {TENSORFOLD_MODEL},
        ),
        (
            "llamacpp",
            LLAMACPP_METRICS,
            None,
            ["m"],
            12500.0,
            3400.0,
            False,
            {"m"},
        ),
        (
            "jan",  # custom kind — classified by /metrics prefix
            VLLM_METRICS + 'vllm:num_requests_running{model_name="Qwen4-35B"} 2\n',
            None,
            [],
            8.42959747e8 + 1.0e7,
            6.136196e6 + 5.0,
            True,
            {QWEN, "other/model"},
        ),
    ],
    ids=["vllm", "tensorfold", "llamacpp", "custom-vllm"],
)
async def test_engine_parity_shared_live_and_counter_contract(
    kind: str,
    body: str,
    health_live: dict[str, Any] | None,
    model_ids: list[str],
    expected_prompt: float,
    expected_completion: float,
    expect_live: bool,
    expect_models: set[str],
) -> None:
    """All adapters: completed counters authoritative, optional normalized
    live block, live gauges never enter reset offsets."""

    async def metrics(_: web.Request) -> web.Response:
        return web.Response(text=body)

    app = web.Application()
    app.router.add_get("/metrics", metrics)
    if health_live is not None:

        async def health(_: web.Request) -> web.Response:
            return web.json_response(health_live)

        app.router.add_get("/health", health)
    runner, port = await _serve(app)
    try:
        scraper = MetricsScraper()
        session = aiohttp.ClientSession()
        try:
            ctx = _ProbeContext(
                session=session,
                semaphore=asyncio.Semaphore(4),
                base=f"http://127.0.0.1:{port}",
            )
            first = await scraper.collect(ctx, kind, port, model_ids=model_ids)
            assert first is not None
            assert first["prompt_tokens"] == expected_prompt
            assert first["completion_tokens"] == expected_completion
            assert set(first["per_model"]) == expect_models
            if expect_live:
                assert "live" in first
                assert set(first["live"]) == LIVE_BLOCK_KEYS
                assert first["live"]["source"] in ("health", "metrics")
                assert "sampled_at" in first["live"]
            else:
                assert "live" not in first
            # Same counters again: offsets stay untouched and no live gauge
            # ever becomes a counter key.
            second = await scraper.collect(ctx, kind, port, model_ids=model_ids)
            assert second is not None
            assert second["prompt_tokens"] == expected_prompt
            assert second["completion_tokens"] == expected_completion
            offsets = scraper._offsets.get((kind, port), {})
            assert not any(
                key.startswith(("requests_", "num_requests_", "generation_tokens_running"))
                for key in offsets
            )
        finally:
            await session.close()
    finally:
        await runner.cleanup()


async def test_vllm_without_gauges_has_no_live_block() -> None:
    runner, port = await _serve(_vllm_app(VLLM_METRICS))
    try:
        scraper = MetricsScraper()
        session = aiohttp.ClientSession()
        try:
            ctx = _ProbeContext(
                session=session,
                semaphore=asyncio.Semaphore(4),
                base=f"http://127.0.0.1:{port}",
            )
            block = await scraper.collect(ctx, "vllm", port)
            assert block is not None
            assert "live" not in block
        finally:
            await session.close()
    finally:
        await runner.cleanup()


# --------------------------------------------------------------------------
# Metrics-loop wiring (dedicated refresh, fake loopback engines)
# --------------------------------------------------------------------------


def _vllm_app(metrics_body: str, *, metrics_status: int = 200) -> web.Application:
    async def metrics(_: web.Request) -> web.Response:
        return web.Response(text=metrics_body, status=metrics_status)

    async def server_info(_: web.Request) -> web.Response:
        return web.json_response({"vllm_version": "0.6.4"})

    async def models(_: web.Request) -> web.Response:
        return web.json_response({"data": [{"id": "m"}]})

    app = web.Application()
    app.router.add_get("/server_info", server_info)
    app.router.add_get("/v1/models", models)
    app.router.add_get("/metrics", metrics)
    return app


def _litellm_app(*, admin_key: str | None = None) -> web.Application:
    """Stock litellm surface: auth-gated ``/metrics`` (the scrape
    never touches it — only the key-pushed ``/v1/models`` retry does) with
    the production 307 ``/metrics`` → ``/metrics/`` redirect."""

    def guard(request: web.Request) -> bool:
        if admin_key is None:
            return True
        return request.headers.get("Authorization") == f"Bearer {admin_key}"

    async def metrics(request: web.Request) -> web.Response:
        if not guard(request):
            return web.json_response({"error": "auth"}, status=401)
        if request.path == "/metrics":
            raise web.HTTPTemporaryRedirect("/metrics/")
        return web.Response(text='litellm_input_tokens_metric_total{model="m"} 5\n')

    async def liveliness(_: web.Request) -> web.Response:
        return web.Response(text='"I\'m alive!"')

    async def models(request: web.Request) -> web.Response:
        if not guard(request):
            return web.json_response({"error": "auth"}, status=401)
        return web.json_response({"data": [{"id": "gpt-4o"}, {"id": "claude-3-5-sonnet"}]})

    app = web.Application()
    app.router.add_get("/health/liveliness", liveliness)
    app.router.add_get("/v1/models", models)
    app.router.add_get("/metrics", metrics)
    app.router.add_get("/metrics/", metrics)
    return app


async def _serve(app: web.Application) -> tuple[web.AppRunner, int]:
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    return runner, int(runner.addresses[0][1])


async def _scan(prober: ServicesProber) -> dict[str, Any]:
    try:
        return await prober.scan_once()
    finally:
        await prober.stop()


async def test_refresh_metrics_merges_into_vllm_record() -> None:
    runner, port = await _serve(_vllm_app(VLLM_METRICS))
    try:
        prober = ServicesProber(
            targets=(ScanTarget(port=port, kinds=("vllm",)),),
            metrics=MetricsScraper(),
            metrics_interval=15.0,
        )
        try:
            payload = await prober.scan_once()
            # the scan itself no longer scrapes — decoupled.
            (record,) = payload["servers"]
            assert "metrics" not in record
            await prober.refresh_metrics()
            metrics = record["metrics"]
            assert metrics["prompt_tokens"] == 8.42959747e8 + 1.0e7
            assert metrics["completion_tokens"] == 6.136196e6 + 5.0
            # the cached counters ride alongside.
            assert metrics["cached_tokens"] == 8.38096384e8
            assert metrics["per_model"][QWEN]["cached"] == 8.38096384e8
            assert (
                metrics["tokens_total"] == metrics["prompt_tokens"] + metrics["completion_tokens"]
            )
            assert set(metrics["per_model"]) == {QWEN, "other/model"}
            assert "sampled_at" in metrics
            assert payload["meta"]["metrics_interval"] == 15.0
        finally:
            await prober.stop()
    finally:
        await runner.cleanup()


async def test_scan_without_scraper_keeps_payload_backward_compatible() -> None:
    runner, port = await _serve(_vllm_app(VLLM_METRICS))
    try:
        prober = ServicesProber(targets=(ScanTarget(port=port, kinds=("vllm",)),))
        payload = await _scan(prober)
        (record,) = payload["servers"]
        assert "metrics" not in record  # new key only when the scrape is wired
        assert payload["meta"]["metrics_interval"] == 2.0  # default cadence
    finally:
        await runner.cleanup()


async def test_metrics_endpoint_authed_or_broken_degrades_to_no_key() -> None:
    runner, port = await _serve(_vllm_app("nope", metrics_status=401))
    try:
        prober = ServicesProber(
            targets=(ScanTarget(port=port, kinds=("vllm",)),),
            metrics=MetricsScraper(),
        )
        try:
            await prober.scan_once()
            await prober.refresh_metrics()
            (record,) = prober.snapshot()["servers"]
            assert record["kind"] == "vllm"
            assert "metrics" not in record
        finally:
            await prober.stop()
    finally:
        await runner.cleanup()


async def test_refresh_metrics_keeps_previous_block_when_scrape_degrades() -> None:
    # Counters seen once, then the endpoint breaks (auth flipped on): the
    # record keeps its last good block — absence never erases history.
    state = {"metrics_status": 200}

    async def metrics(_: web.Request) -> web.Response:
        return web.Response(text=VLLM_METRICS, status=state["metrics_status"])

    async def server_info(_: web.Request) -> web.Response:
        return web.json_response({"vllm_version": "0.6.4"})

    async def models(_: web.Request) -> web.Response:
        return web.json_response({"data": [{"id": "m"}]})

    app = web.Application()
    app.router.add_get("/server_info", server_info)
    app.router.add_get("/v1/models", models)
    app.router.add_get("/metrics", metrics)
    runner, port = await _serve(app)
    try:
        prober = ServicesProber(
            targets=(ScanTarget(port=port, kinds=("vllm",)),), metrics=MetricsScraper()
        )
        try:
            await prober.scan_once()
            await prober.refresh_metrics()
            (record,) = prober.snapshot()["servers"]
            assert "metrics" in record
            # Break the endpoint, refresh again: the block must survive.
            state["metrics_status"] = 401
            await prober.refresh_metrics()
            assert "metrics" in record
        finally:
            await prober.stop()
    finally:
        await runner.cleanup()


async def test_litellm_key_push_revives_models_but_never_scrapes() -> None:
    # the pushed admin key still opens the auth-gated /v1/models
    # (inventory + reachability), but litellm LEFT the token accounting —
    # the metrics loop never touches its /metrics, even when it answers.
    runner, port = await _serve(_litellm_app(admin_key="master-key"))
    try:
        prober = ServicesProber(
            targets=(ScanTarget(port=port, kinds=("litellm",)),),
            metrics=MetricsScraper(),
        )
        try:
            payload = await prober.scan_once()
            (record,) = payload["servers"]
            assert record["kind"] == "litellm"
            assert record["auth_required"] is True  # anonymous: honest flag
            assert record["models"] == []

            prober.apply_options({"services": {"litellm_key": "master-key"}})
            payload = await prober.scan_once()
            (record,) = payload["servers"]
            assert record["auth_required"] is False
            assert [model["id"] for model in record["models"]] == [
                "gpt-4o",
                "claude-3-5-sonnet",
            ]

            await prober.refresh_metrics()
            assert "metrics" not in record  # pure metadata
        finally:
            await prober.stop()
    finally:
        await runner.cleanup()


async def test_litellm_wrong_key_stays_authed() -> None:
    runner, port = await _serve(_litellm_app(admin_key="master-key"))
    try:
        prober = ServicesProber(
            targets=(ScanTarget(port=port, kinds=("litellm",)),),
            metrics=MetricsScraper(),
        )
        try:
            prober.apply_options({"services": {"litellm_key": "wrong"}})
            await prober.scan_once()
            (record,) = prober.snapshot()["servers"]
            assert record["auth_required"] is True
            assert record["models"] == []
            assert "metrics" not in record
        finally:
            await prober.stop()
    finally:
        await runner.cleanup()


# --------------------------------------------------------------------------
# C7: metrics survive periodic scan payload rebuilds
# --------------------------------------------------------------------------


async def test_scan_refresh_scan_keeps_metrics_served() -> None:
    runner, port = await _serve(_vllm_app(VLLM_METRICS))
    try:
        prober = ServicesProber(
            targets=(ScanTarget(port=port, kinds=("vllm",)),),
            metrics=MetricsScraper(),
        )
        try:
            first = await prober.scan_once()
            await prober.refresh_metrics()
            (first_record,) = first["servers"]
            assert first_record["metrics"]["prompt_tokens"] == 8.42959747e8 + 1.0e7

            # A periodic rescan rebuilds the record dicts: the metrics block
            # must be carried forward (never dropped between metrics ticks).
            second = await prober.scan_once()
            (second_record,) = second["servers"]
            assert second_record["metrics"]["prompt_tokens"] == 8.42959747e8 + 1.0e7
            assert second_record["metrics"]["sampled_at"] == (first_record["metrics"]["sampled_at"])
        finally:
            await prober.stop()
    finally:
        await runner.cleanup()


# --------------------------------------------------------------------------
# C8/I: parser honesty — empty/missing/zero/series/restart
# --------------------------------------------------------------------------

_BASE_BODY = (
    'vllm:prompt_tokens_total{model_name="m"} 500000\n'
    'vllm:generation_tokens_total{model_name="m"} 100\n'
)
_NEXT_BODY = (
    'vllm:prompt_tokens_total{model_name="m"} 1000000\n'
    'vllm:generation_tokens_total{model_name="m"} 200\n'
)


def _dynamic_metrics_app(body_holder: dict[str, str]) -> web.Application:
    async def metrics(_: web.Request) -> web.Response:
        return web.Response(text=body_holder["body"])

    async def server_info(_: web.Request) -> web.Response:
        return web.json_response({"vllm_version": "0.6.4"})

    async def models(_: web.Request) -> web.Response:
        return web.json_response({"data": [{"id": "m"}]})

    app = web.Application()
    app.router.add_get("/server_info", server_info)
    app.router.add_get("/v1/models", models)
    app.router.add_get("/metrics", metrics)
    return app


async def _dynamic_prober(holder: dict[str, str]) -> tuple[web.AppRunner, int, ServicesProber]:
    runner, port = await _serve(_dynamic_metrics_app(holder))
    prober = ServicesProber(
        targets=(ScanTarget(port=port, kinds=("vllm",)),),
        metrics=MetricsScraper(),
    )
    await prober.scan_once()
    return runner, port, prober


async def test_empty_200_body_keeps_previous_block_and_offsets() -> None:
    holder = {"body": _BASE_BODY}
    runner, port, prober = await _dynamic_prober(holder)
    try:
        try:
            scraper = prober._metrics
            assert scraper is not None
            await prober.refresh_metrics()
            (record,) = prober.snapshot()["servers"]
            assert record["metrics"]["prompt_tokens"] == 500000.0

            # Transient empty 200 body: no counters, no reset, old block kept.
            holder["body"] = ""
            await prober.refresh_metrics()
            assert scraper.outcome("vllm", port) == "no_counters"
            assert record["metrics"]["prompt_tokens"] == 500000.0

            # Next real scrape: true lifetime, no inflated offset double-count.
            holder["body"] = _NEXT_BODY
            await prober.refresh_metrics()
            assert record["metrics"]["prompt_tokens"] == 1000000.0
            assert record["metrics"]["completion_tokens"] == 200.0
        finally:
            await prober.stop()
    finally:
        await runner.cleanup()


async def test_missing_counter_family_keeps_previous_block() -> None:
    holder = {"body": _BASE_BODY}
    runner, port, prober = await _dynamic_prober(holder)
    try:
        try:
            scraper = prober._metrics
            assert scraper is not None
            await prober.refresh_metrics()
            (record,) = prober.snapshot()["servers"]
            assert record["metrics"]["prompt_tokens"] == 500000.0

            # Only an unrelated family: no core counters -> no sample.
            holder["body"] = "vllm:request_success_total 42\n"
            await prober.refresh_metrics()
            assert scraper.outcome("vllm", port) == "no_counters"
            assert record["metrics"]["prompt_tokens"] == 500000.0

            # Prompt family present but completion absent (partial scrape).
            holder["body"] = 'vllm:prompt_tokens_total{model_name="m"} 900000\n'
            await prober.refresh_metrics()
            assert scraper.outcome("vllm", port) == "no_counters"
            assert record["metrics"]["prompt_tokens"] == 500000.0

            holder["body"] = _NEXT_BODY
            await prober.refresh_metrics()
            assert record["metrics"]["prompt_tokens"] == 1000000.0
        finally:
            await prober.stop()
    finally:
        await runner.cleanup()


async def test_genuine_zero_counters_are_served_not_omitted() -> None:
    holder = {
        "body": (
            'vllm:prompt_tokens_total{model_name="m"} 0\n'
            'vllm:generation_tokens_total{model_name="m"} 0\n'
        )
    }
    runner, port, prober = await _dynamic_prober(holder)
    try:
        try:
            scraper = prober._metrics
            assert scraper is not None
            await prober.refresh_metrics()
            (record,) = prober.snapshot()["servers"]
            assert scraper.outcome("vllm", port) == "ok"
            assert record["metrics"]["prompt_tokens"] == 0.0
            assert record["metrics"]["completion_tokens"] == 0.0
        finally:
            await prober.stop()
    finally:
        await runner.cleanup()


# --------------------------------------------------------------------------
# H6: llama.cpp metrics (when `--metrics` is enabled)
# --------------------------------------------------------------------------


async def test_llamacpp_metrics_scrape_and_single_model_attribution() -> None:
    async def props(_: web.Request) -> web.Response:
        return web.json_response(
            {"build_info": "b4567", "total_slots": 1}, headers={"Server": "llama.cpp"}
        )

    async def models(_: web.Request) -> web.Response:
        return web.json_response({"data": [{"id": "llama-2-7b.gguf"}]})

    async def metrics(_: web.Request) -> web.Response:
        return web.Response(text=LLAMACPP_METRICS)

    app = web.Application()
    app.router.add_get("/props", props)
    app.router.add_get("/v1/models", models)
    app.router.add_get("/metrics", metrics)
    runner, port = await _serve(app)
    try:
        scraper = MetricsScraper()
        prober = ServicesProber(
            targets=(ScanTarget(port=port, kinds=("llamacpp",)),),
            metrics=scraper,
        )
        try:
            await prober.scan_once()
            await prober.refresh_metrics()
            (record,) = prober.snapshot()["servers"]
            assert scraper.outcome("llamacpp", port) == "ok"
            assert record["metrics"]["prompt_tokens"] == 12500.0
            assert record["metrics"]["completion_tokens"] == 3400.0
            assert record["metrics"]["per_model"]["llama-2-7b.gguf"]["total"] == 15900.0
        finally:
            await prober.stop()
    finally:
        await runner.cleanup()


# --------------------------------------------------------------------------
# H19: metrics timeout / max-body bounds + timeout vs no-counters
# --------------------------------------------------------------------------


async def test_metrics_timeout_is_distinguished_from_no_counters(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def slow(_: web.Request) -> web.Response:
        await asyncio.sleep(0.5)
        return web.Response(text=_BASE_BODY)

    app = web.Application()
    app.router.add_get("/metrics", slow)
    runner, port = await _serve(app)
    monkeypatch.setattr(metrics_module, "METRICS_TIMEOUT", 0.1)
    monkeypatch.setattr(metrics_module, "METRICS_CONNECT_TIMEOUT", 0.1)
    scraper = MetricsScraper()
    session = aiohttp.ClientSession()
    try:
        ctx = _ProbeContext(
            session=session,
            semaphore=asyncio.Semaphore(1),
            base=f"http://127.0.0.1:{port}",
        )
        assert await scraper.collect(ctx, "vllm", port) is None
        assert scraper.outcome("vllm", port) == "timeout"
    finally:
        await session.close()
        await runner.cleanup()


async def test_metrics_max_body_bound_and_truncation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def huge(_: web.Request) -> web.Response:
        return web.Response(text=VLLM_METRICS)

    app = web.Application()
    app.router.add_get("/metrics", huge)
    runner, port = await _serve(app)
    monkeypatch.setattr(metrics_module, "MAX_METRICS_BODY_BYTES", 64)
    scraper = MetricsScraper()
    session = aiohttp.ClientSession()
    try:
        ctx = _ProbeContext(
            session=session,
            semaphore=asyncio.Semaphore(1),
            base=f"http://127.0.0.1:{port}",
        )
        response, reason = await ctx.get_metrics(
            "/metrics", timeout=2.0, connect_timeout=1.0, max_body_bytes=64
        )
        assert reason == "response"
        assert response is not None
        assert response.truncated is True
        assert len(response.body.encode("utf-8")) <= 64
        assert await scraper.collect(ctx, "vllm", port) is None
        assert scraper.outcome("vllm", port) == "too_large"
        # A no-counters record stays distinguishable from the oversized case.
        assert await scraper.collect(ctx, "litellm", port) is None
        assert scraper.outcome("litellm", port) == "no_counters"
    finally:
        await session.close()
        await runner.cleanup()


# --------------------------------------------------------------------------
# H32: custom probe records receive token accounting
# --------------------------------------------------------------------------


async def test_custom_probe_record_receives_token_accounting() -> None:
    async def models(_: web.Request) -> web.Response:
        return web.json_response({"data": [{"id": "m"}]})

    async def metrics(_: web.Request) -> web.Response:
        return web.Response(text=_BASE_BODY)

    app = web.Application()
    app.router.add_get("/v1/models", models)
    app.router.add_get("/metrics", metrics)
    runner, port = await _serve(app)
    try:
        scraper = MetricsScraper()
        prober = ServicesProber(
            targets=(),
            custom_probes=[CustomProbe("jan", port)],
            metrics=scraper,
        )
        try:
            await prober.scan_once()
            (record,) = prober.snapshot()["servers"]
            assert record["kind"] == "jan"
            await prober.refresh_metrics()
            assert scraper.outcome("jan", port) == "ok"
            assert record["metrics"]["prompt_tokens"] == 500000.0
            assert record["metrics"]["completion_tokens"] == 100.0
        finally:
            await prober.stop()
    finally:
        await runner.cleanup()


# --------------------------------------------------------------------------
# T34 malformed-scalar / keyed health-live retry hardening
# --------------------------------------------------------------------------


def test_parse_tensorfold_health_live_malformed_scalars_never_raise() -> None:
    huge = "9" * 401
    assert (
        parse_tensorfold_health_live(
            '{"live": {"decode_tokens_per_second": ' + huge + ', "prefill_tokens_per_second": 2.0}}'
        )
        is None
    )
    assert (
        parse_tensorfold_health_live(
            '{"live": {"decode_tokens_per_second": 1.0, '
            '"prefill_tokens_per_second": -' + huge + "}}"
        )
        is None
    )
    # Huge connections/waiting are ignored while the rates stay valid.
    parsed = parse_tensorfold_health_live(
        '{"live": {"decode_tokens_per_second": 1.0, '
        '"prefill_tokens_per_second": 2.0}, "connections": ' + huge + ', "waiting": true}'
    )
    assert parsed == {"decode_tps": 1.0, "prefill_tps": 2.0}
    for value in (
        "Infinity",
        "-Infinity",
        "NaN",
        "true",
        "[1]",
        '{"nested": 1}',
        '"1"',
        "null",
    ):
        body = (
            '{"live": {"decode_tokens_per_second": '
            + value
            + ', "prefill_tokens_per_second": 2.0}}'
        )
        assert parse_tensorfold_health_live(body) is None
        body = (
            '{"live": {"decode_tokens_per_second": 1.0, '
            '"prefill_tokens_per_second": ' + value + "}}"
        )
        assert parse_tensorfold_health_live(body) is None
    assert parse_tensorfold_health_live('{"live": []}') is None
    assert parse_tensorfold_health_live('{"live": "bad"}') is None
    assert parse_tensorfold_health_live('["live"]') is None
    assert parse_tensorfold_health_live('{"live": {"decode_tokens_per_second": 1}}') is None


async def test_tensorfold_health_huge_int_degrades_to_no_live_block() -> None:
    huge = "9" * 401

    async def health(_: web.Request) -> web.Response:
        return web.Response(
            text='{"live": {"decode_tokens_per_second": '
            + huge
            + ', "prefill_tokens_per_second": 2.0}}'
        )

    block = await _collect_tensorfold_live(health_handler=health)
    assert block is not None
    assert "live" not in block
    assert block["prompt_tokens"] == 6257869.0
    assert block["completion_tokens"] == 50042.0


async def test_live_health_401_retries_once_with_auth_headers() -> None:
    key = "sk-admin"
    seen_metrics: list[str | None] = []
    seen_health: list[str | None] = []

    async def metrics(request: web.Request) -> web.Response:
        seen_metrics.append(request.headers.get("Authorization"))
        return web.Response(text=TENSORFOLD_LIVE_METRICS)

    async def health(request: web.Request) -> web.Response:
        seen_health.append(request.headers.get("Authorization"))
        if request.headers.get("Authorization") != f"Bearer {key}":
            return web.json_response({"error": "auth"}, status=401)
        return web.json_response(
            {
                "live": {
                    "decode_tokens_per_second": 12.0,
                    "prefill_tokens_per_second": 3.0,
                }
            }
        )

    app = web.Application()
    app.router.add_get("/metrics", metrics)
    app.router.add_get("/health", health)
    runner, port = await _serve(app)
    try:
        scraper = MetricsScraper()
        session = aiohttp.ClientSession()
        try:
            ctx = _ProbeContext(
                session=session,
                semaphore=asyncio.Semaphore(4),
                base=f"http://127.0.0.1:{port}",
            )
            block = await scraper.collect(
                ctx,
                "tensorfold",
                port,
                model_ids=[TENSORFOLD_MODEL],
                auth_headers={"Authorization": f"Bearer {key}"},
            )
            assert block is not None
            assert block["live"]["decode_tps"] == 12.0
            assert block["live"]["prefill_tps"] == 3.0
            assert block["prompt_tokens"] == 6257869.0
            # Open /metrics stayed anonymous; /health challenged then retried.
            assert seen_metrics and all(auth is None for auth in seen_metrics)
            assert seen_health[:2] == [None, f"Bearer {key}"]

            # Wrong key: challenge + retry still degrade to no live block.
            seen_health.clear()
            blocked = await scraper.collect(
                ctx,
                "tensorfold",
                port,
                model_ids=[TENSORFOLD_MODEL],
                auth_headers={"Authorization": "Bearer wrong"},
            )
            assert blocked is not None
            assert "live" not in blocked
            assert blocked["prompt_tokens"] == 6257869.0
            assert seen_health[:2] == [None, "Bearer wrong"]
        finally:
            await session.close()
    finally:
        await runner.cleanup()
