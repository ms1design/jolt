# LiteLLM pricing for Jolt

Jolt compares the energy your device uses with what the same tokens would cost at cloud rates. Those cloud prices come live from a [LiteLLM](https://docs.litellm.ai/) proxy: the gateway many self-hosters run in front of vLLM. Without LiteLLM pricing, telemetry, energy, and local cost accounting still work; cloud and savings sensors stay unknown.

## How Jolt reads prices

On each services scan (every 60 s by default), Jolt calls the proxy:

```
GET http://<host>:<port>/v1/model/info
Authorization: Bearer <admin key>
```

For each deployment it reads:

- `model_name` — matches token counters and names the `per_model` row.
- `model_info.input_cost_per_token`, `output_cost_per_token`, `cache_read_input_token_cost`, `cache_creation_input_token_cost` — USD per token.
- `litellm_params.api_base` — used to tell local deployments from remote ones. A deployment is local when `api_base` points at the device's board IP, or at loopback when the proxy runs on the device.

A missing field means the price is absent. Malformed entries are skipped without breaking the rest of the list.

## Proxy configuration

Set the per-token USD prices you want the comparison to use in `model_info`:

```yaml
model_list:
  - model_name: gpt-oss-20b
    litellm_params:
      model: openai/gpt-oss-20b
      api_base: http://127.0.0.1:8001/v1 # local to this device
      api_key: os.environ/UPSTREAM_KEY
    model_info:
      mode: completion
      input_cost_per_token: 1.0e-7
      output_cost_per_token: 2.0e-7
      cache_read_input_token_cost: 5.0e-8
      cache_creation_input_token_cost: 1.0e-7

  - model_name: qwen3-coder-30b
    litellm_params:
      model: openai/qwen3-coder-30b
      api_base: http://127.0.0.1:8002/v1
    model_info:
      mode: completion
      input_cost_per_token: 0 # explicit free price
      output_cost_per_token: 0
```

Notes:

- **Explicit zero beats absence.** A missing cache rate falls back to the input price, while a declared `0` stays `0`. Write `0` when a model is free.
- **Keep all prices in `model_info`.** Placing some in `litellm_params` can store them partially upstream.
- **Cache rates matter.** Jolt prices the cached prompt subset with `cache_read_input_token_cost` and the remaining new prompt with `cache_creation_input_token_cost`. If either is absent, it uses the input price. Local cost remains energy-only.
- **Auth.** Use the LiteLLM master/admin key unless you have another key that can read `/v1/model/info`.

## Home Assistant setup

Configure these in the device entry under **Options → Inference services**:

| Option | What it does |
| --- | --- |
| Services scan | Must be on. Pricing/FX refresh runs for the first completed scan and whenever the scanned server footprint changes (not on unchanged scans or fast metrics ticks); changing the admin key/options reloads the entry and re-arms the fetch. |
| Cost tracking | Enables money sensors. Off means cost, savings, and spend render unknown. |
| LiteLLM source | `Global` shares one host/port/key across devices; `This device` uses this entry's values. |
| LiteLLM host | Empty uses the device itself. Otherwise point at the proxy host. |
| LiteLLM port | Empty uses the detected port. Set it if your proxy is not on a scanned port such as `8000` (the usual LiteLLM port is `4000`). |
| LiteLLM admin key | Key for `/v1/model/info`. Without it, pricing never polls. |

## Field mapping

| Proxy field | Used as |
| --- | --- |
| `input_cost_per_token` | New-input price; fallback for missing cache rates. |
| `output_cost_per_token` | Completion price. |
| `cache_creation_input_token_cost` | New-prompt price when declared; otherwise input price. |
| `cache_read_input_token_cost` | Cached-prompt price when declared; otherwise input price. |
| `model_name` | `per_model` row and token-counter match. |
| `litellm_params.api_base` | Local vs remote attribution. |

`token_cost_cloud` is the blended cloud cost for locally attributed models, weighted by actual token mix and converted to the Energy panel's display currency. `token_cost_local` and `token_spend_total` come from metered onboard energy (module/GPU rails, not wall power; token attribution is at the metrics scrape-window cadence). `token_savings_rate` and `token_savings_total` are cloud minus local. The optional `external_energy_entity` option adds total wall-usage reporting (`external_energy`, `total_energy_cost`) without changing the token-marginal local cost.

## When pricing is unavailable

| Condition | Result |
| --- | --- |
| No admin key, no port, or scan off | Cloud and both savings sensors are unknown; `per_model` is absent. |
| Proxy unreachable or rejects auth | Last known prices are kept; before the first success, cloud and savings are unknown. |
| Model has no token counters yet | Its row remains in `per_model` but contributes nothing to the blend. |
| FX rate unavailable | `token_cost_cloud` and savings stay unknown rather than showing bare USD. |
| Idle | Values are `unknown`, never a fake zero. |

## Verify

1. `curl -H "Authorization: Bearer <key>" http://<device>:<port>/v1/model/info` returns HTTP 200 with your prices in `data[]`.
2. The agent's services scan lists `litellm` on the expected port.
3. Developer Tools → States shows `sensor.<device>_token_cost_cloud` with a numeric state and a `per_model` attribute.
4. Serve tokens: `token_savings_rate` becomes numeric and `token_spend_total` starts accruing.

## Sources

- [LiteLLM custom pricing](https://docs.litellm.ai/docs/proxy/custom_pricing)
- [LiteLLM model management](https://docs.litellm.ai/docs/proxy/model_management)
- [LiteLLM model cost map](https://github.com/BerriAI/litellm/blob/main/model_prices_and_context_window.json)
