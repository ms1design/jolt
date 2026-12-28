# CI/CD — GitHub Actions

Pipelines live in `.github/workflows/` and run on GitHub-hosted runners. The default lanes need no repository secrets.

## Workflows

| Workflow | Trigger | What it does |
| --- | --- | --- |
| `ci.yml` | push `main`, PR, manual | Lint/format, translation check, integration tests and mypy on Python 3.14, agent tests/mypy on 3.10/3.12/3.14, frontend lint/typecheck/tests/build. |
| `validate.yml` | push, PR, weekly, manual | `hassfest` + HACS validation with no ignored checks. |
| `release.yml` | tag `v*` | Version gate, integration zip, agent wheel/sdist, release tarball + wheelhouse, manifests, card, installer, `SHA256SUMS`, GitHub Release. |
| `publish-pypi.yml` | tag `v*`, manual | Version gate, build, `twine check`, PyPI trusted publishing via OIDC. Existing files are skipped. |

`scripts/check-version.sh` gates releases: the git tag, `client/jolt_agent/__init__.py.__version__`, and `custom_components/jolt/manifest.json` version must match.

`ci.yml` and `validate.yml` first resolve the changed paths (`scripts/changed-areas.sh`): integration, agent, frontend, lint, and Marketplace (`hassfest`/`hacs`) steps run only when their area changed. The jobs themselves stay green with skipped steps (job-level path `if:` would leave required status checks unreported). Scheduled and manual dispatches run every job; a docs-only push reports green with only the classifier executing.

Draft pull requests skip `ci.yml` and `validate.yml` jobs (`github.event.pull_request.draft`); `ready_for_review` is an explicit trigger type, so marking a PR ready re-runs the checks.

## Release assets

| Asset | Used by |
| --- | --- |
| `jolt-<tag>.zip` | HACS or manual integration install |
| `jolt_agent-<V>-py3-none-any.whl`, `.tar.gz` | PyPI copies |
| `jolt-agent-<V>.tar.gz` | Agent release tree with embedded manifest, offline wheelhouse, and installer assets |
| `agent-manifest.json` | Update channel document; `releases/latest/download/agent-manifest.json` always points at the newest release |
| `release-manifest-<V>.json` | Per-release copy of the channel manifest |
| `jolt-ha-card.js` | Dashboard card bundle (also embedded at `custom_components/jolt/www/jolt-ha-card.js` and served by the integration) |
| `install.sh` | Pinned installer |
| `SHA256SUMS` | Checksums for the other assets |

A private mirror must host the same layout and serve a manifest whose `url` fields point at it. The Home Assistant update entity reads `update_manifest_url` (`releases/latest/download/agent-manifest.json` by default). `client/install.sh` accepts `JOLT_AGENT_BASE_URL` to override its release base. No Home Assistant or agent code reads that variable.

## Manual production deploy tools

The disposable dev stack (`dev/docker-compose.yml`) is the primary test path. The scripts under `ci/` are manual production escape hatches, invoked by hand and not wired into any workflow:

| Script | Purpose |
| --- | --- |
| `ci/ha-deploy.sh` | On the HA target: backup → unpack → restart → REST poll → smoke → last-known-good marker, with automatic rollback of `jolt.bak` on failure. `--dry-run` exercises the full sequence against the local fixture layout. |
| `ci/ha-rollback.sh` | Restore the `jolt.bak` backup made by `ha-deploy.sh`. |
| `ci/ha-verify.sh` | REST smoke check (entity state/config entry) against a running HA. |
| `ci/ha-check.sh` | Shared door helpers (`container` / `haos222`) and config check used by the deploy scripts. |
| `ci/deploy-agent.sh` | On-device installer rerun pinned to `--version`, followed by `jolt-agent doctor` and `/api/v1/ping`. Routine fleet updates stay user-driven through the update entity. |

## Update floor and release notes

`ci/build_manifest.py` derives the default `min_integration` floor from the release version (`major.minor.0`), so a default manifest never refuses a downgrade; pass an explicit `--min-integration` in `release.yml` only when the agent/integration coupling tightens beyond that. The release workflow passes the tagged commit subject as `--notes` so the HA update entity populates `release_summary`, and the manifest's `notes_url` fills `release_url`; the entity's `RELEASE_NOTES` feature returns the manifest notes text.

GitHub-release update artifacts are integrity-checked (tarball SHA-256 + tree code digest); authenticity rests on GitHub repository write access — the trust model is documented in [SECURITY.md](../SECURITY.md).

## Local equivalents

```sh
.venv/bin/ruff check custom_components tests conftest.py client
.venv/bin/ruff format --check custom_components tests conftest.py client
python scripts/check-translations.py
.venv/bin/python -m pytest tests/
.venv/bin/mypy
(cd client && ../.venv/bin/python -m pytest)
(cd client && ../.venv/bin/mypy jolt_agent)
bash scripts/check-version.sh
```

`scripts/dev-env.sh` builds the shared `.venv`; see [development.md](development.md). PyPI trusted-publisher setup is in [release-setup.md](release-setup.md).
