# Architecture

Jolt has two halves: a small on-device agent that owns hardware access, and a Home Assistant integration that turns agent snapshots into entities, cards, automations, and cost accounting. The integration never imports `jtop`; everything it knows arrives over the versioned agent API.

```mermaid
flowchart LR
    subgraph D["Jetson / DGX Spark"]
        HW["Hardware"]
        JTOP["jtop.service"]
        AG["jolt-agent<br/>:8720 API + SSE"]
        JTOP --> AG
        AG --> HW
    end
    subgraph H["Home Assistant"]
        INT["jolt integration"]
        ENT["Entities · cards · automations"]
        INT --> ENT
    end
    AG <-->|"HTTP/SSE · token auth"| INT
    AG -.->|"mDNS _jolt._tcp"| INT
```

## Devices and discovery

- The agent reads hardware through `jtop.service` on Jetson or `/proc` + `nvidia-smi` on DGX Spark. It serves REST and SSE on **8720/tcp** and runs privileged controls through installer-owned sudoers/polkit helpers.
- Each host gets one config entry. Device identity comes from the device-tree serial or a persisted UUID and becomes the entry's `unique_id`.
- Discovery uses mDNS (`_jolt._tcp`) on **5353/udp**. Manual add works the same way. Allow both `5353/udp` and `8720/tcp` through the firewall, and keep device and Home Assistant on the same L2 subnet.
- The announcement carries a short token (`tk=`) inside a 200-byte TXT budget; Home Assistant prefills it into the discovery confirmation modal so the user only has to confirm the discovered device before an entry is created. Rotate with `jolt-agent token --rotate`; the old token remains valid for 10 minutes so Home Assistant can re-authenticate cleanly.

## Telemetry

- The agent exposes `GET /api/v1/status` and an SSE stream at `/api/v1/events`. The status payload is always the full snapshot; SSE starts every connection with a full keyframe and, when the client opts into `?delta=1`, follows with seq/epoch-stamped delta frames merged onto that base (a periodic keyframe and any reconnect reset the base to a fresh full frame). Frames are gzip-compressed when the client negotiates `Accept-Encoding: gzip` (q-values honoured; `Vary: Accept-Encoding` always sent).
- Snapshots contain eleven optional sections: `stats`, `cpu`, `gpu`, `memory`, `temperature`, `power`, `fan`, `health`, `engines`, `disk`, `board`. A request without `?sections=` serves the full canonical set; clients can narrow with `?sections=` or the integration's `telemetry_sections` option. A missing section is `null`; provider failures appear as structured errors. The jtop process table (`cpu.processes`) is opt-in via `jolt-agent serve --include-processes`; it is omitted from default frames to keep per-tick payloads small.
- The SSE stream sends a frame every two seconds by default (1 s floor, 60 s ceiling) and a keepalive when idle. After two failed connections, Home Assistant switches to 5-second polling and retries the stream every 5 minutes in the background.
- Entities become unavailable when the last successful snapshot is older than three update intervals. Values are never frozen or faked as live.
- On agent restart or identity change, the integration re-reads `/api/v1/identity` so the installed version updates without a restart race.

## Controls

- Control requests use `POST /api/v1/control/{control}` and cover power mode, `jetson_clocks`, GPU clock limit, fan, power actions, suspend, and cache drop.
- Every success is accepted asynchronously and confirmed by the next snapshot. A transition already in progress returns `409 state_conflict`; failures use problem+json.
- Home Assistant keeps an optimistic state for 30 seconds and reverts if no snapshot confirms it. Failed actions record an error attribute and raise a repair issue.
- The agent supports one control family per capability. For example, power-mode changes never reboot on their own, and fan control tries multiple rungs before reporting a typed failure.
- No shell interpolation is used in the control path.

## Inference and costs

- The agent scans a fixed set of local ports every 60 seconds for inference servers and LiteLLM proxies. A port is claimed only after fingerprint confirmation. Operator-added ports ride the same scan.
- Token counters are scraped from counter-exposing engines every 5 seconds by default (1 s opt-in floor, 60 s ceiling). Metrics scrapes have bounded time and response size so a slow engine cannot stall telemetry. Numeric telemetry states are quantized/deadbanded before Home Assistant writes them, and high-cardinality detail sensors are opt-in.
- Live rates feed tokens/s, J/token, and the real-time local cost/savings rate. Lifetime totals accrue only from completed counters, keeping live traffic out of the ledger.
- Local cost pairs the spend-accumulator change with token changes over the same interval. Cloud cost uses LiteLLM per-token prices, including cache rates. Savings accrue only when both sides are measurable; otherwise sensors stay unknown.
- Prices and currency come from the Home Assistant **Energy panel**. USD prices convert through an optional FX entity, the ECB daily feed, or a manual rate. Cost tracking gates only money sensors.

## Updates and trust

- The Home Assistant update entity checks the release manifest every 6 hours by default.
- Agent upgrades are staged: download, verify SHA-256 and embedded code digest, build an offline venv from the bundled wheelhouse, self-check, then atomically swap the `current` release symlink.
- If the new process fails its 30-second health check, the agent flips back to the previous release and restarts. The last two releases are kept.
- While an upgrade stages, other v1 routes return `503 upgrading`; concurrent upgrades return `409`.
- Auto-update is off by default. It never downgrades, never runs without a known installed version, and only runs inside the configured maintenance window. `stable` follows final releases; `beta` also accepts prereleases.
- The bearer token is a 0600 file. Token rotation keeps the previous token valid for 10 minutes. The agent limits filesystem access with `ProtectSystem=strict` and runs as a dedicated unprivileged user.

## Components and ports

| Component | Runs on | Listens on | Notes |
| --- | --- | --- | --- |
| `jolt-agent.service` | device | **8720/tcp** | REST + SSE + control + upgrade; bearer token auth. |
| `jtop.service` | Jetson device | `/run/jtop.sock` | Provides L4T data and privileged operations. |
| Avahi or agent zeroconf | device | **5353/udp** | Publishes `_jolt._tcp`; never runs both stacks at once. |
| jolt integration | Home Assistant | outbound **8720/tcp** | One entry and coordinator per device; no inbound ports. |
| LiteLLM proxy (optional) | device or LAN | detected port (default scan `8000`) | Supplies model prices for cloud parity. |
| Artifact host | deployment | HTTPS | Release manifest, tarballs, and offline wheelhouse. |

## Failure behavior

| Failure | What happens |
| --- | --- |
| Agent down or network loss | Entities become unavailable after 3× the update interval; SSE falls back to polling after 2 failed attempts and recovers automatically. |
| One section fails | That section's sensors disappear with the missing data; the rest of the device keeps updating. |
| Inference proxy absent | No service entities; cloud and savings stay unavailable. Energy, J/token, and tokens/s still work. |
| Upgrade in flight | The update entity shows staging progress; token and identity survive the restart. |
| Manifest unreachable | The update entity keeps the last known release and raises a repair issue. |
| Energy price missing | Money sensors stay unknown and a repair issue asks you to configure a price. |
| Token rotated | Inside 10 minutes the old token still validates; afterward re-authentication is requested. |
| Server port flapping | Entities appear or disappear only after a 30-second stability window. |
