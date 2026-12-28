# AGENTS.md — jolt (`ms1design/jolt`)

Home Assistant **custom integration** (Marketplace/HACS) that monitors NVIDIA Jetson / DGX Spark
hosts on the LAN via `jtop` (`jetson_stats`): resources, temperatures, and power rails,
plus control (fan / power mode) from Home Assistant. One config entry per host.
Ships with a companion on-device agent (`client/`, PyPI `jolt-agent`).

## Stack & targets

- Python: **integration targets HA's interpreter — 3.13.2 floor, 3.14 from HA 2026.3
  (CI leg: 3.14, HA 2026.12); agent (`client/`) targets device OS Python — floor 3.10
  (JetPack 6 = Ubuntu 22.04), DGX OS 7.x runs 3.12; CI matrix 3.10/3.12/3.13/3.14.**
  Async-first — `aiohttp` for HTTP/SSE, never blocking calls in the event loop;
  subprocess via `async_add_executor_job` / `asyncio.create_subprocess_exec`.
- Home Assistant custom component layout — see
  <https://developers.home-assistant.io/docs/creating_integration_file_structure>.

## Repository layout

```
custom_components/jolt/   # the integration (domain: jolt)
  __init__.py               # entry setup/unload, DataUpdateCoordinator wiring
  config_flow.py            # UI config: host, port, credentials
  const.py                  # domain, constants, entity descriptions
  coordinator.py            # DataUpdateCoordinator polling the device
  manifest.json             # domain "jolt", pinned requirements
  brand/                    # in-tree brand images (icon/logo, dark, @2x)
  sensor.py  binary_sensor.py  switch.py  button.py  select.py
  number.py  fan.py  update.py  strings.json  translations/en.json
client/                     # jolt-agent: service, CLI, installer, self-upgrade
frontend/ e2e/ ci/ docs/ scripts/ dev/
tests/                      # pytest + pytest-homeassistant-custom-component
.github/
  workflows/                # ci · validate (hassfest+HACS) · release · publish-pypi
  ISSUE_TEMPLATE/  PULL_REQUEST_TEMPLATE.md  CODE_OF_CONDUCT.md
  CODEOWNERS  dependabot.yml
SECURITY.md  NOTICE  CONTRIBUTING.md  CITATION.cff  README.md
```

## Publishing & distribution

- **GitHub is the release authority** (`docs/CI.md`): tag `v*` → `release.yml`
  (version==tag gate → integration zip, agent wheel/sdist, wheelhouse release
  tarball + checksummed manifest, dashboard card, installer — all checksummed
  into the GitHub Release, idempotent on re-tag) and `publish-pypi.yml` (same
  gate → PyPI via **trusted publishing / OIDC**, idempotent vs the simple
  index; one-time pending-publisher setup per `docs/release-setup.md`).
- **Quality lanes** (`.github/workflows/`): `ci.yml` (same gates),
  `validate.yml` (hassfest + `hacs/action` **with no `ignore`** — the
  Marketplace catalog rejects disabled checks; in-tree `brand/` satisfies it),
  `release.yml` (full release object: integration zip, agent wheel/sdist,
  release tarball + checksummed manifest, card, installer — sha256 over all),
  `publish-pypi.yml` (tag → `ms1design/jolt` wheel to pypi.org via
  trusted publishing; idempotent).
- **Marketplace catalog**: one-line PR to `hacs/default` `integration`
  (alphabetical) — recipe + gates in `docs/release-setup.md § Phase C`.
  Never ship a release without green validate/ci on that tree.
- **Identity**: repo `ms1design/jolt`; manifest `documentation`/`issue_tracker`
  /`codeowners` and the `const.py` default manifest URL carry it — keep in
  sync. Package author: `Mieszko Syty <mieszko@ms1design.pl>`. Licensing is
  split (integration MIT, agent AGPL-3.0) — see `NOTICE`; README badge and
  License section state both.

## Conventions

- Integration domain/slug: **`jolt`** — every entity, service, and config entry keys under it.
- Releases: semver tags `v*`; `scripts/check-version.sh` enforces
  manifest `version` == agent `__version__` == tag on every lane.
  Translations: complete `translations/en.json`, no strings.json/Lokalise flow.
- Entity naming: `sensor.<device>_<metric>`; devices get `via_device` hub only if a
  shared coordinator exists (it does not — one entry per host).
- `manifest.json`: pin `requirements` with `==`; `integration_type: device`; `iot_class`
  reflects the chosen transport; run `hassfest` validation in CI — it is the gate.
- Translations: `strings.json` is the source; `translations/en.json` must mirror it.
- Keep `config_flow` minimal: host, port, auth; everything tunable goes in
  `OptionsFlow`.
- Coordinator: single poll cycle per entry; sensors read from coordinator data — no
  per-entity polling.
- No secrets in the repo; project docs and code stand alone with no references to
  internal workstream notes.

## Validation

```sh
python3 -m pytest tests/                 # unit tests
python3 -m script.hassfest --integration jolt   # if core checkout available; else CI action
ruff check custom_components tests && mypy custom_components
```

Current gate — **one venv, `.venv` at the repo root** (`scripts/dev-env.sh`;
integration lint/type config: `ruff.toml` / `mypy.ini`, agent config:
`client/pyproject.toml`):

```sh
.venv/bin/python -m pytest tests/        # HA 2026.12 suite (pytest-homeassistant pair)
.venv/bin/mypy                           # bare mypy from the repo root — mypy.ini pins the target
.venv/bin/ruff check custom_components tests conftest.py
.venv/bin/ruff format --check custom_components tests conftest.py
(cd client && ../.venv/bin/python -m pytest)   # agent suite — own config
.venv/bin/ruff check client                    # agent lint, root config
```

CI mirrors this via `requirements-dev.txt` (HA leg on python:3.14-slim; the
agent matrix additionally covers 3.10–3.14 — device floors: 3.10 JetPack 6 /
3.12 DGOS 7).

Coverage of the integration package (ratchet, not a gate):
`.venv/bin/python -m pytest tests/ --cov=custom_components/jolt --cov-report=term`.

## Notes

- `jtop` data comes from the `jetson_stats` package on each Jetson/DGX Spark; verify the
  supported server version range in `manifest.json` requirements and README.
- DGX Spark (GB10) support must be verified before claiming it in README.
