"""T2 gate: the committed ``interfaces/contracts/schema.json`` matches the live app.

Regenerating in-test and comparing bytes means a route/model change that
forgets ``python -m tradex_interfaces.export_schema`` fails here instead of
drifting the generated TypeScript client (T3) away from the wire.
"""

from __future__ import annotations

from tradex_interfaces.export_schema import SCHEMA_PATH, render_schema


def test_schema_snapshot_matches() -> None:
    committed = SCHEMA_PATH.read_text(encoding="utf-8")
    regenerated = render_schema()
    assert committed == regenerated, (
        "interfaces/contracts/schema.json is stale; run "
        "`python -m tradex_interfaces.export_schema` and commit the result"
    )
