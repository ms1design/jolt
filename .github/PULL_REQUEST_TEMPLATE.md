<!-- One topic per PR. Keep the subject lowercase-plain (repo convention). -->

## What

<!-- What changes, in one paragraph. The "why" belongs in the subject's context or an issue link. -->

## How I know it works

<!-- The gate that proves it: which suite covers it, or the manual repro on which board. -->

- [ ] Gates green — `.venv/bin/python -m pytest tests/`, agent suite, `ruff check` + `format --check`, `mypy`
- [ ] No secrets or machine-specific values committed (placeholders per `docs/release-setup.md`)
