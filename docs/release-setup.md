# Release setup — GitHub · PyPI · Home Assistant

One-time account setup and the release-day runbook. Keep these identifiers in sync with `.github/workflows/*` and [CI.md](CI.md).

## Roles

| System | Role |
| --- | --- |
| **GitHub** (`ms1design/jolt`) | Code, CI, Releases, issues, and Marketplace submission. Everything tagged `v*` appears here. |
| **PyPI** (pypi.org) | `pip install jolt-agent`; publishes wheel and sdist via `publish-pypi.yml` trusted publishing. |
| **HA Marketplace** (`hacs/default`) | Official catalog; add `ms1design/jolt` with one PR. |

Every release requires `scripts/check-version.sh` to pass: git tag, agent `__version__`, and manifest version must match.

## Phase A — GitHub

1. Create `ms1design/jolt` and push history. Add a `v*` tag ruleset that blocks force-push and deletion.
2. Workflows are in-tree: `ci.yml` and `validate.yml` run on push/PR (`validate.yml` also weekly); `release.yml` and `publish-pypi.yml` run on tags. Default `GITHUB_TOKEN` permissions suffice; `release.yml` declares `contents: write`, and PyPI publish uses OIDC.
3. **Set up PyPI trusted publishing before the first tag:**
   - pypi.org → project `jolt-agent` → Publishing → *Add a pending publisher*: owner `ms1design`, repo `jolt`, workflow `publish-pypi.yml`, environment `pypi`.
   - GitHub → Settings → Environments → create `pypi` (optionally restrict it with the tag ruleset).

Without both entries the publish job fails at the OIDC exchange. The build still produces the wheel. No repository secret is needed.

## Phase B — PyPI

1. Have a PyPI account with 2FA enabled.
2. The pending publisher from Phase A authorizes the workflow. The first tagged release creates `jolt-agent` under it.
3. Optional: an account-scoped API token for manual `twine upload` from a laptop (`TWINE_USERNAME=__token__`). For the first release the token must be account-scoped because project-scoped tokens cannot create a new project; narrow it afterward. Never commit it.

## Phase C — HA Marketplace

Open one PR to `hacs/default` in `integration`, inserting `ms1design/jolt` alphabetically. Requirements:

- `validate.yml` green on the default branch: hassfest + HACS action with no ignored checks, using in-tree `brand/`; `manifest.json` keys sorted (`domain`, `name`, then alphabetical).
- A full GitHub Release from a `v*` tag with manifest version matching the tag.
- Root `hacs.json` holds only the integration keys (`name`, `homeassistant` floor `2026.12.0`); README brand images and `ha-marketplace:exclude` markers around GitHub-only install badges.
- One catalog item per repository: listed as **integration** only; the dashboard card is embedded at `custom_components/jolt/www/jolt-ha-card.js` and loaded by the integration (BYO-frontend), so there is no separate plugin badge or dashboard resource.

> [!IMPORTANT]
> Never ship a release without green validate/ci on that tree.

## Release runbook

| Step | Check / action |
| --- | --- |
| 1 | Run `bash scripts/check-version.sh`. Bump `client/jolt_agent/__init__.py`, `custom_components/jolt/manifest.json`, and `CITATION.cff` together. |
| 2 | Tag `v<X.Y.Z>` on the tested tree; push `main` and the tag. |
| 3 | Confirm `release` is green and `SHA256SUMS` verifies with `sha256sum -c`. |
| 4 | Confirm `publish-pypi` is green and `pip install jolt-agent==<ver>` works in a clean venv. |
| 5 | Confirm `agent-manifest.json` points at the release tarball and `releases/latest/download/agent-manifest.json` resolves. |
| 6 | Update the `hacs/default` PR only if the repo line changed. |

## Troubleshooting

| Symptom | Cause | Fix |
| --- | --- | --- |
| `release` red at version gate | Tag, `__version__`, and manifest differ | Fix versions and re-tag. |
| `publish-pypi` red at OIDC exchange | PyPI pending publisher or GitHub `pypi` environment missing/mismatched | Recheck Phase A.3 identifiers, then re-run. |
| Manual PyPI upload rejected | Project-scoped token used before the project exists | Use an account-scoped token for the first release. |
| Duplicate-file 409 on re-publish | Version already has those filenames | Expected; the idempotency filter skips them. |
| hassfest fails on `manifest.json` | Key or format drift | Run hassfest locally or read the `validate` job log. |
