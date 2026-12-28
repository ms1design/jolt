#!/usr/bin/env bash
# changed-areas.sh — map changed repo paths (stdin) to CI job areas.
#
# Writes GitHub-Actions output lines (key=true/false) for the path-scoped
# jobs. Keeping the classification in one tested script stops the workflows
# from drifting into "run everything" or silently untested areas.
#
# Areas:
#   integration  integration tests + repo-contract checks (tests/test_ci_assets
#                also reads README/NOTICE/.github etc., so those count)
#   agent        on-device agent suite (client/ + its schema contract)
#   frontend     dashboard-card build/lint/tests (card source + embedded copy)
#   marketplace  hassfest + HACS validation (integration metadata only)
#   lint         ruff + translation mirror (Python sources / ruff config)
set -euo pipefail

integration=false
agent=false
frontend=false
marketplace=false
lint=false

while IFS= read -r path || [[ -n "$path" ]]; do
    [[ -z "$path" ]] && continue
    case "$path" in
        client/* | schema/*) agent=true ;;
    esac
    case "$path" in
        frontend/* | custom_components/jolt/www/*) frontend=true ;;
    esac
    case "$path" in
        custom_components/* | tests/* | blueprints/* | scripts/* | ci/* \
            | hacs.json | requirements-dev.txt | conftest.py | pytest.ini \
            | mypy.ini | ruff.toml | README.md | SECURITY.md | NOTICE \
            | LICENSE | CITATION.cff | CONTRIBUTING.md | AGENTS.md \
            | .github/* | client/pyproject.toml | client/jolt_agent/__init__.py \
            | client/LICENSE | frontend/package.json)
            integration=true
            ;;
    esac
    case "$path" in
        custom_components/* | hacs.json | README.md | LICENSE \
            | .github/workflows/validate.yml)
            marketplace=true
            ;;
    esac
    case "$path" in
        custom_components/* | tests/* | client/* | conftest.py | ruff.toml)
            lint=true
            ;;
    esac
done

printf 'integration=%s\nagent=%s\nfrontend=%s\nmarketplace=%s\nlint=%s\n' \
    "$integration" "$agent" "$frontend" "$marketplace" "$lint"
