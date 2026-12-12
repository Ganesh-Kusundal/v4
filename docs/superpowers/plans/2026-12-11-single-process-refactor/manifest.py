#!/usr/bin/env python3
"""Assign every tracked file to the workstreams allowed to change it.

Usage: manifest.py [--check]   (run from the repo root; reads tracked and untracked files)
Writes file-manifest.csv and dir-summary.md beside this script.
First matching rule wins. A file may have several owners only if they are in
different waves; --check fails when two owners of one file share a wave.
"""
import csv
import subprocess
import sys
from collections import Counter, defaultdict
from pathlib import Path

HERE = Path(__file__).parent
WAVE = {"W0": "0", "W0V": "0", "W1A": "1", "W1B": "1", "W1C": "1", "W1D": "1", "W1E": "1",
        "W2A": "2a", "W2B": "2b", "W2C": "2b", "W2D": "2b",
        "W3B": "3a", "W3A": "3b", "W3C": "3c", "W3D": "3c", "W3E": "6", "W3F": "6", "W3G": "6",  # D8: platform features run after the refactor
        "W4A": "4a", "W4B": "4a", "W4C": "4a", "W4D": "4a", "W4E": "4b", "W4F": "4c",
        "W5A": "5", "W5B": "5", "W5D": "5",  # D9: W5C (moving tests) dropped
        "W6A": "6"}  # D8: derivatives, own sub-plan; registered by INT before wave 6 (W6A OPEN 1)
# INT (the integrator) runs alone between waves, so it never conflicts.
I = "interfaces/src/tradex_interfaces/"
R = "runtime/src/tradex_runtime/"
G = "gateway/src/tradex_gateway/"
V = "vibe-trading/"
# (prefix, owners, final action). Longest/most specific first within an area.
RULES = [
    # --- wiring files: integrator only
    ("pyproject.toml", "INT", "modify"), ("uv.lock", "INT", "modify"), ("conftest.py", "INT", "modify"),
    (I + "fastapi_app.py", "INT W3D W4F", "modify"), (I + "cli.py", "INT", "modify"),
    (".github/", "INT", "modify"), (".pre-commit-config.yaml", "INT", "modify"),
    (".ruff_baseline", "INT", "modify"), (".mypy_baseline", "INT", "modify"),
    ("tests/golden/", "W0", "modify"), ("tests/domain/", "W2A", "modify"), ("tests/", "INT", "modify"),
    # --- node service and UI
    (V + "backend/__tests__/captureParityFixtures.test.ts", "W0", "modify"),  # INT ruling 2026-12-11 (W0 brief OPEN-1)
    (V + "backend/", "W1C W4F", "delete"),
    (V + "frontend/lib/indicators.ts", "W4E", "delete"), (V + "frontend/lib/tearsheet.ts", "W4E", "delete"),
    (V + "frontend/pages/IntradayEdge.tsx", "W1C W4E", "modify"), (V + "frontend/lib/api.ts", "W1C W4E", "modify"),
    (V + "frontend/components/common/ConfirmDialog.tsx", "W4E", "delete"),
    (V + "frontend/", "W4E", "modify"), (V + "shared/", "W4A W4E", "modify"),
    (V + "public/", "", "untouched"), (V + "server.ts", "W4F", "delete"),
    (V, "W4F", "modify"),
    # --- gateway: feed/history move into market_data; the service shell is deleted
    (G + "routes/", "W4F", "delete"), (G + "app.py", "W3B W4F", "delete"), (G + "__main__.py", "W4F", "delete"), (G + "auth.py", "W4F", "delete"),
    (G + "cli.py", "W4F", "delete"), (G + "models.py", "W4F", "delete"), (G + "__init__.py", "W4F", "delete"),
    (G, "W3B", "move"), ("gateway/tests/test_auth.py", "W4F", "delete"), ("gateway/tests/", "W3B W4F", "move"), ("gateway/", "W4F", "delete"),
    # --- core packages
    ("domain/src/tradex_domain/events.py", "W1A W2A", "modify"),
    ("domain/src/tradex_domain/order_id.py", "W2A", "delete"), ("domain/src/tradex_domain/fill_references.py", "W2A", "delete"),
    ("domain/src/tradex_domain/fill_fingerprint.py", "W2A", "delete"),
    ("domain/", "W2A", "modify"),
    ("config/src/tradex_config/env.py", "W1A W2D", "modify"), ("config/src/tradex_config/broker_limits.py", "W1D W2D", "modify"), ("config/", "W2D", "modify"),
    ("execution/src/tradex_execution/engine.py", "W1A W3B W3C W5B", "modify"),  # INT 2026-12-11: W3C adds the entries-need-OPEN gate; W3B repoints FeedReady
    ("execution/src/tradex_execution/risk.py", "W1A W2D", "modify"),
    ("execution/src/tradex_execution/fill_sources.py", "W1A W3A W3G W5B", "modify"),
    ("execution/src/tradex_execution/slippage.py", "W1A W3G W5B", "modify"), ("execution/src/tradex_execution/sqlite_event_store.py", "W1A W3B W5B", "modify"),
    ("execution/src/tradex_execution/research_run_store.py", "W3A", "modify"), ("execution/", "W1A W5B", "modify"),
    ("brokers/", "W1D W5B", "modify"),
    # W6A (derivatives, D8): the contract key and the lake partition are its own files; the
    # cross-instrument read is added to the existing view (INT registration, W6A OPEN 1).
    # These come before the directory rules because the first match wins, and W6A is wave 6
    # while W3F already owns wave 6 in market_data — a prefix rule would collide.
    ("market_data/src/tradex_market_data/derivatives.py", "W6A", "create"),
    ("market_data/tests/test_derivatives.py", "W6A", "create"),
    ("strategy/src/tradex_strategy/core/views.py", "W2C W5B W6A", "modify"),
    ("strategy/tests/test_market_view_at.py", "W6A", "create"),
    ("market_data/", "W1B W3B W3F", "modify"),
    ("analytics/src/tradex_analytics/goldens/", "W2B", "delete"), ("analytics/src/tradex_analytics/sensitivity.py", "W2B", "delete"),
    ("analytics/tests/test_sensitivity.py", "W2B", "delete"), ("analytics/", "W2B W3E W4C", "modify"),
    ("strategy/", "W2C W5B", "modify"),
    ("reactive/", "W5B", "modify"),
    ("observability/tests/test_deploy_artifacts.py", "W4F W5A", "modify"), ("observability/", "W5A", "modify"),
    ("httputil/", "", "untouched"),  # D10: stays while core auth (untouched) imports tradex_http
    ("application/", "W3A W4B", "modify"),
    ("replay/src/tradex_replay/monte_carlo.py", "W3A", "delete"), ("replay/tests/test_monte_carlo.py", "W3A", "delete"),
    ("replay/", "W3A W3F", "modify"),
    (R + "market_feed.py", "W3B", "delete"), (R + "feed_monitor.py", "W3B", "move"),
    (R + "feed_recovery.py", "W3B", "move"), (R + "feed_supervisor.py", "W3B", "move"),
    (R + "bar_aggregator.py", "W3B", "move"), (R + "tape_recorder.py", "W3B", "move"),
    (R + "session_close.py", "W3C", "modify"), (R + "master_lifecycle.py", "W3C", "modify"),
    (R + "reconciliation_monitor.py", "W3C", "modify"),
    (R + "startup.py", "W1A W3B W3A W3C", "modify"), (R + "session_impl.py", "W3A W3C", "modify"),
    (R + "paper_book_fill_source.py", "W3A W3G", "move"),
    (R + "environments.py", "W3A", "delete"), (R + "context.py", "W3A", "delete"), (R + "feed_integrity.py", "W3B", "move"), (R + "clocks.py", "W3A", "delete"),
    ("runtime/", "W3A W5B", "modify"),
    (I + "auth/", "", "untouched"),  # D10: left in place, unconfigured
    (I + "agent/tools.py", "W1E W4D", "modify"), (I + "agent/schemas.py", "W1E W4D", "modify"),  # INT ruling 2026-12-11: W1E T4 needs schemas in wave 1
    (I + "cli_lake.py", "W1B", "modify"),  # INT ruling 2026-12-11: W1B creates cli_lake.py (T3)
    (I + "agent/", "W4D", "modify"),
    (I + "routes/stream.py", "W3D W4F", "modify"), (I + "replay_guard.py", "W1E W3D W4A", "modify"),
    (I + "routes/orders.py", "W1E W3D W4A", "modify"), (I + "routes/_market_helpers.py", "W1E W3B W4A", "modify"), (I + "routes/agent.py", "W1E W4D", "modify"), (I + "routes/stream_indicators.py", "W3D", "modify"),
    (I + "contracts.py", "W1E W3D W4A", "modify"), (I + "models.py", "W3D W4A", "modify"),
    ("interfaces/", "W1E W4A", "modify"),
    ("services/duckdb-analytics/", "W4D", "modify"),
    # --- tests that live away from their package follow the package owner, then move
    ("trading/tests/execution/", "W1A W2D", "modify"), ("trading/tests/analytics/", "W2B", "modify"),
    ("trading/tests/strategy/", "W2C", "modify"), ("trading/tests/replay/", "W3A", "modify"),
    ("trading/tests/parity/", "W3A", "modify"), ("trading/tests/runtime/", "W3B W3A W3C", "modify"),
    ("trading/tests/application/", "W3A", "modify"), ("trading/tests/interface/", "W1E W4A W4F", "modify"),
    ("trading/tests/datalake/", "W1B W3B", "modify"), ("trading/tests/contracts/", "INT", "modify"),
    ("trading/tests/sdk/", "W3A", "modify"), ("trading/tests/reactive/", "W5B", "modify"),
    ("trading/tests/scripts/", "W1B", "modify"), ("trading/tests/integration/", "INT", "modify"),
    ("trading/tests/", "INT", "modify"),
    ("trading/scripts/seed_e2e_datalake.py", "W1B", "modify"), ("trading/scripts/", "W1B", "delete"), ("trading/", "", "untouched"),
    # --- root scripts
    ("scripts/backfill_gap.py", "W1B", "delete"), ("scripts/sync_icicilife.py", "W1B", "delete"),
    ("scripts/check_icici_isin.py", "W1B", "delete"), ("scripts/check_icicipruli_master.py", "W1B", "delete"),
    ("scripts/investigate_icicipruli.py", "W1B", "delete"),
    ("scripts/ruff_ratchet.py", "W5B", "modify"), ("scripts/mypy_ratchet.py", "W5B", "modify"),
    ("scripts/predeploy_gate.sh", "INT", "modify"), ("scripts/coverage_floors.py", "INT", "modify"),
    ("scripts/dev_stack.sh", "INT", "modify"),
    ("scripts/", "", "untouched"),
    # --- docs and everything out of scope
    ("docs/", "W5D", "modify"), ("README.md", "W5D", "modify"), ("CLAUDE.md", "W5D", "modify"),
    ("deploy/Dockerfile", "INT", "modify"), ("deploy/", "", "untouched"), ("benchmarks/", "", "untouched"), ("Dependencies/", "", "untouched"),
    ("data/", "", "untouched"), ("openalgo-charts.pin", "", "untouched"), ("skills-lock.json", "", "untouched"),
    ("node_modules/", "", "untouched"), ("skills/", "", "untouched"), ("recent-changes.diff", "", "untouched"),
    (".", "", "untouched"),
]


def classify(path: str) -> tuple[str, str]:
    for prefix, owners, action in RULES:
        if path == prefix or path.startswith(prefix):
            return owners, action
    return "UNASSIGNED", "unassigned"


TEST_HOME = {"execution": "execution/tests/", "analytics": "analytics/tests/", "strategy": "strategy/tests/",
             "replay": "replay/tests/", "parity": "replay/tests/parity/", "runtime": "runtime/tests/",
             "application": "application/tests/", "interface": "interfaces/tests/", "datalake": "market_data/tests/",
             "contracts": "tests/contracts/", "sdk": "runtime/tests/sdk/", "reactive": "reactive/tests/",
             "scripts": "market_data/tests/scripts/", "integration": "tests/integration/"}
FEED = "market_data/src/tradex_market_data/feed/"
LAYER = {"domain": "domain", "brokers": "data", "market_data": "data", "gateway": "data",
         "analytics": "strategy", "strategy": "strategy", "execution": "execution",
         "replay": "application", "runtime": "application", "application": "application",
         "interfaces": "presentation", "services": "presentation", "vibe-trading": "ui",
         "config": "support", "reactive": "support", "observability": "support", "httputil": "support",
         "docs": "docs"}


MD = "market_data/src/tradex_market_data/"
OVERRIDE = {  # path: (target, note) - from the per-file checks in verify/
    G + "brokers.py": (FEED + "broker_runtime.py", "split: session boot half merges into runtime/data_only.py"),
    G + "budget.py": (MD + "budget.py", ""), G + "cache.py": (MD + "cache.py", ""),
    G + "config.py": (MD + "config.py", "split: host/port/api-key/rate-limit fields deleted"),
    G + "directory.py": (MD + "directory.py", "needs instrument_from_id in domain first (W2A)"),
    G + "errors.py": (MD + "errors.py", "split: auth/rate-limit errors deleted; HTTP mapping to interfaces"),
    G + "expired.py": (MD + "expired.py", ""),
    G + "feed_supervisor.py": (FEED + "rebalance_actor.py", "class renamed; chooses a broker, not the order gate"),
    G + "fundamentals.py": (MD + "fundamentals/service.py", ""), G + "history.py": (MD + "history.py", ""),
    G + "live.py": (FEED + "hub.py", "after the aggregator has moved"),
    G + "market.py": (MD + "quotes.py", "split: wire serializers to interfaces"),
    G + "news.py": (MD + "news.py", ""), G + "yahoo.py": (MD + "yahoo.py", ""),
    G + "portfolio.py": ("runtime/src/tradex_runtime/broker_portfolio.py", "OWNER DECISION: or delete if the desk reads the journal book"),
    R + "feed_monitor.py": (FEED + "monitor.py", "split: OrderStreamWatchdog stays in runtime"),
    R + "feed_recovery.py": (FEED + "recovery.py", "ParquetHistoryProvider replaced by HistoryService"),
    R + "feed_supervisor.py": (FEED + "readiness.py", "THE ORDER GATE (execution/engine.py:706): move and rename, never delete"),
    R + "bar_aggregator.py": (MD + "aggregator.py", "BarFrame to domain; keep old module path as alias in the journal allowlist"),
    R + "tape_recorder.py": (FEED + "tape.py", ""),
    R + "feed_integrity.py": (FEED + "integrity.py", ""),
    R + "replay_controller.py": (R + "replay_controller.py", "becomes ReplayRun (W3A T3)"),
    R + "paper_book_fill_source.py": ("execution/src/tradex_execution/paper_book_fill_source.py", ""),
    R + "market_feed.py": ("", "merge into feed/service.py, then delete"),
    "trading/tests/strategy/test_registry.py": ("strategy/tests/test_registry_trading.py", "merge with existing test_registry.py"),
}


def target(path: str, action: str) -> str:
    # W3B-landed shims: old-path sys.modules re-exports of already-moved
    # files. They die at 4c with the gateway shell, so they own no target
    # (otherwise they collide with the real moved files at their targets).
    try:
        _head = (HERE.parents[3] / path).read_text(encoding="utf-8")[:600]
    except (OSError, UnicodeDecodeError):
        _head = ""
    if "INT removes the shim" in _head and "stays in runtime" in _head:
        return path  # partial split: watchdog half stays, monitors moved
    if "Shim (W3B" in _head or "INT removes the shim" in _head:
        return ""
    if path in OVERRIDE:
        return OVERRIDE[path][0]
    """Where the file ends up. Rule-derived; exceptions are listed in verify/*.md and applied here."""
    if action == "delete":
        return ""
    if action != "move":
        return path
    if path.startswith("trading/tests/"):
        rest = path[len("trading/tests/"):]
        area, _, tail = rest.partition("/")
        return TEST_HOME[area] + tail if tail and area in TEST_HOME else "tests/" + rest
    if path.startswith(G):
        return FEED + path[len(G):]
    if path.startswith("gateway/tests/"):
        return "market_data/tests/feed/" + path[len("gateway/tests/"):]
    if path.startswith(R):
        return FEED + path[len(R):]
    return path


def layer(tgt: str) -> str:
    if not tgt:
        return "-"
    parts = tgt.split("/")
    if "tests" in parts or "__tests__" in parts or parts[0] == "trading":
        return "test"
    return LAYER.get(parts[0], "-")


def main() -> int:
    # tracked plus untracked-but-not-ignored, so files a previous session left uncommitted are covered
    files = subprocess.run(["git", "ls-files", "--cached", "--others", "--exclude-standard"],
                           capture_output=True, text=True, check=True).stdout.split("\n")
    files = sorted({f for f in files if f})
    rows, conflicts, by_dir, by_ws = [], [], defaultdict(Counter), Counter()
    for f in files:
        owners, action = classify(f)
        waves = [WAVE[o] for o in owners.split() if o in WAVE]
        if len(waves) != len(set(waves)):
            conflicts.append((f, owners))
        tgt = target(f, action)
        rows.append((f, owners, action, " ".join(waves), tgt, layer(tgt), OVERRIDE.get(f, ("", ""))[1]))
        parts = f.split("/")
        by_dir["/".join(parts[:3]) if len(parts) > 3 else "/".join(parts[:-1]) or "(root)"][(owners or "-", action)] += 1
        for o in owners.split():
            by_ws[o] += 1
    with open(HERE / "file-manifest.csv", "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["path", "owners_in_order", "final_action", "waves", "target_path", "target_layer", "note"])
        w.writerows(rows)
    with open(HERE / "dir-summary.md", "w") as fh:
        fh.write("| Directory (depth 3) | Files | Owners in order | Final action |\n|---|---|---|---|\n")
        for d in sorted(by_dir):
            for (owners, action), n in sorted(by_dir[d].items()):
                fh.write(f"| `{d}` | {n} | {owners} | {action} |\n")
    paths = {r[0] for r in rows}
    seen = Counter(r[4] for r in rows if r[4])
    dup = sorted(t for t, n in seen.items() if n > 1) + sorted(r[4] for r in rows if r[2] == "move" and r[4] != r[0] and r[4] in paths)
    acts = Counter(r[2] for r in rows)
    print(f"files={len(files)} actions={dict(acts)} unassigned={acts.get('unassigned', 0)}")
    print("files per workstream:", dict(sorted(by_ws.items())))
    print(f"same-wave conflicts={len(conflicts)}", conflicts[:10])
    print(f"target collisions={len(dup)}", dup[:10])
    return 1 if ("--check" in sys.argv and (conflicts or dup or acts.get("unassigned"))) else 0


if __name__ == "__main__":
    sys.exit(main())
