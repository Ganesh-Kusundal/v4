#!/bin/sh
# The fast gates from quality-gate.yml, run before a push.
set -e
uv run --no-sync python scripts/ruff_ratchet.py
uv run --no-sync python scripts/mypy_ratchet.py
uv run --no-sync python scripts/broad_handler_ratchet.py --check scripts/broad_handler_baseline.json
uv run --no-sync lint-imports
uv run --no-sync python -m pytest tests -q
