# Token economics

How Jolt calculates tokens/s, energy cost, cloud parity, and savings — and why some numbers can look surprising while still being honest measurements.

## Core rules

- **Engines own the tokens.** vLLM, Tensorfold, and llama.cpp produce token counters. LiteLLM supplies prices only and never counts tokens.
- **Two views.** Live rates (tokens/s, J/token, real-time cost rate) follow current engine activity. Lifetime totals (spend, savings, local lifetime, per-model totals) accrue only from completed token counters. Live tokens never feed totals.
- **Unknown is not zero.** Idle or unmeasurable windows show `unknown` instead of a misleading `0`, which would poison statistics.
- **Loopback and read-only.** The agent scrapes only `127.0.0.1`; monitoring adds no load.

## Tokens and throughput

The agent scrapes each detected engine's own metrics on loopback every 2 seconds by default:

- **vLLM** — prompt, generation, and cached prompt counters.
- **Tensorfold** — the same counters, plus live prefill/decode rates from `/health`.
- **llama.cpp** — available only when the server runs with `--metrics`.
- **Custom probes** — classified by their metrics prefix.
- **LiteLLM and Ollama** — LiteLLM is metadata only; Ollama has no token counter and reports no token accounting.

Throughput is the change in counters divided by the time between samples. Tensorfold can report live prefill/decode rates on the first sample instead of waiting for two counter samples. Device tokens/s is the sum of engine rates, with no proxy de-duplication. A busy server that batches requests can honestly report much higher totals than a single-stream benchmark.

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
        <picture>
          <source media="(prefers-color-scheme: dark)" srcset="assets/screens/device-spark-costs-dark@2x.png">
          <img src="assets/screens/device-spark-costs-light@2x.png" alt="Jolt" width="100%">
        </picture>
      </p>
    </td>
    <td width="50%" valign="top">
      <p align="center">
        <picture>
          <source media="(prefers-color-scheme: dark)" srcset="assets/screens/ui-options-inference-services-dark@2x.png">
          <img src="assets/screens/ui-options-inference-services-light@2x.png" alt="Jolt" width="100%">
        </picture>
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

Per-model totals use the same paired windows. Each window's local energy cost is split by each model's share of changed tokens; cloud accrual uses that model's LiteLLM price. Models without a price receive local allocation but no cloud or savings row. Restored state rehydrates accumulators, and small negative savings can occur near idle when idle energy outweighs token value.

## J/token

```
J/token = device power (W) / local tokens/s
```

This is a physics indicator, not the cost basis. It combines an instant power reading with a windowed token rate, so it swings at window edges and is `unknown` while idle. Judge the trend over hours; do not reconcile it against money.

## Limits

- Local cost is operational energy only; capital cost and idle baseline are excluded.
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
| `token_spend_total` | Accrued energy spend while tokens flow | Starts at 0 |
