# Contributing

Short version: branch from `main`, make the gates green, commit with a
plain lowercase subject, never push (the maintainer merges on GitHub).

## Setup

```sh
scripts/dev-env.sh          # .venv: HA 2026.12 tests + agent + lint/type tooling
scripts/dev-up.sh           # disposable HA+agent stack for manual checks
scripts/dev-down.sh -v      # full teardown
```

Details: `docs/development.md`.

## Before you push

Every one of these mirrors a CI job — green locally means green CI:

```sh
.venv/bin/python -m pytest tests/                       # integration
.venv/bin/mypy                                          # integration types
.venv/bin/ruff check custom_components tests conftest.py
.venv/bin/ruff format --check custom_components tests conftest.py
(cd client && ../.venv/bin/python -m pytest)            # agent
.venv/bin/ruff check client
npm --prefix frontend run lint && npm --prefix frontend run typecheck
npm --prefix frontend test
npm --prefix frontend run build
```

Version consistency (`scripts/check-version.sh`): on release tags, the
agent `__version__` and the integration manifest `version` must equal the
tag; on branches they must agree with each other.

## Layout

```
custom_components/jolt/   the HA integration (domain: jolt)
client/jolt_agent/        on-device agent (plain aiohttp, stdlib-first)
frontend/src/             the card bundle (Lit + TS, vite)
dev/                      disposable HA+agent docker stack + zero-click onboarding
scripts/                  dev-env / dev-up / dev-down / check-version / e2e_lan
docs/                     architecture, CI, development, feature docs
tests/                    integration suite (pytest-homeassistant)
client/tests/             agent suite (recorded fixtures; no jtop in CI)
```

## Notes

- The agent targets device OS interpreters (3.10 JetPack 6, 3.12 DGOS 7) —
  keep the runtime stdlib-only-ish; CI matrices 3.10–3.14.
- The integration targets Home Assistant **2026.12** (current-year track);
  `pytest-homeassistant` pins the exact pair in `requirements-dev.txt`.
- No secrets in the repo; CI needs none (release uses `GITHUB_TOKEN`, PyPI is OIDC) — the release plumbing (GitHub / PyPI / Marketplace) is bootstrapped per `docs/release-setup.md`.
- Commits: short lowercase subjects; hooks (prettier/whitespace/EOF) may
  amend files — if a commit fails, `git add -A` and retry.
