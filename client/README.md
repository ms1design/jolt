# jolt-agent

The on-device companion for [Jolt](https://github.com/ms1design/jolt) — the
Home Assistant integration for NVIDIA Jetson / DGX Spark hosts. The agent
runs as a systemd service on the device, serves metrics and control over a
local HTTP API, announces itself over mDNS, and never talks to the cloud.

```
pip install jolt-agent            # or: the release tarball / installer
jolt-agent serve --state-dir /var/lib/jolt-agent
```

- **Introspection**: `jolt-agent doctor` checks the host, venv and unit.
- **Configuration**: flags / env, `--help` for the full set; secrets come
  from a token file or `JOLT_AGENT_TOKEN`, never the process list.
  `--include-processes` opts back into the legacy `cpu.processes` table
  (omitted by default to keep telemetry frames small).
- **Upgrades**: the staged self-upgrade (driven by the Home Assistant update
  entity over `/api/v1/upgrade`) verifies the release tarball SHA-256, then
  the unpacked release tree's code digest, before touching the live venv; a
  failed boot health check rolls back to the previous release.

Requirements: a Jetson / DGX Spark host with `jtop` (jetson_stats ≥ 7.2)
for live telemetry; the HTTP layer degrades gracefully without it.

Token-counter scraping covers vLLM, tensorfold, and llama.cpp servers
started with `--metrics` (older llama.cpp builds without the flag expose no
counter surface, and `/props` has none — their token rate stays unknown).
For Tensorfold servers the scraper also reads the bounded `/health` live
decode/prefill rates and `/metrics` running gauges into an optional
`metrics.live` block (malformed/failed health degrades to no live block;
an auth-gated `/health` retries once with the configured key while the open
`/metrics` scrape stays anonymous; cumulative counters are never altered);
vLLM running/waiting gauges ride as live observability.
The dedicated scrape cadence defaults to 5 s (band 1–60 s; lower to 1 s for faster live rates).
Custom probes keep their user-chosen kind; the agent classifies their
`/metrics` body by counter-family prefix so they participate in token
accounting when they expose one.

License: AGPL-3.0-or-later (see `LICENSE`). The Home Assistant integration
is a separate, MIT-licensed work — see the repo `NOTICE` for the split.
