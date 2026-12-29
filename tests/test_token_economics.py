"""Token-economics engine tests: the pure state behind the
device-scope sensors.

Coverage map:

- two-sample rate + reset guard (``test_rates_*``),
- sampled_at windows + identical-sample skip (``test_sampled_at_*``),
- energy integration + restore (``test_energy_*``),
- blend weighting by the ACTUAL prompt/completion ratio
  (``test_cloud_blend_*``),
- local attribution host-match (``test_host_match_*``),
- keyless degradation (``test_keyless_*``),
- cost-tracking toggle + spend attribution gating
  (``test_spend_*``, ``test_cost_tracking_*``),
- the litellm ``/v1/model/info`` parser (``test_parse_model_info_*``),
- the extra-ports parser (``test_parse_extra_ports``),
- display-currency math + FX conversion
  (``test_display_currency_*``, ``test_fx_*``),
- engines-only rollup — litellm never becomes rates
  (``test_round12_*``),
- cache-aware pricing — new/cached split at cache-creation/cache-read
  rates with input-price fallbacks, old payloads backward compatible
  (``test_cache_*``,
  ``test_cached_absent_*``, ``test_cached_reset_guard_*``),
- per-model lifetime savings accrual
  (``test_per_model_savings_*``).
- the WINDOWED local marginal — accumulator pairing of the
  spend delta against the token delta of the same span (idle ⇒ honest
  unknown, conservation of the pairing sum, the parity denominator over
  all token classes, the decode-only lens, the restore baseline, and the
  timescale-mixing regression replay) — ``test_r24_*`` and the reworked money
  sequences (``test_local_price_math``, ``test_savings_*``,
  ``test_round16_*``): every expected value is hand-computed from the
  tick sequence in comments.

Every number here is derived from runtime data — no model name, port or
price is a fixture the engine could have hardcoded.
"""

from __future__ import annotations

import math
from datetime import datetime, timezone
from typing import Any

import aiohttp
import pytest

from custom_components.jolt.const import JOULES_PER_KWH
from custom_components.jolt.economics import (
    ServerKey,
    ServerTotals,
    TokenEconomics,
    extract_device_ip,
    extract_power_total,
)
from custom_components.jolt.litellm import (
    DeploymentPrice,
    normalize_model_id,
    parse_model_info,
    strip_display_suffixes,
)
from custom_components.jolt.services_coordinator import parse_extra_ports

DEVICE_IP = "192.168.77.10"
MODEL = "test/model"


# ---------------------------------------------------------------- helpers --


def metrics(
    prompt: float,
    completion: float,
    models: dict[str, tuple[float, float] | tuple[float, float, float]] | None = None,
    *,
    sampled_at: str | None = None,
    live: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """One metrics block. Per-model tuples are (prompt, completion) or the
    (prompt, completion, cached) — ``cached`` absent mirrors an
    older agent payload (backward-compatibility shape)."""
    per_model = {
        name: {
            "prompt": t[0],
            "completion": t[1],
            "total": t[0] + t[1],
            **({"cached": t[2]} if len(t) > 2 else {}),
        }
        for name, t in (models or {}).items()
    }
    block: dict[str, Any] = {
        "prompt_tokens": prompt,
        "completion_tokens": completion,
        "tokens_total": prompt + completion,
        "per_model": per_model,
    }
    if sampled_at is not None:
        block["sampled_at"] = sampled_at
    if live is not None:
        block["live"] = live
    return block


def tick(
    economics: TokenEconomics,
    now: float,
    *,
    prompt: float | None = None,
    completion: float | None = None,
    models: dict[str, tuple[float, float] | tuple[float, float, float]] | None = None,
    port: int = 6001,
    kind: str = "vllm",
    sampled_at: str | None = None,
    live: dict[str, Any] | None = None,
) -> None:
    """One services note for a single server.

    Without ``sampled_at`` the metrics block carries no stamp and the
    engine falls back to the arrival time (``now``); with the stamps
    present, the rate window comes from the stamps.
    """
    key: ServerKey = (kind, port)
    payload = (
        None
        if prompt is None
        else metrics(
            prompt,
            completion or 0.0,
            models,
            sampled_at=sampled_at,
            live=live,
        )
    )
    economics.note_services([(key, payload)], now)


def stamp(seconds: float) -> str:
    """An ISO8601 UTC stamp ``seconds`` after the epoch (test windows)."""
    return datetime.fromtimestamp(seconds, tz=timezone.utc).isoformat()


def priced(
    economics: TokenEconomics, *, price_per_kwh: float = 3.6, device_ip: str = DEVICE_IP
) -> None:
    """Bind the panel price row + the device IP, and pin a 100 W reading."""
    economics.configure(
        price_per_kwh=price_per_kwh,
        price_source="static",
        cost_tracking=True,
        currency="USD",
    )
    economics.note_telemetry(
        {"board": {"ip": device_ip}, "power": {"total_w": 100.0}}, 0.0
    )


def telem(economics: TokenEconomics, watts: float, now: float) -> None:
    """One telemetry tick with the board section riding EVERY time — its
    absence clears the tracked device IP (the local-attribution rule), so
    every mid-run tick must carry it."""
    economics.note_telemetry(
        {"board": {"ip": DEVICE_IP}, "power": {"total_w": watts}}, now
    )


def deployment(
    *,
    model: str = MODEL,
    api_base: str = f"http://{DEVICE_IP}:6001/v1",
    input_cost: float = 1e-6,
    output_cost: float = 2e-6,
    cache_read: float | None = None,
    cache_creation: float | None = None,
) -> DeploymentPrice:
    return DeploymentPrice(
        model_name=model,
        api_base=api_base,
        input_cost_per_token=input_cost,
        output_cost_per_token=output_cost,
        cache_read_input_token_cost=cache_read,
        cache_creation_input_token_cost=cache_creation,
    )


# --------------------------------------------------------------- two-sample --


def test_rates_need_two_samples_and_reset_recovers() -> None:
    economics = TokenEconomics()
    tick(
        economics, 0.0, prompt=1000.0, completion=500.0, models={MODEL: (1000.0, 500.0)}
    )
    assert economics.server_rates == {}  # first sample: no rate yet
    assert economics.local_tok_s == 0.0

    tick(
        economics,
        100.0,
        prompt=1100.0,
        completion=550.0,
        models={MODEL: (1100.0, 550.0)},
    )
    rate = economics.server_rates[("vllm", 6001)]
    assert rate.total_tps == pytest.approx(1.5)  # 150 tokens / 100 s
    assert rate.prompt_tps == pytest.approx(1.0)
    assert rate.completion_tps == pytest.approx(0.5)
    model_rate = rate.models[MODEL]
    assert model_rate.tok_s == pytest.approx(1.5)
    assert (model_rate.prompt, model_rate.completion) == (1100.0, 550.0)

    # Engine restart: counters fall -> the interval is discarded (reset
    # guard), the rate is gone until the next clean pair.
    tick(economics, 200.0, prompt=5.0, completion=2.0, models={MODEL: (5.0, 2.0)})
    assert economics.server_rates == {}
    tick(economics, 260.0, prompt=15.0, completion=7.0, models={MODEL: (15.0, 7.0)})
    assert economics.server_rates[("vllm", 6001)].total_tps == pytest.approx(0.25)


def test_metrics_vanishing_drops_the_rate() -> None:
    economics = TokenEconomics()
    tick(economics, 0.0, prompt=1.0, completion=1.0)
    tick(economics, 60.0, prompt=2.0, completion=2.0)
    assert economics.server_rates
    tick(economics, 120.0, prompt=None)  # metrics absent this cycle
    assert economics.server_rates == {}


# ---------------------------------------------------- per-engine totals --


def test_server_totals_first_sample_and_growth() -> None:
    """Lifetime totals are readable on the first valid metrics sample."""
    economics = TokenEconomics()
    tick(economics, 0.0, prompt=1000.0, completion=400.0)
    assert economics.server_rates == {}  # rate still waits for two samples
    assert economics.server_totals[("vllm", 6001)] == ServerTotals(1000.0, 400.0)

    tick(economics, 10.0, prompt=1150.0, completion=470.0)
    assert economics.server_totals[("vllm", 6001)] == ServerTotals(1150.0, 470.0)
    rate = economics.server_rates[("vllm", 6001)]
    assert rate.prompt_tps == pytest.approx(15.0)
    assert rate.completion_tps == pytest.approx(7.0)


def test_server_totals_reset_absent_and_out_of_order_never_regress() -> None:
    """Reset/absent samples drop to None; stale/duplicate samples hold."""
    economics = TokenEconomics()
    economics.note_services(
        [(("vllm", 6001), metrics(100.0, 50.0, sampled_at=stamp(1000.0)))], 1000.0
    )
    economics.note_services(
        [(("vllm", 6001), metrics(200.0, 80.0, sampled_at=stamp(1010.0)))], 1010.0
    )
    # Out-of-order older stamp: ignored — totals never regress.
    economics.note_services(
        [(("vllm", 6001), metrics(50.0, 20.0, sampled_at=stamp(1005.0)))], 1005.0
    )
    assert economics.server_totals[("vllm", 6001)] == ServerTotals(200.0, 80.0)
    # Duplicate stamp: skipped whole — the later counter values are not used.
    economics.note_services(
        [(("vllm", 6001), metrics(900.0, 900.0, sampled_at=stamp(1010.0)))], 1020.0
    )
    assert economics.server_totals[("vllm", 6001)] == ServerTotals(200.0, 80.0)
    # Reset guard (counters fall): totals drop alongside the rate.
    economics.note_services(
        [(("vllm", 6001), metrics(5.0, 2.0, sampled_at=stamp(1020.0)))], 1030.0
    )
    assert economics.server_rates == {}
    assert ("vllm", 6001) not in economics.server_totals
    # The next clean sample restores them from the agent lifetime counters.
    economics.note_services(
        [(("vllm", 6001), metrics(15.0, 7.0, sampled_at=stamp(1030.0)))], 1040.0
    )
    assert economics.server_totals[("vllm", 6001)] == ServerTotals(15.0, 7.0)
    # Absent metrics block drops the totals and the rate.
    economics.note_services([(("vllm", 6001), None)], 1050.0)
    assert economics.server_totals == {}
    assert economics.server_rates == {}


def test_server_totals_recover_after_absent_metrics() -> None:
    """Absent metrics drop totals; the next valid sample restores them."""
    economics = TokenEconomics()
    tick(economics, 0.0, prompt=100.0, completion=50.0)
    assert economics.server_totals[("vllm", 6001)] == ServerTotals(100.0, 50.0)
    tick(economics, 10.0, prompt=None)
    assert economics.server_totals == {}
    assert economics.server_rates == {}
    tick(economics, 20.0, prompt=120.0, completion=60.0)
    assert economics.server_totals[("vllm", 6001)] == ServerTotals(120.0, 60.0)
    assert economics.server_rates == {}


def test_server_totals_basis_switch_updates_totals_while_rate_drops() -> None:
    """A sampled↔arrival basis switch has no comparable interval for a rate,
    but the lifetime counters still update."""
    economics = TokenEconomics()
    key: ServerKey = ("vllm", 6001)
    economics.note_services(
        [(key, metrics(100.0, 50.0, sampled_at=stamp(1000.0)))], 1000.0
    )
    economics.note_services(
        [(key, metrics(200.0, 80.0, sampled_at=stamp(1010.0)))], 1010.0
    )
    assert economics.server_rates[key].prompt_tps == pytest.approx(10.0)
    assert economics.server_totals[key] == ServerTotals(200.0, 80.0)

    # sampled → arrival: no stamp, so the interval basis differs.
    tick(economics, 1020.0, prompt=300.0, completion=120.0)
    assert economics.server_totals[key] == ServerTotals(300.0, 120.0)
    assert economics.server_rates == {}

    # arrival → sampled: basis differs again; totals still update.
    economics.note_services(
        [(key, metrics(340.0, 140.0, sampled_at=stamp(1030.0)))], 1030.0
    )
    assert economics.server_totals[key] == ServerTotals(340.0, 140.0)
    assert economics.server_rates == {}


def test_server_totals_pruned_when_engine_disappears_from_scan() -> None:
    """A server key no longer in the scan is pruned from totals."""
    economics = TokenEconomics()
    served: ServerKey = ("vllm", 6001)
    gone: ServerKey = ("tensorfold", 8888)
    economics.note_services(
        [
            (served, metrics(100.0, 50.0)),
            (gone, metrics(10.0, 5.0)),
        ],
        0.0,
    )
    assert economics.server_totals == {
        served: ServerTotals(100.0, 50.0),
        gone: ServerTotals(10.0, 5.0),
    }
    economics.note_services([(served, metrics(110.0, 55.0))], 10.0)
    assert economics.server_totals == {served: ServerTotals(110.0, 55.0)}


def test_negative_counters_rejected_as_missing() -> None:
    """Negative lifetime counters are invalid: treated as a missing sample."""
    economics = TokenEconomics()
    key: ServerKey = ("vllm", 6001)
    tick(economics, 0.0, prompt=-5.0, completion=10.0)
    assert economics.server_totals == {}
    assert economics.server_rates == {}
    tick(economics, 10.0, prompt=100.0, completion=50.0)
    assert economics.server_totals[key] == ServerTotals(100.0, 50.0)
    # A later negative counter drops totals/rates instead of exposing -1.
    tick(economics, 20.0, prompt=120.0, completion=-1.0)
    assert economics.server_totals == {}
    assert economics.server_rates == {}
    tick(economics, 30.0, prompt=140.0, completion=70.0)
    assert economics.server_totals[key] == ServerTotals(140.0, 70.0)


# ------------------------------------------------------------ energy + spend --


def test_energy_integrates_and_restores() -> None:
    economics = TokenEconomics()
    economics.restore(energy_kwh=5.0, spend_total=None, savings_total=None)
    assert economics.energy_kwh == 5.0

    # 90 W over one hour = 0.09 kWh; the first tick only samples.
    economics.note_telemetry({"power": {"total_w": 90.0}}, 0.0)
    assert economics.energy_kwh == 5.0
    economics.note_telemetry({"power": {"total_w": 90.0}}, 3600.0)
    assert economics.energy_kwh == pytest.approx(5.0 + 90.0 * 3600.0 / JOULES_PER_KWH)

    # A long gap (suspend) never integrates a phantom interval.
    economics.note_telemetry({"power": {"total_w": 90.0}}, 999999.0)
    assert economics.energy_kwh == pytest.approx(5.0 + 90.0 * 3600.0 / JOULES_PER_KWH)

    # Garbage restores are ignored (the accumulator never goes below proof).
    fresh = TokenEconomics()
    fresh.restore(energy_kwh=-3.0, spend_total=None, savings_total=None)
    assert fresh.energy_kwh == 0.0


def test_restore_savings_round_trip_signed() -> None:
    """The restore guards.

    Savings are SIGNED — a net loss (owned watts costing more than the
    cloud equivalent) restores EXACTLY, zero included. Energy/spend stay
    finite-and-nonnegative (energy money);
    non-finite garbage is skipped everywhere.
    """
    negative = -0.00046516416650651  # the live-proof value
    economics = TokenEconomics()
    economics.restore(energy_kwh=None, spend_total=None, savings_total=negative)
    assert economics.savings_total == negative  # exact — no guard loss

    # Zero is a valid restore for every accumulator.
    economics = TokenEconomics()
    economics.restore(energy_kwh=0.0, spend_total=0.0, savings_total=0.0)
    economics.configure(
        price_per_kwh=1.0, price_source="static", cost_tracking=True, currency="USD"
    )
    assert economics.energy_kwh == 0.0
    assert economics.spend_total == 0.0
    assert economics.savings_total == 0.0

    # Energy/spend reject the negative (they can never be negative).
    economics = TokenEconomics()
    economics.restore(energy_kwh=-1.0, spend_total=-1.0, savings_total=None)
    economics.configure(
        price_per_kwh=1.0, price_source="static", cost_tracking=True, currency="USD"
    )
    assert economics.energy_kwh == 0.0
    assert economics.spend_total == 0.0

    # Non-finite garbage never lands in any accumulator.
    economics = TokenEconomics()
    economics.restore(
        energy_kwh=math.inf,
        spend_total=math.nan,
        savings_total=-math.inf,
    )
    economics.configure(
        price_per_kwh=1.0, price_source="static", cost_tracking=True, currency="USD"
    )
    assert economics.energy_kwh == 0.0
    assert economics.spend_total == 0.0
    assert economics.savings_total is None
    assert economics.persisted_state()["savings_total"] is None


def test_cumulative_unknown_vs_real_zero_semantics() -> None:
    """Unknown vs real 0.0 is explicit across restore and the toggle."""
    economics = TokenEconomics()
    economics.configure(
        price_per_kwh=None, price_source=None, cost_tracking=True, currency="USD"
    )
    assert economics.spend_total is None
    assert economics.savings_total is None
    snapshot = economics.persisted_state()
    assert snapshot["spend_total"] is None
    assert snapshot["savings_total"] is None

    # Price resolves: spend becomes a REAL 0.0; savings stays unknown until
    # the local/cloud spread resolves or the first accrual lands.
    economics.configure(
        price_per_kwh=1.0, price_source="static", cost_tracking=True, currency="USD"
    )
    assert economics.spend_total == 0.0
    assert economics.savings_total is None
    snapshot = economics.persisted_state()
    assert snapshot["spend_total"] == 0.0
    assert snapshot["savings_total"] is None

    # An unknown snapshot restores unknown, never a fabricated 0.0.
    fresh = TokenEconomics()
    fresh.restore(
        energy_kwh=None,
        spend_total=None,
        savings_total=None,
        model_saved=None,
    )
    assert fresh.persisted_state()["spend_total"] is None
    assert fresh.persisted_state()["savings_total"] is None

    # Cost tracking off gates the display to None but persists the real
    # values; toggling back on restores the real 0.0 (not unknown).
    off = TokenEconomics()
    off.configure(
        price_per_kwh=1.0,
        price_source="static",
        cost_tracking=False,
        currency="USD",
    )
    off.restore(energy_kwh=None, spend_total=0.0, savings_total=0.0)
    assert off.spend_total is None
    assert off.savings_total is None
    assert off.persisted_state()["spend_total"] == 0.0
    assert off.persisted_state()["savings_total"] == 0.0
    off.cost_tracking = True
    assert off.spend_total == 0.0
    assert off.savings_total == 0.0


def test_spend_gated_on_token_flow() -> None:
    economics = TokenEconomics()
    priced(economics)

    # No tokens flowing: watts are not inference spend.
    economics.note_telemetry({"power": {"total_w": 90.0}}, 0.0)
    economics.note_telemetry({"power": {"total_w": 90.0}}, 3600.0)
    assert economics.spend_total == 0.0
    assert economics.energy_kwh > 0.0  # energy itself always integrates

    # Tokens flowing: the same interval now attributes spend.
    tick(economics, 0.0, prompt=0.0, completion=0.0)
    tick(economics, 1.0, prompt=10.0, completion=10.0)  # 10 tok/s local
    assert economics.local_tok_s == pytest.approx(20.0)
    assert economics.joules_per_token == pytest.approx(90.0 / 20.0)
    economics.note_telemetry({"power": {"total_w": 90.0}}, 1.0)
    economics.note_telemetry({"power": {"total_w": 90.0}}, 61.0)
    # The pre-token energy held while the flow flag was false flushes to spend
    # when tokens start, and the 60 s interval is attributed directly — spend
    # conserves energy × price.
    assert economics.spend_total == pytest.approx(economics.energy_kwh * 3.6)


def test_local_price_math() -> None:
    """the local price is the WINDOWED marginal — the spend
    accumulator's delta over the token delta of the SAME span.

    Hand-computed sequence (price 3.6, W pinned 100):
    - feed@0 (0,0): pairing baseline (spend 0);
    - feed@1 (10,10): rate 20 tok/s, pending tokens 20;
    - telemetry@11: Δt = 11 s at 100 W → 1100 J; tokens were flowing
      (20 tok/s) so the charge lands: 1100 × 3.6/3.6e6 = 1.1e-3;
    - feed@12 (30,30): Δtokens 40 → pending 60; Δspend 1.1e-3 ⇒ the
      window pairs: 1.1e-3 / (60/1e6) = 18.333… display/1M tokens.
    """
    economics = TokenEconomics()
    priced(economics)
    tick(economics, 0.0, prompt=0.0, completion=0.0)
    tick(economics, 1.0, prompt=10.0, completion=10.0)
    telem(economics, 100.0, 11.0)
    tick(economics, 12.0, prompt=30.0, completion=30.0)
    charge = 100.0 * 11.0 * 3.6 / JOULES_PER_KWH  # 1.1e-3
    assert economics.local_per_mtok == pytest.approx(charge * 1_000_000.0 / 60.0)
    assert economics.local_window == pytest.approx(charge * 1_000_000.0 / 60.0)
    assert economics.window_tokens == pytest.approx(60.0)
    # One paired window ⇒ the lifetime companion equals the window.
    assert economics.local_lifetime == pytest.approx(
        economics.local_window  # type: ignore[arg-type]
    )
    # joules_per_token stays the raw physics indicator (unchanged): the
    # last W sample over the latest window rate — 100 W / (40 tok / 11 s).
    assert economics.joules_per_token == pytest.approx(100.0 / (40.0 / 11.0))


# ------------------------------------------------------------------ litellm --


def two_tick_rates(economics: TokenEconomics) -> None:
    """Two services ticks giving the model real counts (rate exists)."""
    tick(economics, 0.0, prompt=300.0, completion=100.0, models={MODEL: (300.0, 100.0)})
    tick(
        economics, 50.0, prompt=330.0, completion=130.0, models={MODEL: (330.0, 130.0)}
    )


def test_cloud_blend_weighted_by_actual_ratio() -> None:
    economics = TokenEconomics()
    priced(economics)
    two_tick_rates(economics)
    economics.set_pricing((deployment(),))

    # Cumulative model counts 330/130 -> blend (330*1.0 + 130*2.0)/460.
    expected = (330.0 * 1.0 + 130.0 * 2.0) / 460.0
    assert economics.cloud_usd_per_mtok == pytest.approx(expected)
    row = economics.cloud_per_model[MODEL]
    assert row.local is True
    assert row.usd_per_mtok_in == pytest.approx(1.0)
    assert row.usd_per_mtok_out == pytest.approx(2.0)
    assert row.usd_per_mtok == pytest.approx(expected)
    assert economics.model_usd_per_mtok(("vllm", 6001), MODEL) == pytest.approx(
        expected
    )


def test_host_match_edge_cases() -> None:
    """The host parser's garbage paths."""
    # unparsable / empty api_base: never local
    assert not deployment(api_base="::::").local_to("1.2.3.4")
    assert not deployment(api_base="").local_to("1.2.3.4")
    assert not deployment(api_base=None).local_to("1.2.3.4")
    # a deployment with no device ip: only loopback counts
    loopback = deployment(api_base="http://localhost:4000/v1")
    assert loopback.local_to(None)
    assert not deployment(api_base="http://10.0.0.9:4000/v1").local_to(None)


def test_host_match_local_attribution() -> None:
    # Device IP match.
    assert deployment(api_base=f"http://{DEVICE_IP}:6001/v1").local_to(DEVICE_IP)
    # Loopback spellings count as local.
    for base in ("http://127.0.0.1:6001/v1", "http://localhost:6001/v1"):
        assert deployment(api_base=base).local_to(DEVICE_IP)
    # Another host is NOT local — and rides the attrs only.
    remote = deployment(api_base="http://192.168.77.99:6001/v1")
    assert not remote.local_to(DEVICE_IP)
    assert not remote.local_to(None)

    economics = TokenEconomics()
    priced(economics)
    two_tick_rates(economics)
    economics.set_pricing((remote,))
    assert economics.cloud_usd_per_mtok is None  # nothing local counts
    row = economics.cloud_per_model[MODEL]
    assert row.local is False
    assert row.usd_per_mtok is None  # no blend for remote rows
    # A mixed set: the local deployment's price wins the blend.
    economics.set_pricing((remote, deployment()))
    assert economics.cloud_usd_per_mtok is not None


def test_keyless_degradation() -> None:
    economics = TokenEconomics()
    priced(economics)
    # Pairing sequence: baseline, tokens, charge, pair.
    tick(economics, 0.0, prompt=0.0, completion=0.0)
    tick(economics, 1.0, prompt=10.0, completion=10.0)  # pending 20, 20 tok/s
    telem(economics, 100.0, 2.0)  # 2e-4 charge
    tick(economics, 3.0, prompt=10.0, completion=10.0)  # Δtok 0 → pairs pending
    # No key => no pricing ever set: cloud/savings stay None, never fake.
    economics.set_pricing(None)
    assert economics.cloud_per_model == {}
    assert economics.cloud_usd_per_mtok is None
    assert economics.cloud_per_mtok is None
    assert economics.savings_rate is None
    assert economics.savings_total is None
    # The local side is energy-derived — it does NOT need the key: the
    # window paired at 2e-4 / (20/1e6) = 10.0.
    assert economics.local_per_mtok == pytest.approx(10.0)


def test_savings_integrates_rate_times_tokens() -> None:
    """the savings accrue ON THE PAIRED WINDOW —
    ``(cloud − marginal) × paired Δtokens / 1e6`` — so summed over
    pairings the total is exactly cloud-$ minus energy-$ on the same
    tokens (the research verdict's ratio-free check).

    Hand-computed sequence (price 3.6, W 100, fx 2.0, in 1.0 / out 2.0):
    - feed@0 (0,0): baseline;
    - feed@1 (15000,15000): pending 30000, rate 30000 tok/s;
    - telemetry@2: Δt 2 s → 200 J → charge 200×3.6/3.6e6 = 2e-4;
    - feed@3 (30000,30000): Δtokens 30000 → pending 60000; pairs at
      2e-4/(60000/1e6) = 3.333…e-3. The blend over the lifetime counts
      (30000,30000): (30000×1 + 30000×2)/60000 = 1.5 USD → display 3.0.
    """
    economics = TokenEconomics()
    priced(economics)
    tick(economics, 0.0, prompt=0.0, completion=0.0, models={MODEL: (0.0, 0.0)})
    tick(
        economics,
        1.0,
        prompt=15000.0,
        completion=15000.0,
        models={MODEL: (15000.0, 15000.0)},
    )
    telem(economics, 100.0, 2.0)
    economics.set_pricing((deployment(),))
    economics.set_fx(2.0, "identity", None)
    tick(
        economics,
        3.0,
        prompt=30000.0,
        completion=30000.0,
        models={MODEL: (30000.0, 30000.0)},
    )
    local_cost = economics.local_per_mtok
    usd = economics.cloud_usd_per_mtok
    display = economics.cloud_per_mtok
    rate = economics.savings_rate
    assert local_cost == pytest.approx(2e-4 * 1_000_000.0 / 60000.0)
    assert usd == pytest.approx(1.5)
    assert display == pytest.approx(2.0 * usd)
    assert rate == pytest.approx(display - local_cost)  # identity holds
    # The accrual basis is the PAIRED window's tokens (60000), not the raw
    # tick delta: one pairing, one accrual.
    assert economics.savings_total == pytest.approx(
        rate * 60000.0 / 1_000_000.0  # type: ignore[operator]
    )


def test_cost_tracking_toggle_gates_money() -> None:
    economics = TokenEconomics()
    priced(economics)
    two_tick_rates(economics)
    # a charge + closing feed pair the window, so the money side
    # is genuinely alive before the toggle.
    telem(economics, 100.0, 51.0)  # Δt 51 → 5100 J → 5.1e-4 charge
    tick(
        economics, 52.0, prompt=330.0, completion=130.0, models={MODEL: (330.0, 130.0)}
    )  # Δtok 0 → pairs the pending 60
    economics.set_pricing((deployment(),))
    economics.set_fx(1.5, "ecb", None)
    assert economics.cloud_usd_per_mtok is not None
    assert economics.savings_rate is not None

    before = economics.savings_total
    assert before is not None
    economics.cost_tracking = False
    assert economics.cloud_usd_per_mtok is None
    assert economics.cloud_per_model == {}
    assert economics.savings_rate is None
    assert economics.local_per_mtok is None  # the window gates with the money
    assert economics.savings_total is None  # display gated, value preserved
    tick(
        economics, 150.0, prompt=390.0, completion=190.0, models={MODEL: (390.0, 190.0)}
    )
    economics.cost_tracking = True
    assert economics.savings_total == before  # no integration while off


# ------------------------------------------------------------------- parsers --


def test_parse_model_info_valid_and_malformed() -> None:
    payload = {
        "data": [
            {
                "model_name": MODEL,
                "litellm_params": {"api_base": "http://10.0.0.2:4000/v1"},
                "model_info": {
                    "input_cost_per_token": 1.5e-7,
                    "output_cost_per_token": 5e-7,
                    "cache_read_input_token_cost": 3e-8,
                    "cache_creation_input_token_cost": 4e-8,
                },
            },
            {"model_name": ""},  # skipped
            "junk",  # skipped
            {"litellm_params": {}},  # skipped: no model_name
        ]
    }
    prices = parse_model_info(payload)
    (only,) = prices
    assert only.model_name == MODEL
    assert only.usd_per_mtok_in == pytest.approx(0.15)
    assert only.usd_per_mtok_out == pytest.approx(0.5)
    assert only.usd_per_mtok_cache == pytest.approx(0.03)
    assert only.usd_per_mtok_cache_creation == pytest.approx(0.04)
    assert only.local_to("10.0.0.2")
    # Garbage payloads never raise.
    assert parse_model_info(None) == ()
    assert parse_model_info({"data": "nope"}) == ()
    assert parse_model_info([]) == ()


def _cache_entry(
    *,
    name: str = MODEL,
    upstream: str | None = None,
    cache_read: object = None,
    cache_creation: object = None,
) -> dict[str, Any]:
    info: dict[str, Any] = {
        "input_cost_per_token": 1e-6,
        "output_cost_per_token": 2e-6,
    }
    if cache_read is not None:
        info["cache_read_input_token_cost"] = cache_read
    if cache_creation is not None:
        info["cache_creation_input_token_cost"] = cache_creation
    params: dict[str, Any] = {"api_base": f"http://{DEVICE_IP}:6001/v1"}
    if upstream is not None:
        params["model"] = upstream
    return {
        "model_name": name,
        "litellm_params": params,
        "model_info": info,
    }


def test_parse_model_info_cache_creation_present_absent_and_guards() -> None:
    # Parsed when present.
    (present,) = parse_model_info(
        {"data": [_cache_entry(cache_read=1e-7, cache_creation=2e-7)]}
    )
    assert present.cache_creation_input_token_cost == pytest.approx(2e-7)
    assert present.usd_per_mtok_cache_creation == pytest.approx(0.2)

    # Absent cache_creation/cache_read: fields are None, effective
    # properties fall back to the per-new-input-token price.
    (absent,) = parse_model_info({"data": [_cache_entry()]})
    assert absent.cache_creation_input_token_cost is None
    assert absent.cache_read_input_token_cost is None
    assert absent.usd_per_mtok_cache_creation == pytest.approx(1.0)
    assert absent.usd_per_mtok_cache == pytest.approx(1.0)

    # NaN / huge-int values count as absent (fallback input).
    (nan_entry,) = parse_model_info({"data": [_cache_entry(cache_creation=math.nan)]})
    assert nan_entry.cache_creation_input_token_cost is None
    assert nan_entry.usd_per_mtok_cache_creation == pytest.approx(1.0)
    (huge_entry,) = parse_model_info({"data": [_cache_entry(cache_creation=10**400)]})
    assert huge_entry.cache_creation_input_token_cost is None
    assert huge_entry.usd_per_mtok_cache_creation == pytest.approx(1.0)


def test_parse_model_info_merges_cache_creation_across_aliases() -> None:
    payload = {
        "data": [
            _cache_entry(
                name="alias-a",
                upstream="hosted_vllm/shared-model",
                cache_read=1e-7,
            ),
            _cache_entry(
                name="alias-b",
                upstream="hosted_vllm/shared-model",
                cache_creation=2e-7,
            ),
        ]
    }
    (merged,) = parse_model_info(payload)
    assert merged.cache_creation_input_token_cost == pytest.approx(2e-7)
    assert merged.cache_read_input_token_cost == pytest.approx(1e-7)
    assert merged.usd_per_mtok_cache_creation == pytest.approx(0.2)
    assert merged.usd_per_mtok_cache == pytest.approx(0.1)
    assert set(merged.aliases) == {"alias-a", "alias-b"}


def test_parse_model_info_explicit_zero_cache_rates() -> None:
    # 0.0 is a declared rate, not absence: it wins over the input fallback.
    for cache_read, cache_creation in ((0.0, None), (None, 0.0), (0.0, 0.0)):
        (row,) = parse_model_info(
            {
                "data": [
                    _cache_entry(cache_read=cache_read, cache_creation=cache_creation)
                ]
            }
        )
        assert row.usd_per_mtok_in == pytest.approx(1.0)
        if cache_read is not None:
            assert row.cache_read_input_token_cost == 0.0
            assert row.usd_per_mtok_cache == 0.0
        if cache_creation is not None:
            assert row.cache_creation_input_token_cost == 0.0
            assert row.usd_per_mtok_cache_creation == 0.0


def test_parse_model_info_merge_preserves_explicit_zero() -> None:
    # An alias carrying explicit 0.0 keeps it; a later alias's nonzero rate
    # must not overwrite it.
    payload = {
        "data": [
            _cache_entry(
                name="alias-a",
                upstream="hosted_vllm/shared-model",
                cache_read=0.0,
                cache_creation=0.0,
            ),
            _cache_entry(
                name="alias-b",
                upstream="hosted_vllm/shared-model",
                cache_read=1e-7,
                cache_creation=2e-7,
            ),
        ]
    }
    (merged,) = parse_model_info(payload)
    assert merged.cache_read_input_token_cost == 0.0
    assert merged.cache_creation_input_token_cost == 0.0
    assert merged.usd_per_mtok_cache == 0.0
    assert merged.usd_per_mtok_cache_creation == 0.0

    # Absent first, explicit 0.0 second: the zero fills the gap.
    payload_reversed = {
        "data": [
            _cache_entry(name="alias-a", upstream="hosted_vllm/shared-model"),
            _cache_entry(
                name="alias-b",
                upstream="hosted_vllm/shared-model",
                cache_read=0.0,
                cache_creation=0.0,
            ),
        ]
    }
    (merged_zero,) = parse_model_info(payload_reversed)
    assert merged_zero.cache_read_input_token_cost == 0.0
    assert merged_zero.cache_creation_input_token_cost == 0.0
    assert merged_zero.usd_per_mtok_cache == 0.0
    assert merged_zero.usd_per_mtok_cache_creation == 0.0


def test_economics_deployment_merge_fills_cache_creation() -> None:
    economics = TokenEconomics()
    priced(economics)
    economics.set_fx(1.0, "identity", None)
    economics.set_pricing(
        (
            deployment(cache_read=1e-7),
            deployment(cache_creation=2e-7),
        )
    )
    rows = economics.cloud_per_model
    assert len(rows) == 1
    row = rows[MODEL]
    assert row.cloud_cache_usd_per_mtok == pytest.approx(0.1)
    assert row.cloud_cache_creation_usd_per_mtok == pytest.approx(0.2)


def test_economics_deployment_merge_preserves_explicit_zero() -> None:
    economics = TokenEconomics()
    priced(economics)
    economics.set_fx(1.0, "identity", None)
    economics.set_pricing(
        (
            deployment(cache_read=0.0, cache_creation=0.0),
            deployment(cache_read=1e-7, cache_creation=2e-7),
        )
    )
    row = economics.cloud_per_model[MODEL]
    assert row.cloud_cache_usd_per_mtok == 0.0
    assert row.cloud_cache_creation_usd_per_mtok == 0.0
    assert row.usd_per_mtok is None  # no tokens yet — blend not computed


def test_extract_helpers() -> None:
    assert extract_power_total({"total_w": 12.5}) == 12.5
    assert extract_power_total({"tot": {"power": 7.0}}) == 7.0  # legacy shape
    assert extract_power_total(None) is None
    assert extract_power_total({"total_w": "12"}) is None
    assert extract_device_ip({"ip": "10.0.0.5"}) == "10.0.0.5"
    assert extract_device_ip({"ip": 5}) is None
    assert extract_device_ip(None) is None


def test_parse_extra_ports() -> None:
    assert parse_extra_ports("6001, 7000,junk,6001,0,70000,-1") == [6001, 7000]
    assert parse_extra_ports("") == []
    assert parse_extra_ports("  ") == []


# ------------------------------------------------------- sampled_at --


def test_sampled_at_windows_drive_rates_not_arrival() -> None:
    # The rate window comes from the metrics stamps, NOT the HA arrival
    # times: the stamps are 10 s apart while the arrivals are minutes
    # apart — the rate must reflect the 10 s sample window.
    economics = TokenEconomics()
    economics.note_services(
        [(("vllm", 6001), metrics(0.0, 0.0, sampled_at=stamp(1000.0)))], 50000.0
    )
    economics.note_services(
        [(("vllm", 6001), metrics(50.0, 50.0, sampled_at=stamp(1010.0)))], 90000.0
    )
    rate = economics.server_rates[("vllm", 6001)]
    assert rate.total_tps == pytest.approx(10.0)  # 100 tokens / 10 s


def test_identical_stamp_skips_the_sample() -> None:
    # The fast feed can deliver the SAME scrape twice (the agent has not
    # re-scanned yet): an identical stamp means nothing new — the rate and
    # the previous sample both survive untouched.
    economics = TokenEconomics()
    economics.note_services(
        [(("vllm", 6001), metrics(0.0, 0.0, sampled_at=stamp(1000.0)))], 100.0
    )
    economics.note_services(
        [(("vllm", 6001), metrics(20.0, 10.0, sampled_at=stamp(1010.0)))], 110.0
    )
    first = economics.server_rates[("vllm", 6001)]
    assert first.total_tps == pytest.approx(3.0)
    # Same stamp again with NEWER counter values: still skipped (no window).
    economics.note_services(
        [(("vllm", 6001), metrics(900.0, 900.0, sampled_at=stamp(1010.0)))], 120.0
    )
    assert economics.server_rates[("vllm", 6001)] == first


def test_unparseable_stamp_falls_back_to_arrival() -> None:
    economics = TokenEconomics()
    broken = metrics(0.0, 0.0)
    broken["sampled_at"] = "not-a-timestamp"
    economics.note_services([(("vllm", 6001), broken)], 0.0)
    economics.note_services([(("vllm", 6001), metrics(30.0, 30.0))], 30.0)
    assert economics.server_rates[("vllm", 6001)].total_tps == pytest.approx(2.0)


# ------------------------------------------------- display currency --


def test_display_currency_math_end_to_end() -> None:
    # Panel price in PLN (display currency), FX 2.0 USD->PLN: the local
    # window marginal is PLN, the cloud blend converts to PLN, savings are
    # PLN. The sequence (price 4.0, W 100):
    # - telemetry@0 sample; feed@0 (0,0) baseline;
    # - feed@10 (5,5): pending 10, rate 1 tok/s;
    # - telemetry@20: Δt 20 s → 2000 J → charge 2000×4.0/3.6e6;
    # - feed@21 (10,10): Δtokens 10 → pending 20 ⇒ pairs at
    #   (2000×4.0/3.6e6) / (20/1e6) = 111.11… PLN/1M tokens.
    economics = TokenEconomics()
    economics.configure(
        price_per_kwh=4.0, price_source="static", cost_tracking=True, currency="PLN"
    )
    economics.note_telemetry(
        {"board": {"ip": DEVICE_IP}, "power": {"total_w": 100.0}}, 0.0
    )
    tick(economics, 0.0, prompt=0.0, completion=0.0, models={MODEL: (0.0, 0.0)})
    tick(
        economics,
        10.0,
        prompt=5.0,
        completion=5.0,
        models={MODEL: (5.0, 5.0)},
    )
    economics.note_telemetry(
        {"board": {"ip": DEVICE_IP}, "power": {"total_w": 100.0}}, 20.0
    )
    tick(
        economics,
        21.0,
        prompt=10.0,
        completion=10.0,
        models={MODEL: (10.0, 10.0)},
    )
    assert economics.currency == "PLN"
    charge = 2000.0 * 4.0 / JOULES_PER_KWH
    assert economics.local_per_mtok == pytest.approx(
        charge * 1_000_000.0 / 20.0
    )  # == 100 J/token × 4.0 / 3.6 for the aligned windows
    economics.set_pricing((deployment(),))
    # No FX yet: the display side stays honestly unknown.
    assert economics.cloud_per_mtok is None
    assert economics.savings_rate is None
    economics.set_fx(2.0, "ecb", "2026-12-15")
    usd = economics.cloud_usd_per_mtok
    display = economics.cloud_per_mtok
    local_cost = economics.local_per_mtok
    assert usd is not None
    assert display is not None
    assert local_cost is not None
    assert usd == pytest.approx((10.0 * 1.0 + 10.0 * 2.0) / 20.0)  # 1.5
    assert display == pytest.approx(2.0 * usd)
    rate = economics.savings_rate
    assert rate is not None
    # The local marginal can exceed the cloud blend — a negative spread is
    # honest (savings are signed, never floored).
    assert rate == pytest.approx(display - local_cost)


def test_spend_integrates_in_display_currency() -> None:
    # Fresh engine: the panel price is PLN, the spend total integrates PLN.
    economics = TokenEconomics()
    economics.configure(
        price_per_kwh=4.0, price_source="static", cost_tracking=True, currency="PLN"
    )
    economics.note_telemetry({"power": {"total_w": 100.0}}, 0.0)
    economics.note_services([(("vllm", 6001), metrics(0.0, 0.0))], 0.0)
    economics.note_services([(("vllm", 6001), metrics(10.0, 10.0))], 10.0)
    assert economics.local_tok_s > 0.0  # attribution gate is open
    economics.note_telemetry({"power": {"total_w": 100.0}}, 60.0)
    expected_kwh = 100.0 * 60.0 / JOULES_PER_KWH
    assert economics.spend_total == pytest.approx(expected_kwh * 4.0)


def test_fx_garbage_clears_the_row() -> None:
    economics = TokenEconomics()
    economics.set_fx(-1.0, "entity", None)
    assert economics.fx_rate is None
    assert economics.fx_source is None
    economics.set_fx(0.0, "ecb", None)
    assert economics.fx_rate is None


# --------------------------------------------- engines-only rollup --


def test_round12_litellm_never_becomes_rates() -> None:
    # litellm LEFT the token accounting — its records never
    # become rates, even when an older agent still ships a metrics block
    # for them. The rollup counts detected ENGINES only; the proxy stays
    # pure metadata (pricing + reachability).
    economics = TokenEconomics()
    priced(economics)
    economics.note_services(
        [
            (("vllm", 6001), metrics(0.0, 0.0)),
            (("litellm", 8000), metrics(0.0, 0.0)),
        ],
        0.0,
    )
    economics.note_services(
        [
            (("vllm", 6001), metrics(100.0, 100.0)),
            (("litellm", 8000), metrics(100.0, 100.0)),
        ],
        10.0,
    )
    # Only the engine has a rate; the device-level tok/s is its own.
    assert set(economics.server_rates) == {("vllm", 6001)}
    assert economics.local_tok_s == pytest.approx(20.0)


def test_round12_litellm_alone_counts_nothing() -> None:
    # A proxy-only view (no engine detected): no rates, no throughput —
    # the undercount is the accepted, documented trade (never
    # guessed, never proxied).
    economics = TokenEconomics()
    priced(economics)
    tick(economics, 0.0, prompt=0.0, completion=0.0, kind="litellm", port=8000)
    tick(economics, 10.0, prompt=50.0, completion=50.0, kind="litellm", port=8000)
    assert economics.server_rates == {}
    assert economics.local_tok_s == 0.0


def test_round12_savings_count_engine_tokens_only() -> None:
    # The savings integration counts ENGINE tokens; the litellm row is
    # metadata and never enters the math. the pairing window's
    # Δtokens is the accrual basis — hand-computed (price 3.6, W 100):
    # feed@0 baseline; feed@10 (300,100) → pending 400; telemetry@11
    # (Δt 11 s, 40 tok/s flowing) → charge 1100×3.6/3.6e6 = 1.1e-3;
    # feed@12 same counters (Δtok 0) → pairs at 1.1e-3/(400/1e6) = 2.75.
    # Cloud blend over (300,100): (300×1 + 100×2)/400 = 1.25 → the spread
    # is NEGATIVE (−1.5) — honest, savings are signed.
    economics = TokenEconomics()
    priced(economics)
    economics.set_fx(1.0, "identity", None)
    economics.set_pricing((deployment(),))
    economics.note_services(
        [
            (("vllm", 6001), metrics(0.0, 0.0, {MODEL: (0.0, 0.0)})),
            (("litellm", 8000), metrics(0.0, 0.0, {MODEL: (0.0, 0.0)})),
        ],
        0.0,
    )
    economics.note_services(
        [
            (("vllm", 6001), metrics(300.0, 100.0, {MODEL: (300.0, 100.0)})),
            (("litellm", 8000), metrics(300.0, 100.0, {MODEL: (300.0, 100.0)})),
        ],
        10.0,
    )
    telem(economics, 100.0, 11.0)
    economics.note_services(
        [
            (("vllm", 6001), metrics(300.0, 100.0, {MODEL: (300.0, 100.0)})),
            (("litellm", 8000), metrics(300.0, 100.0, {MODEL: (300.0, 100.0)})),
        ],
        12.0,
    )
    rate = economics.savings_rate
    assert rate == pytest.approx(-1.5)
    # 400 tokens (the engine's — the proxy duplicates none of them).
    assert economics.savings_total == pytest.approx(rate * 400.0 / 1_000_000.0)  # type: ignore[operator]


# ------------------------------------------------- cache-read pricing --


def test_cache_split_blend_new_and_cached_priced_apart() -> None:
    # The prompt total INCLUDES the cached tokens (vLLM semantics): the
    # blend prices (prompt − cached) at the cache-creation rate (here
    # declared) and cached at the cache-read rate — each cached token is
    # counted exactly once.
    economics = TokenEconomics()
    priced(economics)
    economics.set_fx(1.0, "identity", None)
    economics.set_pricing(
        (
            deployment(
                input_cost=1e-6,
                output_cost=2e-6,
                cache_read=1e-7,
                cache_creation=2e-7,
            ),
        )
    )
    # One model: prompt 1000 (of which 800 cached), completion 200.
    tick(economics, 0.0, prompt=0.0, completion=0.0, models={MODEL: (0.0, 0.0, 0.0)})
    tick(
        economics,
        10.0,
        prompt=1000.0,
        completion=200.0,
        models={MODEL: (1000.0, 200.0, 800.0)},
    )
    row = economics.cloud_per_model[MODEL]
    blend = row.usd_per_mtok
    assert blend is not None
    # new_prompt 200 @0.2 (cache creation) + cached 800 @0.1 (cache read)
    # + completion 200 @2.0, over 1200 tokens.
    expected = (200.0 * 0.2 + 800.0 * 0.1 + 200.0 * 2.0) / 1200.0
    assert blend == pytest.approx(expected)
    assert row.cached == pytest.approx(800.0)
    assert row.cloud_cache_usd_per_mtok == pytest.approx(0.1)
    assert row.cloud_cache_creation_usd_per_mtok == pytest.approx(0.2)
    # The per-engine attr method exposes the same effective creation rate.
    assert economics.model_cloud_cache_creation_usd_per_mtok(
        ("vllm", 6001), MODEL
    ) == pytest.approx(0.2)


def test_cache_price_absent_falls_back_to_input() -> None:
    # A deployment WITHOUT cache_creation/cache_read rates prices the
    # new-prompt and cached legs at the input rate (LiteLLM's fallback),
    # and the attrs document the effective prices actually used.
    economics = TokenEconomics()
    priced(economics)
    economics.set_pricing(
        (deployment(input_cost=1e-6, output_cost=2e-6, cache_read=None),)
    )
    tick(economics, 0.0, prompt=0.0, completion=0.0, models={MODEL: (0.0, 0.0, 0.0)})
    tick(
        economics,
        10.0,
        prompt=1000.0,
        completion=200.0,
        models={MODEL: (1000.0, 200.0, 800.0)},
    )
    row = economics.cloud_per_model[MODEL]
    assert row.cloud_cache_usd_per_mtok == pytest.approx(1.0)
    assert row.cloud_cache_creation_usd_per_mtok == pytest.approx(1.0)
    blend = row.usd_per_mtok
    assert blend is not None
    expected = (200.0 * 1.0 + 800.0 * 1.0 + 200.0 * 2.0) / 1200.0
    assert blend == pytest.approx(expected)


def test_cache_creation_absent_falls_back_to_input_only() -> None:
    # cache_creation absent falls back to input; cache_read stays declared.
    economics = TokenEconomics()
    priced(economics)
    economics.set_pricing(
        (deployment(input_cost=1e-6, output_cost=2e-6, cache_read=1e-7),)
    )
    tick(economics, 0.0, prompt=0.0, completion=0.0, models={MODEL: (0.0, 0.0, 0.0)})
    tick(
        economics,
        10.0,
        prompt=1000.0,
        completion=200.0,
        models={MODEL: (1000.0, 200.0, 800.0)},
    )
    row = economics.cloud_per_model[MODEL]
    assert row.cloud_cache_creation_usd_per_mtok == pytest.approx(1.0)
    assert row.cloud_cache_usd_per_mtok == pytest.approx(0.1)
    assert row.usd_per_mtok == pytest.approx(
        (200.0 * 1.0 + 800.0 * 0.1 + 200.0 * 2.0) / 1200.0
    )


def test_cache_read_absent_falls_back_to_input_only() -> None:
    # cache_read absent falls back to input; cache_creation stays declared.
    economics = TokenEconomics()
    priced(economics)
    economics.set_pricing(
        (deployment(input_cost=1e-6, output_cost=2e-6, cache_creation=2e-7),)
    )
    tick(economics, 0.0, prompt=0.0, completion=0.0, models={MODEL: (0.0, 0.0, 0.0)})
    tick(
        economics,
        10.0,
        prompt=1000.0,
        completion=200.0,
        models={MODEL: (1000.0, 200.0, 800.0)},
    )
    row = economics.cloud_per_model[MODEL]
    assert row.cloud_cache_usd_per_mtok == pytest.approx(1.0)
    assert row.cloud_cache_creation_usd_per_mtok == pytest.approx(0.2)
    assert row.usd_per_mtok == pytest.approx(
        (200.0 * 0.2 + 800.0 * 1.0 + 200.0 * 2.0) / 1200.0
    )


def test_cache_blend_overflow_scaling_uses_effective_prices() -> None:
    # Finite 1e308 pairs take the normalized scaling branch; it must use
    # the same effective cache-creation / cache-read prices as the normal
    # path (not the old input-only/zero behavior).
    from custom_components.jolt.economics import _blend

    price = deployment(
        input_cost=1e-6,
        output_cost=2e-6,
        cache_read=1e-7,
        cache_creation=2e-7,
    )
    usd = _blend(price, 1e308, 1e308, 5e307)
    assert usd is not None and math.isfinite(usd)
    # Scale by 1e308: new 0.5·0.2 + cached 0.5·0.1 + completion 1·2.0
    # all over (0.5 + 0.5 + 1).
    assert usd == pytest.approx((0.1 + 0.05 + 2.0) / 2.0)

    # Fallback prices ride the scaling branch too.
    plain = deployment(input_cost=1e-6, output_cost=2e-6)
    plain_usd = _blend(plain, 1e308, 1e308, 5e307)
    assert plain_usd is not None and math.isfinite(plain_usd)
    assert plain_usd == pytest.approx((0.5 * 1.0 + 0.5 * 1.0 + 1.0 * 2.0) / 2.0)


def test_cache_blend_explicit_zero_overrides_input_fallback() -> None:
    # Explicit 0.0 cache rates must stay zero (not fall back to input).
    from custom_components.jolt.economics import _blend

    both_zero = deployment(
        input_cost=1e-6,
        output_cost=2e-6,
        cache_read=0.0,
        cache_creation=0.0,
    )
    assert both_zero.usd_per_mtok_cache == 0.0
    assert both_zero.usd_per_mtok_cache_creation == 0.0
    # new 200 @0 + cached 800 @0 + completion 200 @2.0.
    assert _blend(both_zero, 1000.0, 200.0, 800.0) == pytest.approx(
        (200.0 * 0.0 + 800.0 * 0.0 + 200.0 * 2.0) / 1200.0
    )

    # Cache-read explicit zero only: the new leg falls back to input.
    read_zero = deployment(input_cost=1e-6, output_cost=2e-6, cache_read=0.0)
    assert read_zero.usd_per_mtok_cache == 0.0
    assert read_zero.usd_per_mtok_cache_creation == pytest.approx(1.0)
    assert _blend(read_zero, 1000.0, 200.0, 800.0) == pytest.approx(
        (200.0 * 1.0 + 800.0 * 0.0 + 200.0 * 2.0) / 1200.0
    )

    # Cache-creation explicit zero only: the cached leg falls back to input.
    creation_zero = deployment(input_cost=1e-6, output_cost=2e-6, cache_creation=0.0)
    assert creation_zero.usd_per_mtok_cache_creation == 0.0
    assert creation_zero.usd_per_mtok_cache == pytest.approx(1.0)
    assert _blend(creation_zero, 1000.0, 200.0, 800.0) == pytest.approx(
        (200.0 * 0.0 + 800.0 * 1.0 + 200.0 * 2.0) / 1200.0
    )

    # The row attrs carry the explicit zero effective prices.
    economics = TokenEconomics()
    priced(economics)
    economics.set_pricing((both_zero,))
    tick(economics, 0.0, prompt=0.0, completion=0.0, models={MODEL: (0.0, 0.0, 0.0)})
    tick(
        economics,
        10.0,
        prompt=1000.0,
        completion=200.0,
        models={MODEL: (1000.0, 200.0, 800.0)},
    )
    row = economics.cloud_per_model[MODEL]
    assert row.cloud_cache_usd_per_mtok == 0.0
    assert row.cloud_cache_creation_usd_per_mtok == 0.0
    assert row.usd_per_mtok == pytest.approx(
        (200.0 * 0.0 + 800.0 * 0.0 + 200.0 * 2.0) / 1200.0
    )


def test_cache_blend_overflow_branch_explicit_zero() -> None:
    from custom_components.jolt.economics import _blend

    price = deployment(
        input_cost=1e-6,
        output_cost=2e-6,
        cache_read=0.0,
        cache_creation=0.0,
    )
    usd = _blend(price, 1e308, 1e308, 5e307)
    assert usd is not None and math.isfinite(usd)
    # Scaled: new 0.5 @0 + cached 0.5 @0 + completion 1.0 @2.0 over 2.
    assert usd == pytest.approx((0.5 * 0.0 + 0.5 * 0.0 + 1.0 * 2.0) / 2.0)


def test_cached_absent_in_old_payload_is_zero() -> None:
    # Backward compatibility: an older agent's per-model rows carry no
    # ``cached`` key — the blend then prices every prompt token at the
    # input price.
    economics = TokenEconomics()
    priced(economics)
    economics.set_pricing((deployment(cache_read=1e-7),))
    tick(economics, 0.0, prompt=0.0, completion=0.0, models={MODEL: (0.0, 0.0)})
    tick(
        economics,
        10.0,
        prompt=1000.0,
        completion=200.0,
        models={MODEL: (1000.0, 200.0)},
    )
    row = economics.cloud_per_model[MODEL]
    assert row.cached == 0.0
    assert row.usd_per_mtok == pytest.approx((1000.0 * 1.0 + 200.0 * 2.0) / 1200.0)


def test_cached_above_prompt_is_clamped_across_blend_and_rows() -> None:
    # Live-verified invariant is cached <= prompt; a foreign/old payload
    # carrying cached > prompt is clamped to the prompt span so the blend
    # cannot price more cache-read tokens than prompt tokens.
    economics = TokenEconomics()
    priced(economics)
    economics.set_fx(1.0, "identity", None)
    economics.set_pricing(
        (deployment(input_cost=1e-6, output_cost=2e-6, cache_read=1e-7),)
    )
    tick(economics, 0.0, prompt=0.0, completion=0.0, models={MODEL: (0.0, 0.0, 0.0)})
    tick(
        economics,
        10.0,
        prompt=1000.0,
        completion=200.0,
        models={MODEL: (1000.0, 200.0, 1400.0)},
    )
    row = economics.cloud_per_model[MODEL]
    assert row.cached == pytest.approx(1000.0)
    # effective cached 1000 @0.1, new prompt 0 @1.0, completion 200 @2.0.
    expected = (0.0 * 1.0 + 1000.0 * 0.1 + 200.0 * 2.0) / 1200.0
    assert row.usd_per_mtok == pytest.approx(expected)


def test_custom_probe_kind_record_gets_token_accounting() -> None:
    # Custom probe records keep their user-chosen kind (e.g. "jan"); once the
    # agent attaches a metrics block, HA must count it like any engine.
    economics = TokenEconomics()
    tick(economics, 0.0, prompt=0.0, completion=0.0, port=8123, kind="jan")
    tick(economics, 10.0, prompt=100.0, completion=20.0, port=8123, kind="jan")
    assert economics.server_rates[("jan", 8123)].total_tps == pytest.approx(12.0)
    assert economics.local_tok_s == pytest.approx(12.0)


def test_cached_reset_guard_drops_the_model_rate() -> None:
    # A cached counter falling (engine restart) drops that model's rate —
    # the same guard as prompt/completion.
    economics = TokenEconomics()
    tick(economics, 0.0, prompt=0.0, completion=0.0, models={MODEL: (0.0, 0.0, 0.0)})
    tick(
        economics,
        10.0,
        prompt=100.0,
        completion=50.0,
        models={MODEL: (100.0, 50.0, 80.0)},
    )
    assert economics.server_rates[("vllm", 6001)].models[MODEL].cached == pytest.approx(
        80.0
    )
    tick(economics, 20.0, prompt=5.0, completion=2.0, models={MODEL: (5.0, 2.0, 1.0)})
    assert economics.server_rates == {}  # the interval was discarded


# ------------------------------------------- per-model savings --


def test_per_model_savings_accrue_from_lifetime_tokens() -> None:
    # saved_total = (cloud blend − local) × lifetime tokens, display
    # currency; honest unknown (None) while either side cannot resolve.
    economics = TokenEconomics()
    economics.configure(
        price_per_kwh=1.0, price_source="static", cost_tracking=True, currency="PLN"
    )
    # No power reading at all: joules-per-token unknown → local unknown.
    economics.note_telemetry({"board": {"ip": DEVICE_IP}}, 0.0)
    economics.set_fx(2.0, "entity", None)
    economics.set_pricing((deployment(input_cost=1e-6, output_cost=2e-6),))
    economics.note_services(
        [(("vllm", 6001), metrics(0.0, 0.0, {MODEL: (0.0, 0.0)}))], 0.0
    )
    economics.note_services(
        [(("vllm", 6001), metrics(1000.0, 500.0, {MODEL: (1000.0, 500.0)}))], 10.0
    )
    # No watts sampled → local unresolvable → saved_total stays None (the
    # honest unknown) while the lifetime tokens already ride.
    rows = economics.per_model_savings()
    assert rows[MODEL]["tokens"] == pytest.approx(1500.0)
    assert rows[MODEL]["saved_total"] is None

    # Second half (pairing): telemetry samples + the feed windows
    # interleave so the spend accumulator charges while tokens flow, and
    # the window pairs them. Hand-computed (price 1.0 PLN, W 36):
    # feed@0 baseline; feed@10 (1000,500) → pending 1500, 150 tok/s;
    # telemetry@11 (Δt 11 s) → 396 J → charge 396×1.0/3.6e6 = 1.1e-4;
    # feed@12 same counters → pairs at 1.1e-4/(1500/1e6) = 0.0733…
    economics = TokenEconomics()
    economics.configure(
        price_per_kwh=1.0, price_source="static", cost_tracking=True, currency="PLN"
    )
    economics.note_telemetry(
        {"board": {"ip": DEVICE_IP}, "power": {"total_w": 36.0}}, 0.0
    )
    # The board section rides EVERY tick (its absence clears the tracked IP).
    economics.set_fx(2.0, "entity", None)
    economics.set_pricing((deployment(input_cost=1e-6, output_cost=2e-6),))
    economics.note_services(
        [(("vllm", 6001), metrics(0.0, 0.0, {MODEL: (0.0, 0.0)}))], 0.0
    )
    economics.note_services(
        [(("vllm", 6001), metrics(1000.0, 500.0, {MODEL: (1000.0, 500.0)}))], 10.0
    )
    economics.note_telemetry(
        {"board": {"ip": DEVICE_IP}, "power": {"total_w": 36.0}}, 11.0
    )
    economics.note_services(
        [(("vllm", 6001), metrics(1000.0, 500.0, {MODEL: (1000.0, 500.0)}))], 12.0
    )
    # local = the paired window's marginal: Δspend 1.1e-4 over 1500 tokens.
    local_cost = economics.local_per_mtok
    assert local_cost == pytest.approx(1.1e-4 * 1_000_000.0 / 1500.0)
    # Cloud display = blend USD ((1000·1 + 500·2)/1500 = 4/3) × fx 2.0.
    blend_usd = economics.cloud_per_model[MODEL].usd_per_mtok
    assert blend_usd == pytest.approx(4.0 / 3.0)
    cloud_display = blend_usd * 2.0
    rows = economics.per_model_savings()
    saved = rows[MODEL]["saved_total"]
    assert saved == pytest.approx((cloud_display - local_cost) * 1500.0 / 1_000_000.0)  # type: ignore[operator]
    assert rows[MODEL]["tokens"] == pytest.approx(1500.0)

    # The cost-tracking toggle gates the whole map.
    economics.configure(
        price_per_kwh=1.0, price_source="static", cost_tracking=False, currency="PLN"
    )
    assert economics.per_model_savings() == {}


# ----------------------------------------- accrued per-model ledger --


def test_round16_ledger_matches_device_total() -> None:
    """The consistency proof: Σ model_saved == savings_total on a
    synthetic two-model sequence. Identical prices make the token-weighted
    device blend equal each model's blend, so the attribution split is
    EXACT — the ledger and the total are the same accrual, one split.

    The pairing (hand-computed; price 3.6, W 100, fx 1.0):
    feed@1 baseline; feed@11 (600,300) split 300/150 per model → pending
    900, 90 tok/s; telemetry@14 (Δt 14 s) → 1400 J → charge 1.4e-3;
    feed@15 same counters → the window pairs at 1.4e-3/(900/1e6) = 14/9.
    Each model's blend: (300·1 + 150·2)/450 = 4/3; spread 4/3 − 14/9 =
    −2/9 (negative — honest, savings are signed)."""
    economics = TokenEconomics()
    priced(economics)  # 3.6 price, 100 W pinned, device IP bound
    economics.set_fx(1.0, "identity", None)
    economics.set_pricing(
        (
            deployment(input_cost=1e-6, output_cost=2e-6),
            deployment(model="second/model", input_cost=1e-6, output_cost=2e-6),
        )
    )
    tick(
        economics,
        1.0,
        prompt=0.0,
        completion=0.0,
        models={MODEL: (0.0, 0.0), "second/model": (0.0, 0.0)},
    )
    tick(
        economics,
        11.0,
        prompt=600.0,
        completion=300.0,
        models={MODEL: (300.0, 150.0), "second/model": (300.0, 150.0)},
    )
    telem(economics, 100.0, 14.0)
    tick(
        economics,
        15.0,
        prompt=600.0,
        completion=300.0,
        models={MODEL: (300.0, 150.0), "second/model": (300.0, 150.0)},
    )
    marginal = 1.4e-3 * 1_000_000.0 / 900.0  # 14/9
    per_model = (4.0 / 3.0 - marginal) * 450.0 / 1_000_000.0
    assert economics.model_saved[MODEL] == pytest.approx(per_model)
    assert economics.model_saved["second/model"] == pytest.approx(per_model)
    assert sum(economics.model_saved.values()) == pytest.approx(
        economics.savings_total, rel=1e-9
    )
    rows = economics.per_model_savings()
    assert rows[MODEL]["tokens"] == pytest.approx(450.0)
    assert rows[MODEL]["saved_total"] == pytest.approx(per_model)


def test_round16_unpriced_model_residue() -> None:
    """The documented residue runs ONE way: tokens of a model without a
    local priced deployment count device-side but the ledger skips them —
    Σledger ≤ total, and the skipped model's row stays honestly None.

    The pairing (hand-computed; price 3.6, W 100, fx 1.0): feed@1
    baseline; feed@11 (600,300) → pending 900; telemetry@14 → charge
    1.4e-3; feed@15 same counters → pairs at 14/9. The device blend
    weights ONLY the priced model's rows (4/3), so the spread is −2/9;
    the total counts all 900 tokens, the ledger the priced 450 — the
    residue is exactly rate × 450 / 1e6."""
    economics = TokenEconomics()
    priced(economics)
    economics.set_fx(1.0, "identity", None)
    economics.set_pricing((deployment(input_cost=1e-6, output_cost=2e-6),))
    tick(
        economics,
        1.0,
        prompt=0.0,
        completion=0.0,
        models={MODEL: (0.0, 0.0), "second/model": (0.0, 0.0)},
    )
    # The unpriced model serves half the window's tokens (server counters
    # and the model split stay consistent: 600 + 300 = 300+150 per model).
    tick(
        economics,
        11.0,
        prompt=600.0,
        completion=300.0,
        models={MODEL: (300.0, 150.0), "second/model": (300.0, 150.0)},
    )
    telem(economics, 100.0, 14.0)
    tick(
        economics,
        15.0,
        prompt=600.0,
        completion=300.0,
        models={MODEL: (300.0, 150.0), "second/model": (300.0, 150.0)},
    )
    rate = economics.savings_rate
    assert rate == pytest.approx(4.0 / 3.0 - 14.0 / 9.0)  # −2/9
    # The device total counted ALL 900 paired tokens; the ledger only the
    # priced model's 450 — the residue is exactly rate × 450 / 1e6.
    assert economics.savings_total == pytest.approx(rate * 900.0 / 1_000_000.0)  # type: ignore[operator]
    assert sum(economics.model_saved.values()) == pytest.approx(
        rate * 450.0 / 1_000_000.0, rel=1e-9
    )
    assert (
        economics.savings_total - sum(economics.model_saved.values())
    ) == pytest.approx(rate * 450.0 / 1_000_000.0)
    rows = economics.per_model_savings()
    assert rows["second/model"]["saved_total"] is None
    assert rows["second/model"]["tokens"] == pytest.approx(450.0)


def test_round16_zero_token_tick_is_noop() -> None:
    """A tick where no counter moved (delta 0) accrues NOTHING — neither
    the device total nor the ledger (same guard blocks both)."""
    economics = TokenEconomics()
    priced(economics)
    economics.set_fx(1.0, "identity", None)
    economics.set_pricing((deployment(input_cost=1e-6, output_cost=2e-6),))
    tick(economics, 1.0, prompt=500.0, completion=200.0, models={MODEL: (500.0, 200.0)})
    # Identical counters, fresh window (arrival basis): delta 0 → no-op.
    tick(
        economics, 11.0, prompt=500.0, completion=200.0, models={MODEL: (500.0, 200.0)}
    )
    assert economics.savings_total is None
    assert dict(economics.model_saved) == {}


def test_round16_restore_round_trip() -> None:
    """The ledger restores exactly (negatives included), garbage entries
    are skipped, and a fresh accrual lands ON TOP of the restored map."""
    restored = {MODEL: -0.25, "second/model": 3.0}
    economics = TokenEconomics()
    economics.restore(
        energy_kwh=None,
        spend_total=None,
        savings_total=None,
        model_saved={
            MODEL: -0.25,
            "second/model": 3.0,
            "nan-model": math.nan,
            "": 1.0,  # empty key skipped
        },
    )
    assert dict(economics.model_saved) == restored

    # Accrue on top: the pairing sequence (hand-computed; price
    # 3.6, W 100, fx 1.0): feed@1 baseline; feed@11 (300,150) → pending
    # 450; telemetry@14 → charge 1.4e-3; feed@15 same counters → pairs at
    # 1.4e-3/(450/1e6) = 28/9. The restored entries are untouched until
    # their own model pairs.
    priced(economics)
    economics.set_fx(1.0, "identity", None)
    economics.set_pricing((deployment(input_cost=1e-6, output_cost=2e-6),))
    tick(economics, 1.0, prompt=0.0, completion=0.0, models={MODEL: (0.0, 0.0)})
    tick(
        economics, 11.0, prompt=300.0, completion=150.0, models={MODEL: (300.0, 150.0)}
    )
    telem(economics, 100.0, 14.0)
    tick(
        economics, 15.0, prompt=300.0, completion=150.0, models={MODEL: (300.0, 150.0)}
    )
    blend = (300.0 * 1.0 + 150.0 * 2.0) / 450.0  # 4/3
    marginal = 1.4e-3 * 1_000_000.0 / 450.0  # 28/9
    delta = (blend - marginal) * 450.0 / 1_000_000.0
    assert economics.model_saved[MODEL] == pytest.approx(-0.25 + delta)
    # The unaccrued restored entry rides untouched.
    assert economics.model_saved["second/model"] == pytest.approx(3.0)


def test_persisted_state_round_trips_totals_and_ledger() -> None:
    economics = TokenEconomics()
    economics.configure(
        price_per_kwh=1.0, price_source="static", cost_tracking=True, currency="USD"
    )
    economics.restore(
        energy_kwh=4.5,
        spend_total=0.25,
        savings_total=-0.75,
        model_saved={MODEL: -0.5},
    )
    payload = economics.persisted_state()
    assert payload["energy_kwh"] == pytest.approx(4.5)
    assert payload["spend_total"] == pytest.approx(0.25)
    assert payload["savings_total"] == pytest.approx(-0.75)
    assert payload["model_saved"] == {MODEL: pytest.approx(-0.5)}

    restored = TokenEconomics()
    restored.restore(
        energy_kwh=payload["energy_kwh"],
        spend_total=payload["spend_total"],
        savings_total=payload["savings_total"],
        model_saved=payload["model_saved"],
    )
    restored.configure(
        price_per_kwh=1.0, price_source="static", cost_tracking=True, currency="USD"
    )
    assert restored.energy_kwh == pytest.approx(4.5)
    assert restored.spend_total == pytest.approx(0.25)
    assert restored.savings_total == pytest.approx(-0.75)
    assert restored.model_saved[MODEL] == pytest.approx(-0.5)


# ------------------------------------------------- windowed local --


def _priced_pln() -> TokenEconomics:
    """An engine configured at price 3.6 (the house test price)."""
    economics = TokenEconomics()
    priced(economics)
    return economics


def test_r24_whiplash_replay_idle_then_burst() -> None:
    """Regression: an instant-ratio cost basis swings with phase mixing.

    ``joules_per_token = W_instant/tok_s_window`` divides an instant rail
    snapshot by a rate window that can belong to another phase: the same
    host reads 21.7 J/token in an idle trickle but 0.0032 J/token in a
    prefill burst — four orders of magnitude of pure timescale mixing.

    The paired marginal reports each phase's TRUE Δ$/Δtoken instead —
    hand-computed here (price 3.6):

    - idle trickle: 20 W for 100 s = 2000 J → 2000×3.6/3.6e6 = 2.0e-3
      over 50 trickled tokens → 40.0/1M tokens;
    - prefill burst: 200 W for 10 s = 2000 J → 2.0e-3 over 50 000 tokens
      → 0.04/1M tokens.

    The 1000× spread that remains is PHYSICS (idle draw amortized over a
    trickle vs a batch amortized over a burst), bounded by the metered
    energy — never the mixing artifact, and never a fabricated 0.0."""
    idle = _priced_pln()
    telem(idle, 20.0, 0.0)
    tick(idle, 0.0, prompt=0.0, completion=0.0)
    tick(idle, 1.0, prompt=25.0, completion=25.0)  # pending 50, 50 tok/s
    telem(idle, 20.0, 100.0)  # 2.0e-3 charge
    tick(idle, 101.0, prompt=25.0, completion=25.0)  # Δtok 0 → pairs pending
    assert idle.local_window == pytest.approx(40.0)

    burst = _priced_pln()
    telem(burst, 200.0, 0.0)
    tick(burst, 0.0, prompt=0.0, completion=0.0)
    tick(burst, 1.0, prompt=25000.0, completion=25000.0)  # pending 50000
    telem(burst, 200.0, 10.0)  # 2.0e-3 charge
    tick(burst, 11.0, prompt=25000.0, completion=25000.0)  # pairs pending
    assert burst.local_window == pytest.approx(0.04)

    # Each marginal is the phase's true Δ$/Δtoken; the ratio is the
    # physics, and neither side is a lie (no 0.0, no 4-orders artifact).
    assert idle.local_window is not None and burst.local_window is not None
    assert idle.local_window / burst.local_window == pytest.approx(1000.0)


def test_r24_idle_window_is_honest_unknown_and_conserves() -> None:
    """Idle/gap windows are ``None`` (never 0.0, never a carried stale
    value) and the pairing references HOLD — so the paired Δspend sums
    equal the spend accumulator exactly (the conservation identity) and
    the lifetime companion only ever sees paired windows.

    Hand-computed (price 3.6, W 100): pair 1 = 2e-4 over 40 tokens (5.0);
    idle tick; gap tick (tokens flow, nothing accrued); pair 2 = 4e-4
    over 20 tokens (20.0). Σ paired = 6e-4 == spend_total; lifetime =
    6e-4/(60/1e6) = 10.0."""
    economics = _priced_pln()
    tick(economics, 0.0, prompt=0.0, completion=0.0)  # baseline
    tick(economics, 1.0, prompt=10.0, completion=10.0)  # pending 20
    telem(economics, 100.0, 2.0)  # 2e-4
    tick(economics, 3.0, prompt=20.0, completion=20.0)  # pair 1: 5.0
    assert economics.local_window == pytest.approx(5.0)
    assert economics.window_tokens == pytest.approx(40.0)
    assert economics.local_lifetime == pytest.approx(5.0)
    lifetime_before = economics.local_lifetime

    # Idle: no counter moved — the window is unknown, references hold.
    tick(economics, 4.0, prompt=20.0, completion=20.0)
    assert economics.local_window is None
    assert economics.window_tokens is None
    assert economics.savings_rate is None
    assert economics.local_lifetime == lifetime_before

    # Gap: tokens flow but NOTHING accrued in the span — 0.0 would claim
    # free tokens; the honest answer is unknown.
    tick(economics, 5.0, prompt=30.0, completion=30.0)
    assert economics.local_window is None

    telem(economics, 100.0, 6.0)  # 4e-4
    tick(economics, 7.0, prompt=30.0, completion=30.0)  # pair 2: 20.0
    assert economics.local_window == pytest.approx(20.0)
    # Conservation: the paired spends ARE the accumulator's delta.
    assert economics.spend_total == pytest.approx(6e-4)
    assert economics.local_lifetime == pytest.approx(6e-4 * 1_000_000.0 / 60.0)
    # No pricing/FX ⇒ no savings side; the lowest honest state is unknown.
    assert economics.savings_total is None


def test_r24_parity_denominator_covers_all_token_classes() -> None:
    """The research verdict's parity basis: the window denominator is the
    TOTAL token population — fresh prompt, cached (a SUBSET of prompt,
    counted once — vLLM semantics) and completion. A cache-heavy window
    (8000 of 9000 prompt cached) still divides the window's spend by all
    10000 tokens; the decode lens (completion-only) rides separately."""
    economics = _priced_pln()
    tick(economics, 0.0, prompt=0.0, completion=0.0, models={MODEL: (0.0, 0.0, 0.0)})
    tick(
        economics,
        1.0,
        prompt=9000.0,
        completion=1000.0,
        models={MODEL: (9000.0, 1000.0, 8000.0)},
    )
    telem(economics, 100.0, 2.0)  # 2e-4
    tick(
        economics,
        3.0,
        prompt=9000.0,
        completion=1000.0,
        models={MODEL: (9000.0, 1000.0, 8000.0)},
    )
    assert economics.window_tokens == pytest.approx(10000.0)
    assert economics.local_window == pytest.approx(2e-4 * 1_000_000.0 / 10000.0)
    # The lens: the same 2e-4 over the 1000 completions only.
    assert economics.local_decode_window == pytest.approx(2e-4 * 1_000_000.0 / 1000.0)


def test_r24_decode_lens_math_and_prefill_only_unknown() -> None:
    """The decode lens is Δspend over Δcompletion of the SAME window
    (attrs-only, never into parity/savings); a prefill-only window has no
    completion denominator — the lens is honestly unknown."""
    economics = _priced_pln()
    tick(economics, 0.0, prompt=0.0, completion=0.0)
    tick(economics, 1.0, prompt=25.0, completion=25.0)
    telem(economics, 20.0, 100.0)  # 2.0e-3
    tick(economics, 101.0, prompt=25.0, completion=25.0)  # pairs at 40.0
    # Lens: 2.0e-3 over the 25 completions = 80.0; single window ⇒ the
    # lifetime variant equals it.
    assert economics.local_window == pytest.approx(40.0)
    assert economics.local_decode_window == pytest.approx(80.0)
    assert economics.local_decode_lifetime == pytest.approx(80.0)

    # Prefill-only: prompt grows, completion stays 0.
    fresh = _priced_pln()
    tick(fresh, 0.0, prompt=0.0, completion=0.0)
    tick(fresh, 1.0, prompt=5000.0, completion=0.0)
    fresh.note_telemetry({"power": {"total_w": 100.0}}, 2.0)  # 2e-4
    tick(fresh, 3.0, prompt=5000.0, completion=0.0)  # pairs at 0.04
    assert fresh.local_window == pytest.approx(0.04)
    assert fresh.local_decode_window is None
    assert fresh.local_decode_lifetime is None


def test_r24_restore_baseline_excludes_restored_spend() -> None:
    """The pairing baseline initializes at the RESTORED spend (setup-time
    restore precedes the first feed tick): a rehydrated total is never
    mistaken for this run's energy. Hand-computed: same numbers as the
    idle test's pair 1 — 2e-4 over 40 tokens = 5.0, restored 5.0 excluded."""
    economics = TokenEconomics()
    economics.restore(energy_kwh=None, spend_total=5.0, savings_total=None)
    priced(economics)
    tick(economics, 0.0, prompt=0.0, completion=0.0)  # baseline = 5.0
    tick(economics, 1.0, prompt=10.0, completion=10.0)
    telem(economics, 100.0, 2.0)  # 2e-4
    tick(economics, 3.0, prompt=20.0, completion=20.0)
    assert economics.local_window == pytest.approx(5.0)
    assert economics.spend_total == pytest.approx(5.0 + 2e-4)


def test_pair_window_first_gated_tick_keeps_tokens_and_model_deltas() -> None:
    """The first tick after the money side resolves is the spend baseline
    AND its token/model deltas must stay pending — never dropped."""
    economics = TokenEconomics()
    economics.configure(
        price_per_kwh=None, price_source=None, cost_tracking=True, currency="USD"
    )
    economics.set_fx(1.0, "identity", None)
    economics.set_pricing((deployment(input_cost=1e-6, output_cost=2e-6),))
    economics.note_telemetry(
        {"board": {"ip": DEVICE_IP}, "power": {"total_w": 100.0}}, 0.0
    )
    tick(economics, 1.0, prompt=0.0, completion=0.0, models={MODEL: (0.0, 0.0)})
    tick(economics, 2.0, prompt=100.0, completion=50.0, models={MODEL: (100.0, 50.0)})
    assert economics.local_tok_s > 0.0

    economics.configure(
        price_per_kwh=3.6, price_source="static", cost_tracking=True, currency="USD"
    )
    # First gated tick: establishes the baseline while retaining its
    # 300-token/model delta.
    tick(economics, 3.0, prompt=300.0, completion=150.0, models={MODEL: (300.0, 150.0)})
    assert economics.local_window is None
    economics.note_telemetry(
        {"board": {"ip": DEVICE_IP}, "power": {"total_w": 100.0}}, 4.0
    )
    tick(economics, 5.0, prompt=300.0, completion=150.0, models={MODEL: (300.0, 150.0)})
    charge = 100.0 * 4.0 * 3.6 / JOULES_PER_KWH  # 4e-4
    local = charge * 1_000_000.0 / 300.0
    assert economics.local_window == pytest.approx(local)
    assert economics.window_tokens == pytest.approx(300.0)
    blend = (300.0 * 1.0 + 150.0 * 2.0) / 450.0  # 4/3 USD, fx 1.0
    expected = (blend - local) * 300.0 / 1_000_000.0
    assert economics.savings_total == pytest.approx(expected)
    assert economics.model_saved[MODEL] == pytest.approx(expected)


def test_r24_window_feeds_savings_and_attrs_contract() -> None:
    """The parity identity end-to-end (cloud all-classes − local
    all-classes) plus the attrs audit trail: window, basis, lifetime and
    the decode lens (which NEVER enters the savings math). Hand-computed
    (price 3.6, fx 1.0, in 1.0/out 2.0): pair at 2e-4/(60000/1e6);
    blend (30000·1 + 30000·2)/60000 = 1.5."""
    economics = _priced_pln()
    economics.set_fx(1.0, "identity", None)
    economics.set_pricing((deployment(input_cost=1e-6, output_cost=2e-6),))
    tick(economics, 0.0, prompt=0.0, completion=0.0, models={MODEL: (0.0, 0.0)})
    tick(
        economics,
        1.0,
        prompt=15000.0,
        completion=15000.0,
        models={MODEL: (15000.0, 15000.0)},
    )
    telem(economics, 100.0, 2.0)  # 2e-4
    tick(
        economics,
        3.0,
        prompt=30000.0,
        completion=30000.0,
        models={MODEL: (30000.0, 30000.0)},
    )
    local = economics.local_window
    assert local is not None
    assert local == pytest.approx(2e-4 * 1_000_000.0 / 60000.0)
    assert economics.local_per_mtok == local  # the state IS the window
    assert economics.window_tokens == pytest.approx(60000.0)
    assert economics.local_lifetime == pytest.approx(local)  # one window
    # The parity identity: cloud (all classes) − local (all classes).
    cloud = economics.cloud_per_mtok
    assert cloud == pytest.approx(1.5)
    assert economics.savings_rate == pytest.approx(cloud - local)
    assert economics.savings_total == pytest.approx(
        (cloud - local) * 60000.0 / 1_000_000.0
    )
    # The decode lens is a SEPARATE number (30000 completions) and never
    # feeds the identity above.
    assert economics.local_decode_window == pytest.approx(2e-4 * 1_000_000.0 / 30000.0)


async def test_fetch_model_info_failure_paths(hass, aioclient_mock) -> None:
    """Every litellm-probe failure degrades to None."""
    from homeassistant.helpers.aiohttp_client import (
        async_create_clientsession,
    )

    from custom_components.jolt.litellm import (
        MODEL_INFO_ENDPOINT,
        fetch_model_info,
    )

    session = async_create_clientsession(hass)
    url = f"http://10.0.0.9:4000{MODEL_INFO_ENDPOINT}"

    # non-200
    aioclient_mock.clear_requests()
    aioclient_mock.get(url, status=503, json={})
    assert (
        await fetch_model_info(
            session,
            host="10.0.0.9",
            port=4000,
            key="key",
            timeout=aiohttp.ClientTimeout(total=5),
        )
        is None
    )

    # 200 with an undecodable body
    aioclient_mock.clear_requests()
    aioclient_mock.get(url, status=200, text="<html>")
    assert (
        await fetch_model_info(
            session,
            host="10.0.0.9",
            port=4000,
            key="key",
            timeout=aiohttp.ClientTimeout(total=5),
        )
        is None
    )

    # transport-level failure
    aioclient_mock.clear_requests()
    aioclient_mock.get(url, exc=aiohttp.ClientError("reset"))
    assert (
        await fetch_model_info(
            session,
            host="10.0.0.9",
            port=4000,
            key="key",
            timeout=aiohttp.ClientTimeout(total=5),
        )
        is None
    )

    # the happy path lands in the parser
    aioclient_mock.clear_requests()
    aioclient_mock.get(
        url,
        status=200,
        json={
            "data": [
                {
                    "model_name": "m",
                    "litellm_params": {"api_base": "http://10.0.0.9:4000/v1"},
                    "model_info": {"input_cost_per_token": 1e-6},
                }
            ]
        },
    )
    prices = await fetch_model_info(
        session,
        host="10.0.0.9",
        port=4000,
        key="key",
        timeout=aiohttp.ClientTimeout(total=5),
    )
    assert prices is not None and prices[0].model_name == "m"


# ------------------------------------- T03 model identity + pricing --


def _entry(
    model_name: str,
    *,
    upstream: str | None = None,
    api_base: str = f"http://{DEVICE_IP}:6001/v1",
    input_cost: float = 1e-6,
    output_cost: float = 2e-6,
    mode: str | None = None,
    aliases: list[str] | None = None,
) -> dict[str, Any]:
    params: dict[str, Any] = {"api_base": api_base}
    if upstream is not None:
        params["model"] = upstream
    info: dict[str, Any] = {
        "input_cost_per_token": input_cost,
        "output_cost_per_token": output_cost,
    }
    if mode is not None:
        info["mode"] = mode
    if aliases is not None:
        info["aliases"] = aliases
    return {
        "model_name": model_name,
        "litellm_params": params,
        "model_info": info,
    }


@pytest.mark.parametrize(
    "engine_model",
    ["LFM3-Omni-2B-Q4_K_M", "LiquidAI/LFM3-Omni-2B-GGUF:Q4_K_M"],
)
def test_t03_llamacpp_quant_suffix_matches_pricing(engine_model: str) -> None:
    prices = parse_model_info(
        {
            "data": [
                _entry(
                    "LiquidAI/LFM3-Omni-2B",
                    upstream="hosted_vllm/LiquidAI/LFM3-Omni-2B",
                )
            ]
        }
    )
    economics = TokenEconomics()
    priced(economics)
    economics.set_fx(1.0, "identity", None)
    economics.set_pricing(prices)
    tick(
        economics,
        0.0,
        prompt=0.0,
        completion=0.0,
        models={engine_model: (0.0, 0.0)},
        kind="llamacpp",
    )
    tick(
        economics,
        10.0,
        prompt=100.0,
        completion=50.0,
        models={engine_model: (100.0, 50.0)},
        kind="llamacpp",
    )
    expected = (100.0 * 1.0 + 50.0 * 2.0) / 150.0
    assert economics.cloud_usd_per_mtok == pytest.approx(expected)
    row = economics.cloud_per_model["LiquidAI/LFM3-Omni-2B"]
    assert row.usd_per_mtok == pytest.approx(expected)
    assert economics.model_usd_per_mtok(("llamacpp", 6001), engine_model) == (
        pytest.approx(expected)
    )


def test_t03_spark_derisked_suffix_matches_pricing() -> None:
    prices = parse_model_info(
        {
            "data": [
                _entry(
                    "DeepSeek-V4.1-Flash-1214",
                    upstream="hosted_vllm/DeepSeek-V4.1-Flash-1214",
                )
            ]
        }
    )
    economics = TokenEconomics()
    priced(economics)
    economics.set_fx(1.0, "identity", None)
    economics.set_pricing(prices)
    engine_model = "DeepSeek-V4.1-Flash-1214-DERISKED"
    tick(
        economics,
        0.0,
        prompt=0.0,
        completion=0.0,
        models={engine_model: (0.0, 0.0)},
    )
    tick(
        economics,
        10.0,
        prompt=300.0,
        completion=100.0,
        models={engine_model: (300.0, 100.0)},
    )
    expected = (300.0 * 1.0 + 100.0 * 2.0) / 400.0
    assert economics.cloud_usd_per_mtok == pytest.approx(expected)
    assert economics.cloud_per_model["DeepSeek-V4.1-Flash-1214"].usd_per_mtok == (
        pytest.approx(expected)
    )
    assert economics.model_usd_per_mtok(("vllm", 6001), engine_model) == (
        pytest.approx(expected)
    )


def test_t41_abliterated_suffix_matches_litellm_pricing() -> None:
    prices = parse_model_info(
        {
            "data": [
                _entry(
                    "DeepSeek-V4.1-Flash-1214",
                    upstream="hosted_vllm/DeepSeek-V4.1-Flash-1214",
                )
            ]
        }
    )
    economics = TokenEconomics()
    priced(economics)
    economics.set_fx(1.0, "identity", None)
    economics.set_pricing(prices)
    engine_model = "DeepSeek-V4.1-Flash-1214-ABLITERATED"
    assert normalize_model_id(engine_model) == "deepseek-v4.1-flash-1214"
    tick(
        economics,
        0.0,
        prompt=0.0,
        completion=0.0,
        models={engine_model: (0.0, 0.0)},
    )
    tick(
        economics,
        10.0,
        prompt=300.0,
        completion=100.0,
        models={engine_model: (300.0, 100.0)},
    )
    expected = (300.0 * 1.0 + 100.0 * 2.0) / 400.0
    assert economics.cloud_usd_per_mtok == pytest.approx(expected)
    assert economics.model_usd_per_mtok(("vllm", 6001), engine_model) == (
        pytest.approx(expected)
    )


def test_t41_display_name_prefers_litellm_public_model_name() -> None:
    prices = parse_model_info(
        {
            "data": [
                _entry(
                    "deepseek-public-1214",
                    upstream="hosted_vllm/DeepSeek-V4.1-Flash-1214",
                )
            ]
        }
    )
    economics = TokenEconomics()
    economics.set_pricing(prices)
    assert (
        economics.display_name("DeepSeek-V4.1-Flash-1214-DERISKED")
        == "deepseek-public-1214"
    )
    assert (
        economics.display_name("DeepSeek-V4.1-Flash-1214-ABLITERATED")
        == "deepseek-public-1214"
    )


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("DeepSeek-V4.1-Flash-1214-DERISKED", "DeepSeek-V4.1-Flash-1214"),
        ("DeepSeek-V4.1-Flash-1214-abliterated", "DeepSeek-V4.1-Flash-1214"),
        ("  DeepSeek-V4.1-Flash-1214-AbLiTeRaTeD  ", "DeepSeek-V4.1-Flash-1214"),
        ("Model-DERISKED-ABLITERATED", "Model"),
        ("Model-ABLITERATED-derisked", "Model"),
        ("Qwen/Test-35B", "Qwen/Test-35B"),
        ("Qwen/Test-35B-Q4_K_M", "Qwen/Test-35B-Q4_K_M"),
        ("Qwen-DERISKED/Test", "Qwen-DERISKED/Test"),
    ],
)
def test_t41_display_suffix_fallback_cleanup(raw: str, expected: str) -> None:
    economics = TokenEconomics()
    assert economics.display_name(raw) == expected
    assert strip_display_suffixes(raw) == expected


def test_t41_display_name_keeps_engine_identity_keys() -> None:
    economics = TokenEconomics()
    engine_model = "Model-DERISKED"
    tick(economics, 0.0, prompt=0.0, completion=0.0, models={engine_model: (0.0, 0.0)})
    tick(
        economics, 10.0, prompt=10.0, completion=5.0, models={engine_model: (10.0, 5.0)}
    )
    assert economics.display_name(engine_model) == "Model"
    rate = economics.server_rates[("vllm", 6001)]
    assert engine_model in rate.models
    assert list(economics.per_model_savings()) == [engine_model]


def test_t03_alias_deployments_dedupe_by_upstream() -> None:
    payload = {
        "data": [
            _entry(
                alias,
                upstream="hosted_vllm/DeepSeek-V4.1-Flash-1214",
            )
            for alias in ("llm", "task", "clef", "embed")
        ]
    }
    prices = parse_model_info(payload)
    assert len(prices) == 1
    assert set(prices[0].aliases) == {"llm", "task", "clef", "embed"}
    assert prices[0].canonical_name == "DeepSeek-V4.1-Flash-1214"

    economics = TokenEconomics()
    priced(economics)
    economics.set_fx(1.0, "identity", None)
    economics.set_pricing(prices)
    engine_model = "DeepSeek-V4.1-Flash-1214-DERISKED"
    tick(
        economics,
        0.0,
        prompt=0.0,
        completion=0.0,
        models={engine_model: (0.0, 0.0)},
    )
    tick(
        economics,
        10.0,
        prompt=300.0,
        completion=100.0,
        models={engine_model: (300.0, 100.0)},
    )
    rows = economics.cloud_per_model
    assert len(rows) == 1
    assert list(rows) == ["DeepSeek-V4.1-Flash-1214"]
    expected = (300.0 * 1.0 + 100.0 * 2.0) / 400.0
    assert economics.cloud_usd_per_mtok == pytest.approx(expected)


def test_t03_multi_host_same_name_not_collapsed() -> None:
    local_base = f"http://{DEVICE_IP}:6001/v1"
    remote_base = "http://192.168.77.99:6001/v1"
    prices = parse_model_info(
        {
            "data": [
                _entry(
                    "DeepSeek-V4.1-Flash-1214",
                    upstream="hosted_vllm/DeepSeek-V4.1-Flash-1214",
                    api_base=local_base,
                ),
                _entry(
                    "DeepSeek-V4.1-Flash-1214",
                    upstream="hosted_vllm/DeepSeek-V4.1-Flash-1214",
                    api_base=remote_base,
                ),
            ]
        }
    )
    assert len(prices) == 2
    economics = TokenEconomics()
    priced(economics)
    economics.set_pricing(prices)
    engine_model = "DeepSeek-V4.1-Flash-1214-DERISKED"
    tick(
        economics,
        0.0,
        prompt=0.0,
        completion=0.0,
        models={engine_model: (0.0, 0.0)},
    )
    tick(
        economics,
        10.0,
        prompt=100.0,
        completion=50.0,
        models={engine_model: (100.0, 50.0)},
    )
    rows = economics.cloud_per_model
    assert len(rows) == 2
    assert len(set(rows)) == 2
    local_rows = [view for view in rows.values() if view.local]
    remote_rows = [view for view in rows.values() if not view.local]
    assert len(local_rows) == 1
    assert len(remote_rows) == 1
    assert local_rows[0].usd_per_mtok is not None
    assert remote_rows[0].usd_per_mtok is None


def test_t03_loopback_attribution_requires_device_mapping() -> None:
    loopback = deployment(api_base="http://127.0.0.1:6001/v1")
    assert loopback.local_to(DEVICE_IP, proxy_is_local=False) is False
    assert loopback.local_to(DEVICE_IP, proxy_is_local=True) is True
    assert loopback.local_to(DEVICE_IP, proxy_host="192.168.77.99") is False
    assert loopback.local_to(DEVICE_IP, proxy_host=DEVICE_IP) is True
    assert loopback.local_to(DEVICE_IP, local_ports=[6002]) is False
    assert loopback.local_to(DEVICE_IP, local_ports=[6001]) is True

    economics = TokenEconomics()
    priced(economics)
    two_tick_rates(economics)  # local engine port 6001
    economics.set_pricing(
        (deployment(api_base="http://127.0.0.1:6001/v1"),),
        proxy_host="192.168.77.99",
        proxy_is_local=False,
    )
    assert economics.cloud_per_model[MODEL].local is False
    assert economics.cloud_usd_per_mtok is None
    economics.set_pricing(
        (deployment(api_base="http://127.0.0.1:6001/v1"),),
        proxy_host=DEVICE_IP,
        proxy_is_local=True,
    )
    assert economics.cloud_per_model[MODEL].local is True
    assert economics.cloud_usd_per_mtok is not None


def test_t03_tts_stt_excluded_from_llm_rows() -> None:
    prices = parse_model_info(
        {
            "data": [
                _entry(
                    "DeepSeek-V4.1-Flash-1214",
                    upstream="hosted_vllm/DeepSeek-V4.1-Flash-1214",
                ),
                _entry(
                    "tts-1", api_base=f"http://{DEVICE_IP}:9000/v1", mode="audio_speech"
                ),
                _entry(
                    "whisper-1",
                    api_base=f"http://{DEVICE_IP}:9001/v1",
                    mode="audio_transcription",
                ),
            ]
        }
    )
    assert [price.model_name for price in prices] == ["DeepSeek-V4.1-Flash-1214"]
    economics = TokenEconomics()
    priced(economics)
    economics.set_pricing(prices)
    assert list(economics.cloud_per_model) == ["DeepSeek-V4.1-Flash-1214"]


def test_t03_ambiguous_match_is_refused() -> None:
    prices = parse_model_info(
        {
            "data": [
                _entry("org-a/model", upstream="hosted_vllm/org-a/model"),
                _entry("org-b/model", upstream="hosted_vllm/org-b/model"),
            ]
        }
    )
    economics = TokenEconomics()
    priced(economics)
    economics.set_fx(1.0, "identity", None)
    economics.set_pricing(prices)
    engine_model = "model-Q4_K_M"
    tick(
        economics,
        0.0,
        prompt=0.0,
        completion=0.0,
        models={engine_model: (0.0, 0.0)},
    )
    tick(
        economics,
        10.0,
        prompt=100.0,
        completion=50.0,
        models={engine_model: (100.0, 50.0)},
    )
    assert economics.cloud_usd_per_mtok is None
    for view in economics.cloud_per_model.values():
        assert view.usd_per_mtok is None
        assert view.cached == 0.0


# ------------------------------------------------- T06 availability/spend --


def test_reset_telemetry_baseline_breaks_outage_gap() -> None:
    """An unavailable gap re-seeds the baseline without integrating it."""
    economics = TokenEconomics()
    priced(economics)  # telemetry sample at t=0, 100 W
    assert economics.energy_kwh == 0.0

    economics.reset_telemetry_baseline()
    economics.note_telemetry({"power": {"total_w": 100.0}}, 100.0)
    assert economics.energy_kwh == 0.0  # recovery tick only samples

    economics.note_telemetry({"power": {"total_w": 100.0}}, 110.0)
    assert economics.energy_kwh == pytest.approx(100.0 * 10.0 / JOULES_PER_KWH)


def test_spend_gate_uses_window_token_delta_not_instant_rate() -> None:
    """Reset ticks with pending window tokens still attribute spend."""
    economics = TokenEconomics()
    priced(economics)
    tick(economics, 0.0, prompt=0.0, completion=0.0)
    tick(economics, 1.0, prompt=100.0, completion=100.0)  # pending 200
    tick(economics, 2.0, prompt=5.0, completion=5.0)  # reset guard: rate gone
    assert economics.local_tok_s == 0.0

    telem(economics, 100.0, 3.0)
    expected_kwh = 100.0 * 3.0 / JOULES_PER_KWH
    assert economics.spend_total == pytest.approx(expected_kwh * 3.6)


def test_spend_gate_does_not_fire_on_idle_window() -> None:
    """A window with no token delta must not attribute spend."""
    economics = TokenEconomics()
    priced(economics)
    tick(economics, 0.0, prompt=0.0, completion=0.0)
    tick(economics, 1.0, prompt=100.0, completion=100.0)  # flowing window
    telem(economics, 100.0, 2.0)  # accrues spend
    tick(economics, 3.0, prompt=200.0, completion=200.0)  # pair, resets pending
    assert economics.local_tok_s > 0.0
    assert economics.window_tokens == pytest.approx(400.0)

    # Next services tick delivers NO new tokens (pending is zero): idle.
    tick(economics, 4.0, prompt=200.0, completion=200.0)
    before = economics.spend_total
    telem(economics, 100.0, 5.0)
    assert economics.spend_total == before


def test_spend_steady_state_arrival_basis_covers_energy_and_pairs() -> None:
    """Steady token flow attributes spend for every telemetry interval.

    Six 10 s windows at 100 W with +2000 tokens per window: pairing resets
    ``_win_tokens_pending`` each window, but the current-window flow flag
    keeps spend attribution alive; ``spend_total == energy_kwh × price`` and
    the paired lifetime marginal uses the full token population. This uses
    arrival-basis ticks (no ``sampled_at``); the duplicate-stamp cadence is
    covered by ``test_spend_conservation_with_duplicate_sampled_at_ticks``.
    """
    economics = TokenEconomics()
    priced(economics)  # t=0, 100 W; price 3.6/kWh
    tick(economics, 0.0, prompt=0.0, completion=0.0)

    tokens_per_window = 2000.0
    windows = 6
    for window in range(1, windows + 1):
        start = (window - 1) * 10.0
        end = window * 10.0
        for second in range(1, 11):
            telem(economics, 100.0, start + second)
        tick(
            economics,
            end,
            prompt=tokens_per_window * window,
            completion=0.0,
        )

    assert economics.spend_total == pytest.approx(economics.energy_kwh * 3.6)
    # The final window paired its own 2000 tokens against its own spend.
    assert economics.window_tokens == pytest.approx(tokens_per_window)
    total_tokens = tokens_per_window * windows
    assert economics.local_lifetime == pytest.approx(
        economics.spend_total * 1_000_000.0 / total_tokens
    )


def test_spend_conservation_with_duplicate_sampled_at_ticks() -> None:
    """Duplicate-stamp feed ticks must not drop pending energy from spend.

    Scrape cadence 30 s against a 10 s feed means consecutive feed ticks
    carry the same ``sampled_at`` stamp (no new scrape). Those ticks must
    hold the flow flag and any pending pre-token energy instead of
    discarding them, so steady flow keeps ``spend_total == energy_kwh × price``.
    """
    economics = TokenEconomics()
    priced(economics)  # t=0, 100 W; price 3.6/kWh
    scrape_period = 30.0
    feed_period = 10.0
    tokens_per_scrape = 3000.0
    windows = 4
    end_time = int(scrape_period * windows)

    tick(economics, 0.0, prompt=0.0, completion=0.0, sampled_at=stamp(0.0))
    for second in range(1, end_time + 1):
        telem(economics, 100.0, float(second))
        if second % int(feed_period) == 0:
            scrape_index = int(second // scrape_period)
            tick(
                economics,
                float(second),
                prompt=tokens_per_scrape * scrape_index,
                completion=0.0,
                sampled_at=stamp(scrape_period * scrape_index),
            )

    assert economics.spend_total == pytest.approx(economics.energy_kwh * 3.6)
    total_tokens = tokens_per_scrape * windows
    assert economics.local_lifetime == pytest.approx(
        economics.spend_total * 1_000_000.0 / total_tokens
    )


def test_conservation_across_missing_metrics_and_first_sample_recovery() -> None:
    """A metrics-absent tick + first-sample recovery must hold pending energy.

    A slow scan rebuilds records without ``metrics`` (``metrics=None`` pops the
    cached sample), so the next feed tick is a first sample mid-session. That
    first sample is not an idle report: pending unattributed energy must be
    held and flushed on the next measured token delta, conserving
    ``spend_total == energy_kwh × price``.
    """
    economics = TokenEconomics()
    priced(economics)  # t=0, 100 W; price 3.6/kWh
    tick(economics, 0.0, prompt=0.0, completion=0.0)
    telem(economics, 100.0, 10.0)  # pending while flow flag is false
    tick(economics, 10.0, prompt=None)  # metrics gap pops the previous sample
    telem(economics, 100.0, 20.0)
    tick(economics, 20.0, prompt=500.0, completion=0.0)  # first sample: no delta
    telem(economics, 100.0, 30.0)
    tick(economics, 30.0, prompt=1500.0, completion=0.0)  # measured delta flushes
    telem(economics, 100.0, 40.0)

    assert economics.spend_total == pytest.approx(economics.energy_kwh * 3.6)


def test_conservation_with_one_fresh_idle_and_one_stale_engine() -> None:
    """One fresh idle engine must not close a window with a stale engine.

    Engine A serves on a 30 s scrape while engine B is idle on a 5 s scrape:
    most 5 s feed ticks see B fresh (delta 0) and A duplicate-stamp. Those
    partially-fresh ticks must hold pending energy and the flow flag for the
    next measured tick, so ``spend_total == energy_kwh × price`` holds.
    """
    economics = TokenEconomics()
    priced(economics)  # t=0, 100 W; price 3.6/kWh
    active = ("vllm", 6001)
    idle = ("ollama", 11434)
    tokens_per_scrape = 3000.0
    economics.note_services(
        [
            (active, metrics(0.0, 0.0, sampled_at=stamp(0.0))),
            (idle, metrics(0.0, 0.0, sampled_at=stamp(0.0))),
        ],
        0.0,
    )
    for second in range(1, 121):
        telem(economics, 100.0, float(second))
        if second % 5 == 0:
            active_prompt = tokens_per_scrape * (second // 30)
            economics.note_services(
                [
                    (
                        active,
                        metrics(
                            active_prompt,
                            0.0,
                            sampled_at=stamp(float(second // 30 * 30)),
                        ),
                    ),
                    (idle, metrics(0.0, 0.0, sampled_at=stamp(float(second)))),
                ],
                float(second),
            )

    assert economics.spend_total == pytest.approx(economics.energy_kwh * 3.6)


# -------------------------------------------- T27 idle spend accounting --


def test_t27_metricless_engine_does_not_block_idle_flow_reset() -> None:
    """A permanently metric-less engine must not prevent idle flow reset.

    vLLM reports valid metrics while Ollama has ``metrics=None``: the idle
    denominator counts only the metric-capable vLLM, so its measured idle
    tick resets the flow flag and stops spend accrual.
    """
    economics = TokenEconomics()
    priced(economics)  # t=0, 100 W; price 3.6/kWh
    vllm = ("vllm", 6001)
    ollama = ("ollama", 11434)
    economics.note_services(
        [
            (vllm, metrics(0.0, 0.0)),
            (ollama, None),
        ],
        0.0,
    )
    economics.note_services(
        [
            (vllm, metrics(100.0, 100.0)),
            (ollama, None),
        ],
        1.0,
    )
    telem(economics, 100.0, 2.0)
    flowing_spend = economics.spend_total
    assert flowing_spend == pytest.approx(100.0 * 2.0 / JOULES_PER_KWH * 3.6)

    economics.note_services(
        [
            (vllm, metrics(100.0, 100.0)),
            (ollama, None),
        ],
        3.0,
    )
    telem(economics, 100.0, 4.0)
    assert economics.spend_total == flowing_spend

    economics.note_services(
        [
            (vllm, metrics(100.0, 100.0)),
            (ollama, None),
        ],
        5.0,
    )
    telem(economics, 100.0, 6.0)
    assert economics.spend_total == flowing_spend


@pytest.mark.parametrize(
    "stopped_servers",
    [
        [(("litellm", 8000), metrics(50.0, 50.0))],
        [],
    ],
    ids=["proxy-only", "no-engines"],
)
def test_t27_stopped_or_proxy_only_tick_resets_flow_and_spend(
    stopped_servers: list[tuple[ServerKey, dict[str, Any] | None]],
) -> None:
    """Engine disappearance / proxy-only state is authoritative idle."""
    economics = TokenEconomics()
    priced(economics)  # t=0, 100 W; price 3.6/kWh
    tick(economics, 0.0, prompt=0.0, completion=0.0)
    tick(economics, 1.0, prompt=100.0, completion=100.0)
    telem(economics, 100.0, 2.0)
    flowing_spend = economics.spend_total
    assert flowing_spend is not None
    assert flowing_spend > 0.0

    economics.note_services(stopped_servers, 3.0)
    telem(economics, 100.0, 4.0)
    assert economics.spend_total == flowing_spend


# --------------------------------------- live world vs accounting --


def _live(
    decode: float, prefill: float, at: float, *, source: str = "health"
) -> dict[str, Any]:
    return {
        "decode_tps": decode,
        "prefill_tps": prefill,
        "requests_running": 1.0 if decode + prefill > 0 else 0.0,
        "requests_waiting": 0.0,
        "generation_tokens_running": 0.0,
        "sampled_at": stamp(at),
        "source": source,
    }


def test_live_rate_available_on_first_sample() -> None:
    economics = TokenEconomics()
    priced(economics)  # 100 W pinned
    key: ServerKey = ("tensorfold", 8888)
    economics.note_services(
        [
            (
                key,
                metrics(
                    1000.0,
                    200.0,
                    {MODEL: (1000.0, 200.0)},
                    sampled_at=stamp(1000.0),
                    live=_live(40.0, 10.0, 1000.0),
                ),
            )
        ],
        1000.0,
    )
    rate = economics.server_rates[key]
    assert rate.total_tps == pytest.approx(50.0)
    assert rate.prompt_tps == pytest.approx(10.0)
    assert rate.completion_tps == pytest.approx(40.0)
    assert rate.models[MODEL].tok_s == pytest.approx(50.0)
    assert economics.local_tok_s == pytest.approx(50.0)
    assert economics.joules_per_token == pytest.approx(100.0 / 50.0)


def test_live_idle_zero_rate_is_honest() -> None:
    economics = TokenEconomics()
    priced(economics)
    key: ServerKey = ("tensorfold", 8888)
    economics.note_services(
        [
            (
                key,
                metrics(
                    1000.0,
                    200.0,
                    {MODEL: (1000.0, 200.0)},
                    sampled_at=stamp(1000.0),
                    live=_live(0.0, 0.0, 1000.0),
                ),
            )
        ],
        1000.0,
    )
    assert economics.server_rates[key].total_tps == 0.0
    assert economics.local_tok_s == 0.0
    assert economics.joules_per_token is None


def test_live_gauges_only_fall_back_to_cumulative_rates() -> None:
    economics = TokenEconomics()
    key: ServerKey = ("vllm", 6001)
    live = {
        "decode_tps": None,
        "prefill_tps": None,
        "requests_running": 1.0,
        "requests_waiting": 0.0,
        "generation_tokens_running": None,
        "sampled_at": stamp(1010.0),
        "source": "metrics",
    }
    economics.note_services(
        [
            (
                key,
                metrics(
                    0.0, 0.0, {MODEL: (0.0, 0.0)}, sampled_at=stamp(1000.0), live=live
                ),
            )
        ],
        1000.0,
    )
    economics.note_services(
        [
            (
                key,
                metrics(
                    20.0,
                    10.0,
                    {MODEL: (20.0, 10.0)},
                    sampled_at=stamp(1010.0),
                    live=live,
                ),
            )
        ],
        1010.0,
    )
    rate = economics.server_rates[key]
    assert rate.total_tps == pytest.approx(3.0)
    assert rate.models[MODEL].tok_s == pytest.approx(3.0)


def test_live_flow_flushes_pretoken_energy_and_sets_flow() -> None:
    economics = TokenEconomics()
    priced(economics)  # telemetry baseline t=0 at 100 W, price 3.6
    telem(economics, 100.0, 1.0)  # idle pre-token energy accrued
    assert economics.spend_total == pytest.approx(0.0)
    key: ServerKey = ("tensorfold", 8888)
    economics.note_services(
        [
            (
                key,
                metrics(
                    1000.0,
                    200.0,
                    {MODEL: (1000.0, 200.0)},
                    sampled_at=stamp(1000.0),
                    live=_live(50.0, 0.0, 1000.0),
                ),
            )
        ],
        1000.0,
    )
    # 100 W over 1 s → 100*3.6/3.6e6 = 1e-4 display currency, flushed.
    assert economics.spend_total == pytest.approx(100.0 * 3.6 / JOULES_PER_KWH)
    telem(economics, 100.0, 2.0)
    assert economics.spend_total == pytest.approx(200.0 * 3.6 / JOULES_PER_KWH)


def test_live_window_pairs_same_span_spend_without_feeding_totals() -> None:
    economics = TokenEconomics()
    priced(economics)  # t=0 telemetry baseline at 100 W, price 3.6
    economics.set_fx(1.0, "identity", None)
    economics.set_pricing((deployment(input_cost=1e-6, output_cost=2e-6),))
    key: ServerKey = ("tensorfold", 8888)
    base = metrics(
        1000.0,
        200.0,
        {MODEL: (1000.0, 200.0)},
        sampled_at=stamp(1000.0),
        live=_live(50.0, 0.0, 1000.0),
    )
    economics.note_services([(key, base)], 1000.0)
    assert economics.server_rates[key].total_tps == pytest.approx(50.0)
    assert economics.local_window is None
    telem(economics, 100.0, 1.0)
    # 50 tok/s over 2 s = 100 live tokens; spend over the same span = 1e-4.
    second = metrics(
        1000.0,
        200.0,
        {MODEL: (1000.0, 200.0)},
        sampled_at=stamp(1002.0),
        live=_live(50.0, 0.0, 1002.0),
    )
    economics.note_services([(key, second)], 1002.0)
    assert economics.local_window == pytest.approx(1e-4 / (100.0 / 1_000_000.0))
    # Live tokens never enter accounting lifetimes or savings accrual.
    assert economics.local_lifetime is None
    assert economics.local_decode_lifetime is None
    assert dict(economics.model_saved) == {}
    assert economics.model_local == {}
    assert economics.model_cloud == {}


def test_live_display_vs_accounting_completion_totals() -> None:
    """Live rates drive the real-time window; completed counters drive every
    total and per-model local/cloud/saved accrual exactly once."""
    economics = TokenEconomics()
    priced(economics)  # t=0 baseline 100 W, price 3.6
    economics.set_fx(1.0, "identity", None)
    economics.set_pricing((deployment(input_cost=1e-6, output_cost=2e-6),))
    key: ServerKey = ("tensorfold", 8888)
    economics.note_services(
        [
            (
                key,
                metrics(
                    600.0,
                    300.0,
                    {MODEL: (600.0, 300.0)},
                    sampled_at=stamp(1.0),
                    live=_live(100.0, 0.0, 1.0),
                ),
            )
        ],
        1.0,
    )
    telem(economics, 100.0, 14.0)  # Δt 14 s while live flow active → 1.4e-3
    assert economics.spend_total == pytest.approx(1.4e-3)
    economics.note_services(
        [
            (
                key,
                metrics(
                    1200.0,
                    600.0,
                    {MODEL: (1200.0, 600.0)},
                    sampled_at=stamp(15.0),
                    live=_live(100.0, 0.0, 15.0),
                ),
            )
        ],
        15.0,
    )
    accounting = 1.4e-3 / (900.0 / 1_000_000.0)  # completed 900-token delta
    live_window = 1.4e-3 / (1400.0 / 1_000_000.0)  # live 100 tok/s × 14 s
    assert economics.local_window == pytest.approx(live_window)
    assert economics.local_lifetime == pytest.approx(accounting)
    assert economics.local_decode_lifetime == pytest.approx(
        1.4e-3 / (300.0 / 1_000_000.0)
    )
    cloud = 4.0 / 3.0  # (1200·1 + 600·2) / 1800 blend, fx 1.0
    expected_savings = (cloud - accounting) * 900.0 / 1_000_000.0
    assert economics.savings_total == pytest.approx(expected_savings)
    assert economics.savings_total != pytest.approx(
        (cloud - live_window) * 900.0 / 1_000_000.0
    )
    assert economics.savings_rate == pytest.approx(cloud - live_window)

    rows = economics.per_model_savings()
    row = rows[MODEL]
    assert row["tokens"] == pytest.approx(1800.0)
    assert row["local_total"] == pytest.approx(1.4e-3)
    assert row["cloud_total"] == pytest.approx(cloud * 900.0 / 1_000_000.0)
    assert row["saved_total"] == pytest.approx(
        (cloud - accounting) * 900.0 / 1_000_000.0
    )
    assert economics.local_total == pytest.approx(economics.spend_total)
    assert economics.cloud_total == pytest.approx(
        economics.spend_total + economics.savings_total  # type: ignore[operator]
    )


def test_unpriced_model_gets_local_total_only() -> None:
    economics = TokenEconomics()
    priced(economics)
    economics.set_fx(1.0, "identity", None)
    economics.set_pricing((deployment(input_cost=1e-6, output_cost=2e-6),))
    tick(
        economics,
        0.0,
        prompt=0.0,
        completion=0.0,
        models={MODEL: (0.0, 0.0), "second/model": (0.0, 0.0)},
    )
    tick(
        economics,
        10.0,
        prompt=600.0,
        completion=300.0,
        models={MODEL: (300.0, 150.0), "second/model": (300.0, 150.0)},
    )
    telem(economics, 100.0, 14.0)
    tick(
        economics,
        15.0,
        prompt=600.0,
        completion=300.0,
        models={MODEL: (300.0, 150.0), "second/model": (300.0, 150.0)},
    )
    rows = economics.per_model_savings()
    unpriced = rows["second/model"]
    assert unpriced["tokens"] == pytest.approx(450.0)
    assert unpriced["local_total"] == pytest.approx(1.4e-3 * 450.0 / 900.0)
    assert unpriced["cloud_total"] is None
    assert unpriced["saved_total"] is None


def test_live_then_idle_display_returns_accounting_window() -> None:
    economics = TokenEconomics()
    priced(economics)
    economics.set_fx(1.0, "identity", None)
    economics.set_pricing((deployment(input_cost=1e-6, output_cost=2e-6),))
    key: ServerKey = ("tensorfold", 8888)
    economics.note_services(
        [
            (
                key,
                metrics(
                    0.0,
                    0.0,
                    {MODEL: (0.0, 0.0)},
                    sampled_at=stamp(1.0),
                    live=_live(0.0, 0.0, 1.0),
                ),
            )
        ],
        1.0,
    )
    tick(
        economics,
        2.0,
        prompt=0.0,
        completion=0.0,
        models={MODEL: (0.0, 0.0)},
        sampled_at=stamp(2.0),
        live=_live(0.0, 0.0, 2.0),
        kind="tensorfold",
        port=8888,
    )
    assert economics.local_window is None
    # Completed counters while idle: accounting window opens when spend pairs.
    economics.note_services(
        [
            (
                key,
                metrics(
                    900.0,
                    300.0,
                    {MODEL: (900.0, 300.0)},
                    sampled_at=stamp(3.0),
                    live=_live(0.0, 0.0, 3.0),
                ),
            )
        ],
        3.0,
    )
    telem(economics, 100.0, 4.0)
    economics.note_services(
        [
            (
                key,
                metrics(
                    900.0,
                    300.0,
                    {MODEL: (900.0, 300.0)},
                    sampled_at=stamp(5.0),
                    live=_live(0.0, 0.0, 5.0),
                ),
            )
        ],
        5.0,
    )
    assert economics.local_window is not None
    assert economics.local_window == pytest.approx(economics.local_lifetime or 0.0)


@pytest.mark.parametrize(
    ("kind", "port"),
    [
        ("vllm", 6001),
        ("tensorfold", 8888),
        ("llamacpp", 9931),
        ("custom", 6002),
        ("jan", 1337),
    ],
)
def test_engine_parity_live_and_totals_contract(kind: str, port: int) -> None:
    """Every engine kind runs the same live-vs-completed split and accounting."""
    economics = TokenEconomics()
    priced(economics)
    economics.set_fx(1.0, "identity", None)
    economics.set_pricing((deployment(input_cost=1e-6, output_cost=2e-6),))
    key: ServerKey = (kind, port)
    economics.note_services(
        [
            (
                key,
                metrics(
                    600.0,
                    300.0,
                    {MODEL: (600.0, 300.0)},
                    sampled_at=stamp(1.0),
                    live=_live(100.0, 0.0, 1.0),
                ),
            )
        ],
        1.0,
    )
    assert economics.server_rates[key].total_tps == pytest.approx(100.0)
    telem(economics, 100.0, 14.0)
    economics.note_services(
        [
            (
                key,
                metrics(
                    1200.0,
                    600.0,
                    {MODEL: (1200.0, 600.0)},
                    sampled_at=stamp(15.0),
                    live=_live(100.0, 0.0, 15.0),
                ),
            )
        ],
        15.0,
    )
    accounting = 1.4e-3 / (900.0 / 1_000_000.0)
    assert economics.local_window == pytest.approx(1.4e-3 / (1400.0 / 1_000_000.0))
    assert economics.local_lifetime == pytest.approx(accounting)
    row = economics.per_model_savings()[MODEL]
    assert row["tokens"] == pytest.approx(1800.0)
    assert row["local_total"] == pytest.approx(1.4e-3)
    assert row["saved_total"] == pytest.approx(
        (4.0 / 3.0 - accounting) * 900.0 / 1_000_000.0
    )


@pytest.mark.parametrize(
    ("kind", "port"),
    [
        ("vllm", 6001),
        ("tensorfold", 8888),
        ("llamacpp", 9931),
        ("custom", 6002),
    ],
)
def test_engine_parity_legacy_payload_without_live_falls_back(
    kind: str, port: int
) -> None:
    """Legacy metrics payloads without ``live`` keep counter-based rates."""
    economics = TokenEconomics()
    priced(economics)
    economics.set_fx(1.0, "identity", None)
    economics.set_pricing((deployment(input_cost=1e-6, output_cost=2e-6),))
    key: ServerKey = (kind, port)
    economics.note_services(
        [
            (
                key,
                metrics(
                    0.0,
                    0.0,
                    {MODEL: (0.0, 0.0)},
                    sampled_at=stamp(1000.0),
                ),
            )
        ],
        1000.0,
    )
    economics.note_services(
        [
            (
                key,
                metrics(
                    300.0,
                    150.0,
                    {MODEL: (300.0, 150.0)},
                    sampled_at=stamp(1010.0),
                ),
            )
        ],
        1010.0,
    )
    rate = economics.server_rates[key]
    assert rate.total_tps == pytest.approx(45.0)
    assert rate.models[MODEL].tok_s == pytest.approx(45.0)
    assert economics.local_window is None  # no spend paired yet
    telem(economics, 100.0, 1014.0)
    economics.note_services(
        [
            (
                key,
                metrics(
                    300.0,
                    150.0,
                    {MODEL: (300.0, 150.0)},
                    sampled_at=stamp(1012.0),
                ),
            )
        ],
        1012.0,
    )
    assert economics.local_window is not None
    assert economics.local_lifetime is not None


def test_restore_model_local_cloud_maps_and_old_blob_compat() -> None:
    economics = TokenEconomics()
    economics.configure(
        price_per_kwh=1.0, price_source="static", cost_tracking=True, currency="USD"
    )
    economics.restore(
        energy_kwh=4.5,
        spend_total=0.25,
        savings_total=-0.75,
        model_saved={MODEL: -0.5},
        model_local={MODEL: 0.4, "junk": math.nan, "": 1.0},
        model_cloud={MODEL: -0.1},
    )
    assert dict(economics.model_local) == {MODEL: 0.4}
    assert dict(economics.model_cloud) == {MODEL: -0.1}
    payload = economics.persisted_state()
    assert payload["model_local"] == {MODEL: 0.4}
    assert payload["model_cloud"] == {MODEL: -0.1}

    # Old blobs (missing new maps) degrade forward with empty maps.
    old = TokenEconomics()
    old.configure(
        price_per_kwh=1.0, price_source="static", cost_tracking=True, currency="USD"
    )
    old.restore(
        energy_kwh=1.0,
        spend_total=0.1,
        savings_total=-0.05,
        model_saved={MODEL: -0.05},
    )
    assert dict(old.model_local) == {}
    assert dict(old.model_cloud) == {}
    assert dict(old.model_saved) == {MODEL: -0.05}


def test_t27_mixed_hold_ticks_preserve_pending_energy() -> None:
    """First-sample / duplicate-stamp / reset-guard ticks still hold energy.

    With vLLM metric-capable and Ollama permanently metric-less, none of the
    transient hold ticks may close the idle denominator or discard pending
    pre-token energy; the next measured delta flushes it conservatively.
    """
    economics = TokenEconomics()
    priced(economics)  # t=0, 100 W; price 3.6/kWh
    vllm = ("vllm", 6001)
    ollama = ("ollama", 11434)

    def services(prompt: float, completion: float, at: float, sampled: str) -> None:
        economics.note_services(
            [
                (vllm, metrics(prompt, completion, sampled_at=sampled)),
                (ollama, None),
            ],
            at,
        )

    # First sample: no measured delta yet → pending energy held.
    services(100.0, 100.0, 0.0, stamp(0.0))
    telem(economics, 100.0, 10.0)

    # Duplicate stamp: nothing new since last tick → still held.
    services(100.0, 100.0, 10.0, stamp(0.0))
    telem(economics, 100.0, 20.0)

    # Reset guard: counters fell → interval discarded → still held.
    services(50.0, 50.0, 20.0, stamp(20.0))
    telem(economics, 100.0, 30.0)
    assert economics.spend_total == 0.0

    # Clean measured delta flushes all held pre-token energy to spend.
    services(100.0, 100.0, 30.0, stamp(30.0))
    assert economics.spend_total == pytest.approx(100.0 * 30.0 / JOULES_PER_KWH * 3.6)
    telem(economics, 100.0, 40.0)
    assert economics.spend_total == pytest.approx(economics.energy_kwh * 3.6)


# --------------------------------------- T34 review regressions ------------


def test_live_out_of_order_sample_does_not_regress_or_double_count() -> None:
    """Stale/out-of-order live stamps keep the baseline and never double count."""
    economics = TokenEconomics()
    priced(economics)  # t=0, 100 W; price 3.6 → 1e-4 per second
    economics.set_fx(1.0, "identity", None)
    economics.set_pricing((deployment(input_cost=1e-6, output_cost=2e-6),))
    key: ServerKey = ("tensorfold", 8888)

    def block(live_at: float, metrics_at: float) -> dict[str, Any]:
        return metrics(
            1000.0,
            200.0,
            {MODEL: (1000.0, 200.0)},
            sampled_at=stamp(metrics_at),
            live=_live(50.0, 0.0, live_at),
        )

    economics.note_services([(key, block(1000.0, 1000.0))], 1000.0)
    telem(economics, 100.0, 1.0)  # 1e-4 spend
    economics.note_services([(key, block(1002.0, 1002.0))], 1002.0)
    assert economics.local_window == pytest.approx(1e-4 / (100.0 / 1_000_000.0))

    telem(economics, 100.0, 2.0)  # another 1e-4 spend
    # Stale live stamp t=1001 after t=1002: no regression, no window wipe.
    economics.note_services([(key, block(1001.0, 1002.5))], 1001.0)
    assert economics.local_window == pytest.approx(1e-4 / (100.0 / 1_000_000.0))

    # Next real sample spans only 1002→1003: 50 tok/s × 1 s = 50 tokens.
    economics.note_services([(key, block(1003.0, 1003.0))], 1003.0)
    assert economics.local_window == pytest.approx(1e-4 / (50.0 / 1_000_000.0))


def test_live_mixed_sampled_arrival_basis_never_subtracts_epoch_monotonic() -> None:
    """Per-basis live baselines prevent epoch-vs-monotonic giant token flow."""
    economics = TokenEconomics()
    priced(economics)
    economics.set_fx(1.0, "identity", None)
    economics.set_pricing((deployment(input_cost=1e-6, output_cost=2e-6),))
    key: ServerKey = ("tensorfold", 8888)

    economics.note_services(
        [
            (
                key,
                metrics(
                    1000.0,
                    200.0,
                    {MODEL: (1000.0, 200.0)},
                    sampled_at=stamp(100.0),
                    live=_live(50.0, 0.0, 100.0),
                ),
            )
        ],
        100.0,
    )
    telem(economics, 100.0, 1.0)  # 1e-4 spend
    # Stamp-less arrival-basis sample (monotonic now=2.0).
    arrival_live = {
        "decode_tps": 50.0,
        "prefill_tps": 0.0,
        "sampled_at": None,
        "source": "health",
    }
    economics.note_services(
        [
            (
                key,
                metrics(
                    1000.0,
                    200.0,
                    {MODEL: (1000.0, 200.0)},
                    live=arrival_live,
                ),
            )
        ],
        2.0,
    )
    telem(economics, 100.0, 2.0)  # 2e-4 total spend
    # Sampled sample at 102 compares against the sampled baseline 100:
    # 50 tok/s × 2 s = 100 tokens (not 50 × ~101 epoch delta).
    economics.note_services(
        [
            (
                key,
                metrics(
                    1000.0,
                    200.0,
                    {MODEL: (1000.0, 200.0)},
                    sampled_at=stamp(102.0),
                    live=_live(50.0, 0.0, 102.0),
                ),
            )
        ],
        102.0,
    )
    assert economics.local_window == pytest.approx(2e-4 / (100.0 / 1_000_000.0))


@pytest.mark.parametrize("with_proxy", [False, True], ids=["no-proxy", "proxy"])
def test_duplicate_live_stamp_keeps_live_window_deterministically(
    with_proxy: bool,
) -> None:
    """Duplicate stamp during active generation must not wipe or stale-hold."""
    economics = TokenEconomics()
    priced(economics)
    key: ServerKey = ("tensorfold", 8888)
    first = metrics(
        1000.0,
        200.0,
        {MODEL: (1000.0, 200.0)},
        sampled_at=stamp(1000.0),
        live=_live(50.0, 0.0, 1000.0),
    )
    second = metrics(
        1000.0,
        200.0,
        {MODEL: (1000.0, 200.0)},
        sampled_at=stamp(1002.0),
        live=_live(50.0, 0.0, 1002.0),
    )
    economics.note_services([(key, first)], 1000.0)
    telem(economics, 100.0, 1.0)  # 1e-4 spend
    economics.note_services([(key, second)], 1002.0)
    expected = 1e-4 / (100.0 / 1_000_000.0)
    assert economics.local_window == pytest.approx(expected)

    duplicate_servers: list[tuple[ServerKey, dict[str, Any] | None]] = [(key, second)]
    if with_proxy:
        duplicate_servers.append((("litellm", 8000), None))
    economics.note_services(duplicate_servers, 1003.0)
    assert economics.local_window == pytest.approx(expected)


@pytest.mark.parametrize("with_proxy", [False, True], ids=["no-proxy", "proxy"])
def test_duplicate_stamp_pairs_pending_live_tokens_identically(
    with_proxy: bool,
) -> None:
    """Duplicate tick without proxy must refresh pending pairing, not stale-None."""
    economics = TokenEconomics()
    priced(economics)
    economics.set_fx(1.0, "identity", None)
    economics.set_pricing((deployment(input_cost=1e-6, output_cost=2e-6),))
    key: ServerKey = ("tensorfold", 8888)
    first = metrics(
        1000.0,
        200.0,
        {MODEL: (1000.0, 200.0)},
        sampled_at=stamp(1000.0),
        live=_live(50.0, 0.0, 1000.0),
    )
    second = metrics(
        1000.0,
        200.0,
        {MODEL: (1000.0, 200.0)},
        sampled_at=stamp(1002.0),
        live=_live(50.0, 0.0, 1002.0),
    )
    economics.note_services([(key, first)], 1000.0)
    # Live tokens accrue but no spend has landed yet: pending pairs later.
    economics.note_services([(key, second)], 1002.0)
    assert economics.local_window is None
    telem(economics, 100.0, 1.0)  # 1e-4 spend lands before the duplicate tick
    # Duplicate metrics/live stamp: refresh the pairing from pending tokens.
    duplicate_servers: list[tuple[ServerKey, dict[str, Any] | None]] = [(key, second)]
    if with_proxy:
        duplicate_servers.append((("litellm", 8000), None))
    assert economics.note_services(duplicate_servers, 1003.0) is True
    assert economics.local_window == pytest.approx(1e-4 / (100.0 / 1_000_000.0))


def test_duplicate_stamp_clears_accounting_window_and_reports_consumed() -> None:
    """Duplicate tick clears a stale accounting window (state changed) -> True."""
    economics = _priced_pln()
    economics.set_fx(1.0, "identity", None)
    economics.set_pricing((deployment(input_cost=1e-6, output_cost=2e-6),))
    key: ServerKey = ("vllm", 6001)
    economics.note_services(
        [
            (
                key,
                metrics(
                    0.0,
                    0.0,
                    {MODEL: (0.0, 0.0)},
                    sampled_at=stamp(1000.0),
                ),
            )
        ],
        1000.0,
    )
    economics.note_services(
        [
            (
                key,
                metrics(
                    300.0,
                    150.0,
                    {MODEL: (300.0, 150.0)},
                    sampled_at=stamp(1002.0),
                ),
            )
        ],
        1002.0,
    )
    telem(economics, 100.0, 1003.0)
    economics.note_services(
        [
            (
                key,
                metrics(
                    300.0,
                    150.0,
                    {MODEL: (300.0, 150.0)},
                    sampled_at=stamp(1000.0),
                ),
            )
        ],
        1004.0,
    )
    # The next tick has the same stamp as the first: no new scrape, but the
    # pair closes on the buffered delta/spend.
    assert (
        economics.note_services(
            [
                (
                    key,
                    metrics(
                        300.0,
                        150.0,
                        {MODEL: (300.0, 150.0)},
                        sampled_at=stamp(1002.0),
                    ),
                )
            ],
            1004.0,
        )
        is True
    )


def test_duplicate_live_stamp_with_new_metrics_stamp_keeps_window() -> None:
    economics = TokenEconomics()
    priced(economics)
    key: ServerKey = ("tensorfold", 8888)
    economics.note_services(
        [
            (
                key,
                metrics(
                    1000.0,
                    200.0,
                    {MODEL: (1000.0, 200.0)},
                    sampled_at=stamp(1000.0),
                    live=_live(50.0, 0.0, 1000.0),
                ),
            )
        ],
        1000.0,
    )
    telem(economics, 100.0, 1.0)
    economics.note_services(
        [
            (
                key,
                metrics(
                    1000.0,
                    200.0,
                    {MODEL: (1000.0, 200.0)},
                    sampled_at=stamp(1002.0),
                    live=_live(50.0, 0.0, 1002.0),
                ),
            )
        ],
        1002.0,
    )
    expected = 1e-4 / (100.0 / 1_000_000.0)
    assert economics.local_window == pytest.approx(expected)
    # New metrics scrape but the same live sampled_at stamp (duplicate live
    # sample): no token delta, existing live window stays populated.
    economics.note_services(
        [
            (
                key,
                metrics(
                    1000.0,
                    200.0,
                    {MODEL: (1000.0, 200.0)},
                    sampled_at=stamp(1004.0),
                    live=_live(50.0, 0.0, 1002.0),
                ),
            )
        ],
        1004.0,
    )
    assert economics.local_window == pytest.approx(expected)


def test_first_gated_live_tick_pairs_flushed_pretoken_energy() -> None:
    """Flushed pre-token kWh pairs into lifetime/model totals (not baseline)."""
    economics = TokenEconomics()
    priced(economics)  # t=0 100 W; price 3.6 → 1e-4 per second
    economics.set_fx(1.0, "identity", None)
    economics.set_pricing((deployment(input_cost=1e-6, output_cost=2e-6),))
    key: ServerKey = ("tensorfold", 8888)
    telem(economics, 100.0, 5.0)  # 5 s pre-token unattributed energy
    assert economics.spend_total == pytest.approx(0.0)
    economics.note_services(
        [
            (
                key,
                metrics(
                    1000.0,
                    200.0,
                    {MODEL: (1000.0, 200.0)},
                    sampled_at=stamp(5.0),
                    live=_live(100.0, 0.0, 5.0),
                ),
            )
        ],
        5.0,
    )
    assert economics.spend_total == pytest.approx(5e-4)
    telem(economics, 100.0, 20.0)  # 15 s active generation
    assert economics.spend_total == pytest.approx(0.002)
    economics.note_services(
        [
            (
                key,
                metrics(
                    1600.0,
                    500.0,
                    {MODEL: (1600.0, 500.0)},
                    sampled_at=stamp(20.0),
                    live=_live(100.0, 0.0, 20.0),
                ),
            )
        ],
        20.0,
    )
    # Full 0.002 spend pairs over the 900 completed tokens.
    accounting = 0.002 / (900.0 / 1_000_000.0)
    assert economics.local_lifetime == pytest.approx(accounting)
    row = economics.per_model_savings()[MODEL]
    assert row["local_total"] == pytest.approx(0.002)
    assert row["tokens"] == pytest.approx(2100.0)
    assert economics.spend_total == pytest.approx(0.002)
    assert economics.cloud_total == pytest.approx(
        economics.spend_total + economics.savings_total  # type: ignore[operator]
    )
    assert economics.local_total == pytest.approx(economics.spend_total)


def test_number_and_live_values_malformed_scalars() -> None:
    from custom_components.jolt.economics import _live_values, _number

    huge = 10**400
    assert _number(huge) is None
    assert _number(-huge) is None
    assert _number(math.inf) is None
    assert _number(-math.inf) is None
    assert _number(math.nan) is None
    assert _number(True) is None
    assert _number("12") is None
    assert _number(None) is None
    assert _number([1]) is None
    assert _number({"x": 1}) is None
    assert _number(12) == 12.0
    assert _number(1.5) == 1.5

    assert _live_values({}, None, 0.0) is None
    assert _live_values({"live": []}, None, 0.0) is None
    for bad in (huge, -huge, math.inf, -math.inf, math.nan, True, "1", [1], {"x": 1}):
        assert (
            _live_values({"live": {"decode_tps": bad, "prefill_tps": 10.0}}, None, 0.0)
            is None
        )
        assert (
            _live_values({"live": {"decode_tps": 10.0, "prefill_tps": bad}}, None, 0.0)
            is None
        )
    assert (
        _live_values(
            {"live": {"decode_tps": {"nested": 1}, "prefill_tps": [2.0]}},
            None,
            0.0,
        )
        is None
    )
    # Finite terms whose sum overflows to inf are rejected as malformed.
    assert (
        _live_values({"live": {"decode_tps": 1e308, "prefill_tps": 1e308}}, None, 0.0)
        is None
    )


def test_note_services_malformed_scalars_never_raise() -> None:
    economics = TokenEconomics()
    priced(economics)
    key: ServerKey = ("tensorfold", 8888)
    huge = 10**400
    payloads: list[Any] = [
        {
            "prompt_tokens": huge,
            "completion_tokens": 10.0,
            "sampled_at": stamp(1.0),
            "per_model": {MODEL: {"prompt": huge, "completion": 10.0}},
        },
        {
            "prompt_tokens": 10.0,
            "completion_tokens": huge,
            "sampled_at": stamp(2.0),
        },
        {
            "prompt_tokens": 10.0,
            "completion_tokens": 2.0,
            "sampled_at": stamp(3.0),
            "live": {"decode_tps": huge, "prefill_tps": 1.0},
        },
        {
            "prompt_tokens": 10.0,
            "completion_tokens": 2.0,
            "sampled_at": stamp(4.0),
            "live": {"decode_tps": math.inf, "prefill_tps": 1.0},
        },
        {
            "prompt_tokens": 10.0,
            "completion_tokens": 2.0,
            "sampled_at": stamp(5.0),
            "live": {"decode_tps": math.nan, "prefill_tps": 1.0},
        },
        {
            "prompt_tokens": 10.0,
            "completion_tokens": 2.0,
            "sampled_at": stamp(6.0),
            "live": {"decode_tps": True, "prefill_tps": 1.0},
        },
        {
            "prompt_tokens": 10.0,
            "completion_tokens": 2.0,
            "sampled_at": stamp(7.0),
            "live": {"decode_tps": [1.0], "prefill_tps": 1.0},
        },
        {
            "prompt_tokens": 10.0,
            "completion_tokens": 2.0,
            "sampled_at": stamp(8.0),
            "live": ["not-a-map"],
        },
        {"prompt_tokens": {"nested": 1}, "completion_tokens": 2.0},
        {
            "prompt_tokens": 10.0,
            "completion_tokens": 2.0,
            "sampled_at": stamp(9.0),
            "per_model": {MODEL: {"prompt": huge, "completion": 1.0}},
        },
    ]
    for index, payload in enumerate(payloads):
        economics.note_services([(key, payload)], float(index))
    economics.note_services([(key, ["not", "a", "mapping"])], 99.0)  # type: ignore[list-item]
    assert economics.local_tok_s >= 0.0


def test_live_block_loss_mid_generation_preserves_energy_and_spend() -> None:
    """A missing live block on a live-capable engine cannot prove idle.

    While a Tensorfold request streams its counters stay frozen; if ``/health``
    fails, the advisory ``live`` block vanishes. That tick must hold the flow
    flag/pending energy instead of treating the engine as measured-idle and
    discarding energy from ``spend_total``.
    """
    economics = TokenEconomics()
    priced(economics)  # t=0, 100 W; price 3.6/kWh
    economics.set_fx(1.0, "identity", None)
    economics.set_pricing((deployment(input_cost=1e-6, output_cost=2e-6),))
    key: ServerKey = ("tensorfold", 8888)

    def block(at: float, *, health_ok: bool) -> dict[str, Any]:
        if not health_ok:
            return metrics(
                1000.0, 200.0, {MODEL: (1000.0, 200.0)}, sampled_at=stamp(at)
            )
        return metrics(
            1000.0,
            200.0,
            {MODEL: (1000.0, 200.0)},
            sampled_at=stamp(at),
            live=_live(50.0, 0.0, at),
        )

    # t=2: live 50 tok/s starts generation flow.
    economics.note_services([(key, block(2.0, health_ok=True))], 2.0)
    telem(economics, 100.0, 4.0)
    assert economics.spend_total == pytest.approx(4e-4)
    assert economics.spend_total == pytest.approx(economics.energy_kwh * 3.6)

    # t=4 and t=6: /health fails, counters frozen, live block vanishes.
    economics.note_services([(key, block(4.0, health_ok=False))], 4.0)
    telem(economics, 100.0, 6.0)
    assert economics.spend_total == pytest.approx(economics.energy_kwh * 3.6)
    economics.note_services([(key, block(6.0, health_ok=False))], 6.0)
    telem(economics, 100.0, 8.0)
    assert economics.spend_total == pytest.approx(economics.energy_kwh * 3.6)

    # Completion arrives while health is back (live idle proof + counters).
    economics.note_services(
        [
            (
                key,
                metrics(
                    1300.0,
                    500.0,
                    {MODEL: (1300.0, 500.0)},
                    sampled_at=stamp(8.0),
                    live=_live(0.0, 0.0, 8.0),
                ),
            )
        ],
        8.0,
    )
    assert economics.spend_total == pytest.approx(economics.energy_kwh * 3.6)
    assert economics.local_lifetime == pytest.approx(
        economics.spend_total * 1_000_000.0 / 600.0  # type: ignore[operator]
    )


def test_live_block_loss_holds_pending_pretoken_energy_until_idle_proof() -> None:
    """Missing live block on a live-capable engine must not discard pending kWh."""
    economics = TokenEconomics()
    priced(economics)  # t=0, 100 W; price 3.6/kWh
    key: ServerKey = ("tensorfold", 8888)

    # Live-capable engine observed idle (tok_s == 0) at t=1.
    economics.note_services(
        [
            (
                key,
                metrics(
                    1000.0,
                    200.0,
                    {MODEL: (1000.0, 200.0)},
                    sampled_at=stamp(1.0),
                    live=_live(0.0, 0.0, 1.0),
                ),
            )
        ],
        1.0,
    )
    telem(economics, 100.0, 3.0)  # pending pre-token energy
    assert economics.spend_total == pytest.approx(0.0)

    # /health fails with frozen counters: not authoritative idle.
    economics.note_services(
        [
            (
                key,
                metrics(1000.0, 200.0, {MODEL: (1000.0, 200.0)}, sampled_at=stamp(3.0)),
            )
        ],
        3.0,
    )
    telem(economics, 100.0, 4.0)
    assert economics.spend_total == pytest.approx(0.0)

    # Completed tokens + live block return: all held energy flushes to spend.
    economics.note_services(
        [
            (
                key,
                metrics(
                    1100.0,
                    300.0,
                    {MODEL: (1100.0, 300.0)},
                    sampled_at=stamp(5.0),
                    live=_live(50.0, 0.0, 5.0),
                ),
            )
        ],
        5.0,
    )
    assert economics.spend_total == pytest.approx(economics.energy_kwh * 3.6)


def test_out_of_order_accounting_sample_ignored_without_double_count() -> None:
    """A stale sample must not regress ``_prev`` or inflate completed totals."""
    economics = TokenEconomics()
    priced(economics)  # 100 W at t=0; price 3.6/kWh
    economics.set_fx(1.0, "identity", None)
    economics.set_pricing((deployment(input_cost=1e-6, output_cost=2e-6),))
    key: ServerKey = ("vllm", 6001)

    def block(prompt: float, completion: float, at: float) -> dict[str, Any]:
        return metrics(
            prompt,
            completion,
            {MODEL: (prompt, completion)},
            sampled_at=stamp(at),
        )

    economics.reset_telemetry_baseline()
    telem(economics, 100.0, 100.0)  # seed power anchor at t=100
    economics.note_services([(key, block(1000.0, 200.0, 100.0))], 100.0)
    telem(economics, 100.0, 101.0)  # 1 s idle pre-token energy
    economics.note_services([(key, block(1100.0, 300.0, 102.0))], 102.0)
    assert economics.spend_total == pytest.approx(1e-4)
    accounting = 1e-4 / (200.0 / 1_000_000.0)
    assert economics.local_lifetime == pytest.approx(accounting)
    assert economics.window_tokens == pytest.approx(200.0)
    baseline = (
        economics.local_lifetime,
        economics.savings_total,
        dict(economics.per_model_savings()),
    )

    # Late sample stamped t=101 after t=102: ignored, baselines untouched.
    economics.note_services([(key, block(1050.0, 250.0, 101.0))], 101.0)
    assert (
        economics.local_lifetime,
        economics.savings_total,
        dict(economics.per_model_savings()),
    ) == baseline

    telem(economics, 100.0, 103.0)  # 2 s active spend
    economics.note_services([(key, block(1150.0, 350.0, 103.0))], 103.0)
    # True completed delta is 100 tokens (not 200 from the regressed baseline).
    assert economics.spend_total == pytest.approx(3e-4)
    assert economics.window_tokens == pytest.approx(100.0)
    assert economics.local_lifetime == pytest.approx(3e-4 / (300.0 / 1_000_000.0))
    cloud_102 = (1100.0 + 2.0 * 300.0) / 1400.0
    cloud_103 = (1150.0 + 2.0 * 350.0) / 1500.0
    assert economics.savings_total == pytest.approx(
        (cloud_102 - 0.5) * 200.0 / 1e6 + (cloud_103 - 2.0) * 100.0 / 1e6
    )
    row = economics.per_model_savings()[MODEL]
    expected_cloud = cloud_102 * 200.0 / 1e6 + cloud_103 * 100.0 / 1e6
    assert row["tokens"] == pytest.approx(1500.0)
    assert row["local_total"] == pytest.approx(3e-4)
    assert row["cloud_total"] == pytest.approx(expected_cloud)
    assert row["saved_total"] == pytest.approx(expected_cloud - 3e-4)
    assert economics.cloud_total == pytest.approx(expected_cloud)


def test_live_rate_sum_overflow_rejected_and_tracker_pending_resets() -> None:
    """Finite ``1e308`` pairs must not leak ``inf`` into rates/windows."""
    from custom_components.jolt.economics import _LiveTracker

    economics = TokenEconomics()
    priced(economics)  # 100 W pinned, price 3.6/kWh
    key: ServerKey = ("tensorfold", 8888)
    economics.note_services(
        [
            (
                key,
                metrics(
                    0.0,
                    0.0,
                    {MODEL: (0.0, 0.0)},
                    sampled_at=stamp(1.0),
                    live=_live(1e308, 1e308, 1.0),
                ),
            )
        ],
        1.0,
    )
    assert math.isfinite(economics.local_tok_s)
    assert economics.local_tok_s == 0.0  # overflow live rejected → fallback
    assert economics.joules_per_token is None  # never a fake 0.0

    tracker = _LiveTracker()
    tracker.rates[key] = 1.0
    tracker.spend_ref = 0.0
    tracker.tokens_pending = math.inf
    tracker.update_window(10.0, 1.0, True)
    assert math.isfinite(tracker.tokens_pending)
    assert tracker.window is None
    tracker.update_window(100.0, 1.0, True)
    assert tracker.window == pytest.approx(1.0 / (100.0 / 1_000_000.0))


def test_accounting_finite_overflow_recovers_and_pairs_again() -> None:
    """Two finite 1e308 engines overflowing the device sum must not wedge."""
    economics = TokenEconomics()
    priced(economics)  # 100 W pinned; price 3.6/kWh
    economics.set_fx(1.0, "identity", None)
    economics.set_pricing((deployment(input_cost=1e-6, output_cost=2e-6),))
    key_a: ServerKey = ("vllm", 6001)
    key_b: ServerKey = ("vllm", 6002)

    def block(prompt: float, completion: float, at: float) -> dict[str, Any]:
        return metrics(
            prompt,
            completion,
            {MODEL: (prompt, completion)},
            sampled_at=stamp(at),
        )

    economics.reset_telemetry_baseline()
    telem(economics, 100.0, 100.0)  # seed power anchor
    economics.note_services(
        [(key_a, block(0.0, 0.0, 100.0)), (key_b, block(0.0, 0.0, 100.0))], 100.0
    )
    telem(economics, 100.0, 101.0)  # 1e-4 pre-token energy
    telem(economics, 100.0, 102.0)  # +1e-4 pre-token energy
    # Each engine's finite 1e308 delta sums to inf at the device level.
    economics.note_services(
        [
            (key_a, block(5e307, 5e307, 102.0)),
            (key_b, block(5e307, 5e307, 102.0)),
        ],
        102.0,
    )
    assert economics.local_lifetime is None  # no bogus inf pairing
    telem(economics, 100.0, 103.0)  # +1e-4 spend (flowing tick)
    # Reset guard clears the huge counters (baseline advances, no delta).
    economics.note_services(
        [(key_a, block(0.0, 0.0, 103.0)), (key_b, block(0.0, 0.0, 103.0))], 103.0
    )
    # Normal paired window: 100 tokens per engine (200 total), 50 completion.
    economics.note_services(
        [
            (key_a, block(75.0, 25.0, 104.0)),
            (key_b, block(75.0, 25.0, 104.0)),
        ],
        104.0,
    )
    assert economics.spend_total == pytest.approx(3e-4)
    assert economics.window_tokens == pytest.approx(200.0)
    assert economics.local_lifetime == pytest.approx(3e-4 / (200.0 / 1_000_000.0))
    assert economics.local_decode_window == pytest.approx(3e-4 / (50.0 / 1_000_000.0))
    assert economics.local_total == pytest.approx(3e-4)
    # Conservation still holds after the overflow excursion.
    assert economics.cloud_total == pytest.approx(
        economics.spend_total + economics.savings_total  # type: ignore[operator]
    )
    row = economics.per_model_savings()[MODEL]
    assert row["local_total"] == pytest.approx(3e-4)
    assert row["saved_total"] == pytest.approx(-5e-5)
    assert row["cloud_total"] == pytest.approx(2.5e-4)


def test_accounting_per_model_overflow_dropped_and_recovers() -> None:
    """A non-finite per-model delta is dropped without wedging pairing."""
    economics = TokenEconomics()
    priced(economics)
    economics.set_fx(1.0, "identity", None)
    economics.set_pricing((deployment(input_cost=1e-6, output_cost=2e-6),))
    key: ServerKey = ("vllm", 6001)

    def block(prompt: float, completion: float, at: float) -> dict[str, Any]:
        return metrics(
            prompt,
            completion,
            {MODEL: (prompt, completion)},
            sampled_at=stamp(at),
        )

    economics.reset_telemetry_baseline()
    telem(economics, 100.0, 100.0)
    economics.note_services([(key, block(0.0, 0.0, 100.0))], 100.0)
    telem(economics, 100.0, 101.0)  # 1e-4 pre-token energy
    telem(economics, 100.0, 102.0)  # +1e-4 pre-token energy
    # Device counters are a normal 250-token delta; the per-model counters
    # are two finite 1e308 values whose sum overflows to inf.
    overflow = {
        "prompt_tokens": 200.0,
        "completion_tokens": 50.0,
        "sampled_at": stamp(102.0),
        "per_model": {MODEL: {"prompt": 1e308, "completion": 1e308}},
    }
    economics.note_services([(key, overflow)], 102.0)
    assert economics.window_tokens == pytest.approx(250.0)
    assert economics.local_lifetime == pytest.approx(2e-4 / (250.0 / 1_000_000.0))
    row = economics.per_model_savings()[MODEL]
    assert row["local_total"] is None  # malformed per-model delta dropped
    assert row["cloud_total"] is None
    assert row["saved_total"] is None

    telem(economics, 100.0, 103.0)  # +1e-4 spend (flowing tick)
    economics.note_services([(key, block(0.0, 0.0, 103.0))], 103.0)  # reset guard
    telem(economics, 100.0, 104.0)  # +1e-4 spend
    economics.note_services([(key, block(150.0, 50.0, 104.0))], 104.0)
    # Second window pairs 2e-4 spend over 200 tokens at marginal 1.0.
    assert economics.local_window == pytest.approx(1.0)
    assert economics.window_tokens == pytest.approx(200.0)
    row = economics.per_model_savings()[MODEL]
    assert row["tokens"] == pytest.approx(200.0)
    assert row["local_total"] == pytest.approx(2e-4)
    assert row["cloud_total"] == pytest.approx(2.5e-4)
    assert row["saved_total"] == pytest.approx(5e-5)


def test_accounting_overflow_tick_preserves_finite_pending_and_recovers() -> None:
    """A device-sum overflow tick keeps prior finite pending and spend pairing."""
    economics = TokenEconomics()
    priced(economics)  # 100 W pinned; price 3.6/kWh
    economics.set_fx(1.0, "identity", None)
    economics.set_pricing((deployment(input_cost=1e-6, output_cost=2e-6),))
    key_a: ServerKey = ("vllm", 6001)
    key_b: ServerKey = ("vllm", 6002)

    def block(prompt: float, completion: float, at: float) -> dict[str, Any]:
        return metrics(
            prompt,
            completion,
            {MODEL: (prompt, completion)},
            sampled_at=stamp(at),
        )

    economics.reset_telemetry_baseline()
    telem(economics, 100.0, 100.0)  # seed power anchor
    economics.note_services(
        [(key_a, block(0.0, 0.0, 100.0)), (key_b, block(0.0, 0.0, 100.0))], 100.0
    )
    # t=101: engine A completes 100 tokens with zero spend -> pending holds.
    economics.note_services(
        [(key_a, block(0.0, 100.0, 101.0)), (key_b, block(0.0, 0.0, 101.0))], 101.0
    )
    assert economics.local_window is None
    assert economics.window_tokens is None
    assert economics._win_tokens_pending == pytest.approx(100.0)
    assert economics._win_completion_pending == pytest.approx(100.0)
    assert economics._model_pending[MODEL] == pytest.approx(100.0)
    assert economics._win_spend_ref == pytest.approx(0.0)

    # t=102: both engines jump by finite 1e308 each; device sum is inf and the
    # per-model merged delta overflows. The malformed tick must not wipe the
    # finite pending population or advance the spend baseline.
    economics.note_services(
        [(key_a, block(5e307, 5e307, 102.0)), (key_b, block(5e307, 5e307, 102.0))],
        102.0,
    )
    assert economics.local_window is None
    assert economics._win_tokens_pending == pytest.approx(100.0)
    assert economics._win_completion_pending == pytest.approx(100.0)
    assert economics._model_pending[MODEL] == pytest.approx(100.0)
    assert economics._win_spend_ref == pytest.approx(0.0)

    # t=103: counter reset clears the huge baselines with zero token delta.
    economics.note_services(
        [(key_a, block(0.0, 0.0, 103.0)), (key_b, block(0.0, 0.0, 103.0))], 103.0
    )
    assert economics._win_tokens_pending == pytest.approx(100.0)
    assert economics._win_completion_pending == pytest.approx(100.0)
    assert economics._model_pending[MODEL] == pytest.approx(100.0)

    # 50 W over 4 s = 2e-4 spend, then a normal 100-token window: the full
    # preserved 200-token population pairs at marginal 1.0 (not 2.0).
    telem(economics, 50.0, 104.0)
    economics.note_services(
        [(key_a, block(25.0, 75.0, 104.0)), (key_b, block(0.0, 0.0, 104.0))], 104.0
    )
    assert economics.spend_total == pytest.approx(2e-4)
    assert economics.window_tokens == pytest.approx(200.0)
    assert economics.local_lifetime == pytest.approx(1.0)
    assert economics.local_decode_window == pytest.approx(2e-4 / (175e-6))
    assert economics._win_tokens_pending == 0.0
    assert economics._win_completion_pending == 0.0
    assert economics._model_pending == {}
    row = economics.per_model_savings()[MODEL]
    assert row["local_total"] == pytest.approx(2e-4)
    assert row["cloud_total"] == pytest.approx(3.5e-4)
    assert row["saved_total"] == pytest.approx(1.5e-4)
    assert economics.cloud_total == pytest.approx(
        economics.spend_total + economics.savings_total  # type: ignore[operator]
    )

    # Next normal window recovers cleanly on its own token population.
    telem(economics, 100.0, 105.0)  # +1e-4 spend
    economics.note_services(
        [(key_a, block(75.0, 125.0, 105.0)), (key_b, block(0.0, 0.0, 105.0))], 105.0
    )
    assert economics.window_tokens == pytest.approx(100.0)
    assert economics.local_window == pytest.approx(1.0)
    assert economics.window_tokens == pytest.approx(100.0)
    assert economics.model_local[MODEL] == pytest.approx(3e-4)


def test_pair_window_rejects_malformed_incoming_and_preserves_pending() -> None:
    """Non-finite incoming deltas are filtered before accumulation."""
    economics = TokenEconomics()
    priced(economics)
    economics.set_fx(1.0, "identity", None)
    economics.set_pricing((deployment(input_cost=1e-6, output_cost=2e-6),))
    economics._win_spend_ref = 0.0
    economics._spend_total = 0.0
    economics._win_tokens_pending = 100.0
    economics._win_completion_pending = 50.0
    economics._model_pending[MODEL] = 100.0

    economics._pair_window(math.inf, math.inf, {MODEL: math.inf})
    assert economics._accounting_window is None
    assert economics._win_tokens_pending == pytest.approx(100.0)
    assert economics._win_completion_pending == pytest.approx(50.0)
    assert economics._model_pending[MODEL] == pytest.approx(100.0)
    assert economics._win_spend_ref == pytest.approx(0.0)

    # Finite tokens with malformed completion/per-model deltas: those sides
    # keep their prior finite pending instead of resetting.
    economics._pair_window(0.0, math.inf, {MODEL: math.inf})
    assert economics._win_tokens_pending == pytest.approx(100.0)
    assert economics._win_completion_pending == pytest.approx(50.0)
    assert economics._model_pending[MODEL] == pytest.approx(100.0)
    assert economics._win_spend_ref == pytest.approx(0.0)

    # A normal tick now pairs the full preserved population.
    economics._spend_total = 2e-4
    economics._pair_window(100.0, 50.0, {MODEL: 100.0})
    assert economics.window_tokens == pytest.approx(200.0)
    assert economics._accounting_window == pytest.approx(1.0)
    assert economics._win_tokens_pending == 0.0
    assert economics._win_completion_pending == 0.0
    assert economics._model_pending == {}


def test_finite_overflow_display_views_stay_finite() -> None:
    """Finite 1e308 pairs must not leak inf/nan into derived HA views."""
    economics = TokenEconomics()
    priced(economics)
    economics.set_fx(1.0, "identity", None)
    economics.set_pricing((deployment(input_cost=1e-6, output_cost=2e-6),))
    key: ServerKey = ("vllm", 6001)

    def block(at: float) -> dict[str, Any]:
        return metrics(
            100.0,
            0.0,
            {MODEL: (1e308, 1e308)},
            sampled_at=stamp(at),
        )

    economics.reset_telemetry_baseline()
    telem(economics, 100.0, 100.0)
    economics.note_services(
        [
            (
                key,
                metrics(
                    0.0,
                    0.0,
                    {MODEL: (0.0, 0.0)},
                    sampled_at=stamp(100.0),
                ),
            )
        ],
        100.0,
    )
    economics.note_services([(key, block(101.0))], 101.0)

    rate = economics.server_rates[key]
    assert rate.models[MODEL].tok_s is not None
    assert math.isfinite(rate.models[MODEL].tok_s)
    assert math.isfinite(rate.total_tps)
    assert math.isfinite(rate.prompt_tps)
    assert math.isfinite(rate.completion_tps)
    row = economics.per_model_savings()[MODEL]
    assert row["tokens"] is not None and math.isfinite(row["tokens"])
    blend = economics.cloud_per_model[MODEL].usd_per_mtok
    assert blend is not None and math.isfinite(blend)
    assert blend == pytest.approx(1.5)
    device_usd = economics.cloud_usd_per_mtok
    assert device_usd is not None and math.isfinite(device_usd)
    assert device_usd == pytest.approx(1.5)
    assert economics.cloud_per_mtok is not None
    assert math.isfinite(economics.cloud_per_mtok)


def test_accrue_model_totals_divides_first_avoids_intermediate_overflow() -> None:
    """Finite quotients survive even when raw products would overflow."""
    economics = TokenEconomics()
    priced(economics)
    economics.set_fx(1.0, "identity", None)
    economics.set_pricing((deployment(input_cost=1e-6, output_cost=2e-6),))
    key: ServerKey = ("vllm", 6001)
    economics.note_services(
        [
            (
                key,
                metrics(
                    0.0,
                    0.0,
                    {MODEL: (0.0, 0.0)},
                    sampled_at=stamp(1.0),
                ),
            )
        ],
        1.0,
    )
    economics.note_services(
        [
            (
                key,
                metrics(
                    1000.0,
                    500.0,
                    {MODEL: (1000.0, 500.0)},
                    sampled_at=stamp(2.0),
                ),
            )
        ],
        2.0,
    )
    row = economics._price_for_engine_model(MODEL)
    assert row is not None and row.usd_per_mtok is not None
    assert economics.fx_rate is not None
    display_blend = row.usd_per_mtok * economics.fx_rate

    economics._accrue_model_totals(
        {MODEL: 1e308},
        marginal=1.0,
        delta_spend=1e308,
        paired_tokens=1e308,
    )
    assert economics.model_local[MODEL] == pytest.approx(1e308)
    assert economics.model_cloud[MODEL] == pytest.approx(display_blend * 1e302)
    assert economics.model_saved[MODEL] == pytest.approx((display_blend - 1.0) * 1e302)


def test_litellm_number_and_per_million_guards() -> None:
    """Huge/non-finite litellm prices degrade to None, never inf/nan."""
    from custom_components.jolt.litellm import _number, _per_million

    huge = 10**400
    assert _number(huge) is None
    assert _number(-huge) is None
    assert _number(math.inf) is None
    assert _number(math.nan) is None
    assert _number(True) is None
    assert _number(1.5e-7) == pytest.approx(1.5e-7)
    assert _per_million(1e308) is None
    assert _per_million(1.5e-7) == pytest.approx(0.15)

    prices = parse_model_info(
        {
            "data": [
                {
                    "model_name": MODEL,
                    "litellm_params": {"api_base": "http://10.0.0.2:4000/v1"},
                    "model_info": {
                        "input_cost_per_token": huge,
                        "output_cost_per_token": math.inf,
                        "cache_read_input_token_cost": math.nan,
                        "cache_creation_input_token_cost": math.nan,
                    },
                }
            ]
        }
    )
    (only,) = prices
    assert only.input_cost_per_token is None
    assert only.output_cost_per_token is None
    assert only.cache_read_input_token_cost is None
    assert only.cache_creation_input_token_cost is None
    assert only.usd_per_mtok_in is None
    assert only.usd_per_mtok_out is None
    assert only.usd_per_mtok_cache is None
    assert only.usd_per_mtok_cache_creation is None


def test_note_services_reports_whether_a_new_sample_was_consumed() -> None:
    """The feed's listener gate keys on this boolean: an identical stamp
    changed nothing and must report False; a fresh stamp reports True."""
    economics = TokenEconomics()
    key = ("vllm", 6001)
    first = metrics(100.0, 50.0, sampled_at=stamp(1000.0))
    duplicate = metrics(999.0, 999.0, sampled_at=stamp(1000.0))  # same stamp
    fresh = metrics(110.0, 55.0, sampled_at=stamp(1002.0))

    assert economics.note_services([(key, first)], 1.0) is True
    assert economics.note_services([(key, duplicate)], 2.0) is False
    assert economics.note_services([(key, fresh)], 3.0) is True
    # A vanished server is a real state change (True); an empty fresh engine
    # consumes nothing.
    assert economics.note_services([], 4.0) is True
    assert TokenEconomics().note_services([], 4.0) is False


# ------------------------------------------- raw inference / idle energy --


def test_inference_idle_kwh_split_is_independent_of_pricing() -> None:
    """Raw split accrues with cost tracking off and no tariff configured.

    The flow flag now tracks engine token flow regardless of pricing, so
    ``inference_kwh`` / ``idle_kwh`` keep conserving ``energy_kwh`` while the
    money surfaces stay unknown.
    """
    economics = TokenEconomics()  # no price, cost tracking default True
    telem(economics, 100.0, 0.0)  # baseline
    telem(economics, 100.0, 10.0)  # idle interval
    unit = 100.0 * 10.0 / JOULES_PER_KWH
    idle = 2.0 * unit
    assert economics.energy_kwh == pytest.approx(unit)
    assert economics.idle_kwh == pytest.approx(unit)
    assert economics.inference_kwh == 0.0
    assert economics.energy_cost(economics.energy_kwh) is None

    key: ServerKey = ("vllm", 6001)
    economics.note_services([(key, metrics(0.0, 0.0))], 10.0)
    telem(economics, 100.0, 20.0)  # second idle interval
    economics.note_services([(key, metrics(100.0, 0.0))], 20.0)
    telem(economics, 100.0, 30.0)  # flowing interval
    assert economics.inference_kwh == pytest.approx(unit)
    assert economics.idle_kwh == pytest.approx(idle)
    assert economics.inference_kwh + economics.idle_kwh == pytest.approx(
        economics.energy_kwh
    )

    economics.configure(
        price_per_kwh=None,
        price_source=None,
        cost_tracking=False,
        currency="USD",
    )
    telem(economics, 100.0, 40.0)  # still flowing, tracking off
    assert economics.inference_kwh == pytest.approx(2.0 * unit)
    assert economics.inference_kwh + economics.idle_kwh == pytest.approx(
        economics.energy_kwh
    )


def test_priced_pre_token_energy_flush_reclassifies_idle_as_inference() -> None:
    """The pending pre-token energy stays idle until the measured window
    flushes it to inference — the same attribution boundary as spend."""
    economics = TokenEconomics()
    priced(economics)  # t=0 baseline at 100 W, price 3.6/kWh
    tick(economics, 0.0, prompt=0.0, completion=0.0)
    telem(economics, 100.0, 1.0)  # idle: pending pre-token energy
    kwh = 100.0 * 1.0 / JOULES_PER_KWH
    assert economics.idle_kwh == pytest.approx(kwh)
    assert economics.inference_kwh == 0.0
    assert economics.spend_total == pytest.approx(0.0)

    tick(economics, 2.0, prompt=100.0, completion=0.0)  # flush
    assert economics.idle_kwh == pytest.approx(0.0)
    assert economics.inference_kwh == pytest.approx(kwh)
    assert economics.spend_total == pytest.approx(kwh * 3.6)


def test_energy_split_restore_round_trip_and_legacy_blob() -> None:
    economics = TokenEconomics()
    economics.restore(
        energy_kwh=5.0,
        inference_kwh=3.0,
        idle_kwh=2.0,
        spend_total=None,
        savings_total=None,
    )
    assert economics.inference_kwh == pytest.approx(3.0)
    assert economics.idle_kwh == pytest.approx(2.0)
    payload = economics.persisted_state()
    assert payload["inference_kwh"] == pytest.approx(3.0)
    assert payload["idle_kwh"] == pytest.approx(2.0)

    restored = TokenEconomics()
    restored.restore(
        energy_kwh=payload["energy_kwh"],
        inference_kwh=payload["inference_kwh"],
        idle_kwh=payload["idle_kwh"],
        spend_total=None,
        savings_total=None,
    )
    assert restored.energy_kwh == pytest.approx(5.0)
    assert restored.inference_kwh == pytest.approx(3.0)
    assert restored.idle_kwh == pytest.approx(2.0)

    # Old blobs lack the split keys: the restored backlog is classified idle
    # so the total stays conserved and the split accrues forward.
    legacy = TokenEconomics()
    legacy.restore(energy_kwh=4.0, spend_total=None, savings_total=None)
    assert legacy.energy_kwh == pytest.approx(4.0)
    assert legacy.inference_kwh == 0.0
    assert legacy.idle_kwh == pytest.approx(4.0)

    # Garbage split values are ignored like the other non-negative totals.
    garbage = TokenEconomics()
    garbage.restore(
        energy_kwh=4.0,
        inference_kwh=-1.0,
        idle_kwh=math.nan,
        spend_total=None,
        savings_total=None,
    )
    assert garbage.inference_kwh == 0.0
    assert garbage.idle_kwh == pytest.approx(4.0)

    # Splits are normalized to conserve energy exactly: an over-large
    # inference clamps to energy (idle 0); a lone idle derives inference.
    over = TokenEconomics()
    over.restore(
        energy_kwh=5.0,
        inference_kwh=6.0,
        idle_kwh=1.0,
        spend_total=None,
        savings_total=None,
    )
    assert over.inference_kwh == pytest.approx(5.0)
    assert over.idle_kwh == pytest.approx(0.0)
    assert over.inference_kwh + over.idle_kwh == pytest.approx(over.energy_kwh)

    mismatched = TokenEconomics()
    mismatched.restore(
        energy_kwh=5.0,
        inference_kwh=3.0,
        idle_kwh=1.0,
        spend_total=None,
        savings_total=None,
    )
    assert mismatched.inference_kwh == pytest.approx(3.0)
    assert mismatched.idle_kwh == pytest.approx(2.0)
    assert mismatched.inference_kwh + mismatched.idle_kwh == pytest.approx(
        mismatched.energy_kwh
    )

    only_idle = TokenEconomics()
    only_idle.restore(
        energy_kwh=5.0,
        idle_kwh=2.0,
        spend_total=None,
        savings_total=None,
    )
    assert only_idle.idle_kwh == pytest.approx(2.0)
    assert only_idle.inference_kwh == pytest.approx(3.0)

    # Splits without a valid energy total are ignored (no orphaned split).
    no_energy = TokenEconomics()
    no_energy.restore(
        energy_kwh=None,
        inference_kwh=3.0,
        idle_kwh=2.0,
        spend_total=None,
        savings_total=None,
    )
    assert no_energy.inference_kwh == 0.0
    assert no_energy.idle_kwh == 0.0


def test_energy_cost_is_the_shared_full_cost_including_idle_view() -> None:
    economics = TokenEconomics()
    assert economics.energy_cost(economics.energy_kwh) is None
    economics.configure(
        price_per_kwh=3.6,
        price_source="static",
        cost_tracking=True,
        currency="USD",
    )
    telem(economics, 100.0, 0.0)
    telem(economics, 100.0, 10.0)
    assert economics.energy_cost(economics.energy_kwh) == pytest.approx(
        economics.energy_kwh * 3.6
    )
    assert economics.energy_cost(None) is None
    assert economics.energy_cost(-1.0) is None
    assert economics.energy_cost(math.nan) is None
    economics.configure(
        price_per_kwh=3.6,
        price_source="static",
        cost_tracking=False,
        currency="USD",
    )
    assert economics.energy_cost(economics.energy_kwh) is None
