"""The committed broad-handler baseline must equal the counts in the tree.

The ratchet is a count per package. A baseline that has drifted upward still
passes (counts at or below it are green), so nothing would hold the number
that was actually measured — the same trap `.ruff_baseline` has
`test_ruff_baseline_matches_the_measured_count` for. This is that pin for
`scripts/broad_handler_baseline.json`.

To record a lower count, narrow the handlers and rerun
``scripts/broad_handler_ratchet.py``; to accept a higher one, that is new
debt and needs a reason in the commit message, not a silent edit.
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
_SCRIPT = _ROOT / "scripts" / "broad_handler_ratchet.py"
_spec = importlib.util.spec_from_file_location("broad_handler_ratchet", _SCRIPT)
assert _spec and _spec.loader
r = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(r)

_BASELINE = _ROOT / "scripts" / "broad_handler_baseline.json"


def test_baseline_equals_the_measured_counts() -> None:
    measured = r.count(_ROOT)
    committed = json.loads(_BASELINE.read_text(encoding="utf-8"))
    assert committed == measured, (
        "scripts/broad_handler_baseline.json disagrees with the tree "
        f"(measured {sum(measured.values())} handlers, committed "
        f"{sum(committed.values())}). Rerun scripts/broad_handler_ratchet.py to "
        "record a lower count; a higher one is new debt."
    )
