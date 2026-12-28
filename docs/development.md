# Development

Set up locally with three commands:

```sh
scripts/dev-env.sh     # one .venv: HA test stack + agent + lint/type tools
scripts/dev-up.sh      # card build + dev docker stack + onboarding
scripts/dev-down.sh    # tear down (-v by default; --keep keeps volumes)
```

## Environment

`scripts/dev-env.sh` creates one `.venv` at the repo root with:

- the Home Assistant 2026.12 test stack, pinned through `requirements-dev.txt` (the same file CI uses);
- the agent installed editable with dev extras;
- `jetson_stats` pinned for local provider inspection.

Python 3.14 is required for the Home Assistant integration (3.13 wheels are no longer supported). The agent runs on device OS Python: 3.10 for JetPack 6, 3.12 for DGOS 7. CI verifies 3.10, 3.12, and 3.14.

> [!TIP]
> The script is idempotent. Re-run it after pulling; add `--recreate` for a fresh resolve.

## Daily gates

```sh
.venv/bin/python -m pytest tests/
.venv/bin/mypy
.venv/bin/ruff check custom_components tests conftest.py
.venv/bin/ruff format --check custom_components tests conftest.py

(cd client && ../.venv/bin/python -m pytest)
.venv/bin/ruff check client
(cd client && ../.venv/bin/mypy jolt_agent)
```
> [!TIP]  
> CI runs the same checks; see [CI.md](CI.md).

## Dev stack

`scripts/dev-up.sh` builds the card, starts `dev/docker-compose.yml` (Home Assistant `2026.12.2` by default, override with `HA_TAG`, plus the real agent in dev mode), restarts a running Home Assistant so integration edits load, and runs `dev/prepare.py` for zero-click onboarding, the config entry, entities, dashboard, and cache-busted resource URL.

Flags: `--fresh` resets config and reseeds, `--no-build` skips the card build, `--no-restart` skips the Home Assistant restart, and `--restart-agent` restarts the agent container.

On a Jetson dev host, compose mounts the host `jtop` socket and library so the real jtop provider runs. Elsewhere the agent falls back to the Spark provider (`/proc`; GPU section null without `nvidia-smi`), with stub providers only if that also fails. See `dev/README.md` for fixtures and Playwright details.

## Frontend

```sh
npm --prefix frontend ci
npm --prefix frontend run build
npm --prefix frontend test
npm --prefix frontend run lint && npm --prefix frontend run typecheck
```

A card rebuild changes the served bundle's content-digest pin. `dev-up.sh` and `prepare.py` handle this automatically (the integration serves `/jolt/jolt-ha-card.js` itself); do not hand-edit `.storage/lovelace_resources`.

## Notes

- Integration domain: `jolt`; card source `frontend/`, built bundle synced to `custom_components/jolt/www/jolt-ha-card.js` (served by the integration as a BYO-frontend module: `/jolt/jolt-ha-card.js`).
- `custom_components/jolt/` is bind-mounted read-only into the dev container, so integration changes need a Home Assistant restart.
- CI uses recorded fixtures and never imports `jtop`.
- `manifest.json` has empty `requirements`; Home Assistant test coupling lives in `requirements-dev.txt` and the dev image tag.

See also [CI.md](CI.md), [architecture.md](architecture.md), and [CONTRIBUTING.md](../CONTRIBUTING.md).
