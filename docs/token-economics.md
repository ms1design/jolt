# Token economics

How Jolt calculates tokens/s, energy cost, cloud parity, and savings — and why some numbers can look surprising while still being honest measurements.

## Core rules

- **Engines own the tokens.** vLLM, Tensorfold, and llama.cpp produce token counters. LiteLLM supplies prices only and never counts tokens.
- **Two views.** Live rates (tokens/s, J/token, real-time cost rate) follow current engine activity. Lifetime totals (spend, savings, local lifetime, per-model totals) accrue only from completed token counters. Live tokens never feed totals.
- **Unknown is not zero.** Idle or unmeasurable windows show `unknown` instead of a misleading `0`, which would poison statistics.
- **Loopback and read-only.** The agent scrapes only `127.0.0.1`; monitoring adds no load.

## Tokens and throughput

The agent scrapes each detected engine's own metrics on loopback every 5 seconds by default (1 s opt-in):

- **vLLM** — prompt, generation, and cached prompt counters.
- **Tensorfold** — the same counters, plus live prefill/decode rates from `/health`.
- **llama.cpp** — available only when the server runs with `--metrics`.
- **Custom probes** — classified by their metrics prefix.
- **LiteLLM and Ollama** — LiteLLM is metadata only; Ollama has no token counter and reports no token accounting.

Throughput is the change in counters divided by the time between samples. Tensorfold can report live prefill/decode rates on the first sample instead of waiting for two counter samples. Device tokens/s is the sum of engine rates, with no proxy de-duplication. A busy server that batches requests can honestly report much higher totals than a single-stream benchmark.

Token attribution is at **scrape-window granularity**: the engine's cumulative counters are snapshotted on the metrics cadence (5 s by default, 1 s opt-in), so a request shorter than one scrape window can share a window with surrounding idle power. Jolt does not claim per-request token accounting; steady-state idle power is excluded from the token-marginal cost and reported separately in `idle_kwh`.

## Cloud price

Cloud pricing comes from LiteLLM `/v1/model/info` and is cache-aware:

```
cached      = cached prompt tokens
new_prompt  = prompt - cached

usd_per_mtok = (new_prompt × creation_price
                + cached × cache_price
                + completion × output_price) / total_tokens × 1,000,000
```

If a cache rate is absent, Jolt uses the input price for that leg. A declared `0` stays `0`. Local cost remains energy-only, so cache prices affect only the cloud estimate.

Only deployments that are local to the device contribute to the headline `token_cost_cloud` blend: set `api_base` to the device IP or loopback (when the proxy runs on the device). USD prices convert to the Energy panel's display currency through `fx_entity` → ECB daily rate → manual `fx_rate`.

Cache pricing matters: in prompt-heavy workloads most prompt tokens are cache hits, so pricing every prompt token at full input rate would overstate cloud parity.

## Local cost and savings

Local cost is the windowed marginal cost of energy per million tokens:

```
local $/Mtok = Δspend / (Δtokens / 1,000,000)
```


<table width="100%">
  <tr>
    <td width="50%" valign="top">
      <p align="center">
        <img src="assets/screens/device-spark-costs-dark@2x.png" alt="Jolt" width="100%">
      </p>
    </td>
    <td width="50%" valign="top">
      <p align="center">
        <img src="assets/screens/ui-options-inference-services-dark@2x.png" alt="Jolt" width="100%">
      </p>
    </td>
  </tr>
</table>

- **Accounting window** — uses completed token counters. It is the sole source for lifetime totals, savings accrual, and per-model totals.
- **Live window** — pairs the live token rate with the spend-accumulator change over the same interval. It is shown only while generation is active; otherwise the card shows the accounting window.
- **No guessing** — if tokens or spend did not change in the interval, the value stays `unknown` and the next window spans the gap.

Savings are cloud cost minus local cost:

```
saved $/Mtok       = cloud − display local
savings_total     += (cloud − accounting local) × tokens / 1,000,000
spend_total       += energy kWh × price/kWh while tokens flow
device cloud_total = spend_total + savings_total
```

Savings accrue only over windows where both cloud price and local spend are measurable. The local price comes from the Home Assistant **Energy panel** tariff and currency. A local price built from instant power × a token-rate window would mix timescales and swing wildly; accumulator pairing keeps both sides over the same span.

**Onboard power, not wall power.** The default energy integral uses the device's onboard `power_total` reading (module/GPU rails from INA3221/jtop or `nvidia-smi` on DGX Spark), not a wall meter. Energy carried by `token_spend_total` and `token_cost_local` is therefore onboard energy; steady-state idle draw is excluded from the token-marginal price, but up to about one scrape window of idle energy around short sporadic requests can be attributed to inference. The raw split is exposed as live `energy` attributes `inference_kwh` and `idle_kwh` (`energy = inference_kwh + idle_kwh` within a run); the raw accumulators keep accruing and persist via restore data regardless of pricing or the cost-tracking toggle. The attributes themselves are unrecorded live state attributes — they are not retained in recorder history; use the persisted `energy` state and the `total_energy_cost` sensor for stored history. Upgrading from a build that predates the split: the first restore has no split keys, so the restored historical backlog is classified as idle and the split accrues forward; see [`energy` attributes](#sensor-reference).

**Optional external meter and full-cost view.** Set the per-device `external_energy_entity` option to an external energy meter (for example a smart socket's energy sensor) that reports total wall usage. The device then exposes `external_energy` (the meter's total usage in kWh) and prices it in `total_energy_cost`; without a meter, `total_energy_cost` prices the onboard energy integral at the current tariff. Both are the full-cost-including-idle *view* — they do not spread idle draw across tokens, and the token-marginal local cost stays based on onboard inference energy.

Per-model totals use the same paired windows. Each window's local energy cost is split by each model's share of changed tokens; cloud accrual uses that model's LiteLLM price. Models without a price receive local allocation but no cloud or savings row. Restored state rehydrates accumulators, and small negative savings can occur near idle when idle energy outweighs token value.

## J/token

```
J/token = onboard power (W) / local tokens/s
```

This is a physics indicator, not the cost basis. It combines an instant onboard power reading with a windowed token rate, so it swings at window edges and is `unknown` while idle. Judge the trend over hours; do not reconcile it against money.

## Limits

- Local cost is operational onboard energy only; capital cost, wall-power overhead, and the idle baseline are excluded from the token-marginal price.
- Token attribution is window-level (at the engine scrape cadence), not per-request.
- Engines without token counters are invisible to the savings ledger.
- FX rates are daily and can be stale.
- Lifetime totals never recompute old traffic at current prices; they reflect incremental accrual.

## Sensor reference

| Sensor | Meaning | Unknown when |
| --- | --- | --- |
| engine `…_tokens_per_second` | Live or counter-based throughput per engine | No live block and fewer than two samples, reset, or no counters |
| engine `…_prefill_tokens_per_second` / `…_decode_tokens_per_second` | Phase rates | Same as combined throughput |
| engine `…_prefill_tokens_total` / `…_decode_tokens_total` | Lifetime engine counters | Metrics missing or reset rejected |
| `token_cost_cloud` | Cache-aware cloud cost per million tokens in display currency | No price/key, no local tokens, or no FX |
| `token_cost_local` | Live window while generating, otherwise accounting window | Idle, nothing accrued, or no energy price |
| `joules_per_token` | Power divided by live tokens/s | No power reading or idle |
| `token_savings_rate` | Cloud minus display local | Either side unknown |
| `token_savings_total` | Accrued cloud savings; includes `local_total`, `cloud_total`, and `per_model` rows | Starts at 0 |
| `token_spend_total` | Accrued onboard energy spend while tokens flow (token-marginal, idle excluded) | Starts at 0 |
| `energy` attributes `inference_kwh` / `idle_kwh` | Raw onboard energy split (price/cost-tracking independent) | Always numeric (0.0 start) |
| `external_energy` | External meter total usage in kWh (only when `external_energy_entity` is set) | Meter missing/unavailable or no meter configured |
| `total_energy_cost` | Full energy cost at the current tariff including idle (external meter basis when configured, else onboard integral) | Cost tracking off, no tariff, or configured meter unreadable |
