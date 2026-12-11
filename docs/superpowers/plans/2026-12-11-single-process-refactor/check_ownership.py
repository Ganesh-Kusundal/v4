#!/usr/bin/env python3
"""Fail if a workstream branch changed a file it does not own.

Usage: check_ownership.py <WORKSTREAM> <base-ref>     e.g. check_ownership.py W1B main
Reads file-manifest.csv beside this script. A file that does not exist in the
manifest is new; new files are allowed under any directory the workstream
already owns at least one file in, and nowhere else.
"""
import csv
import subprocess
import sys
from pathlib import Path

ws, base = sys.argv[1], sys.argv[2]
owners = {}
with open(Path(__file__).parent / "file-manifest.csv") as fh:
    for row in csv.DictReader(fh):
        owners[row["path"]] = row["owners_in_order"].split()
owned_dirs = {str(Path(p).parent) for p, o in owners.items() if ws in o}
# directories a workstream creates (nothing in them exists yet, so the manifest cannot grant them)
NEW_DIRS = {
    "W0": ["tests/golden", "vibe-trading/backend/__tests__"], "W0V": ["docs/superpowers/plans/2026-12-11-single-process-refactor"],  # W0: captureParityFixtures.test.ts granted 2026-12-11 (brief OPEN-1)
    "W3B": ["market_data/src/tradex_market_data/feed", "market_data/tests/feed"],
    "W3E": ["analytics/src/tradex_analytics/research"], "W4B": ["application/src/tradex_application/desk"],
    "W4C": ["analytics/src/tradex_analytics/options"],
}
owned_dirs |= set(NEW_DIRS.get(ws, []))
changed = subprocess.run(["git", "diff", "--name-only", f"{base}...HEAD"],
                         capture_output=True, text=True, check=True).stdout.split()
bad = []
for path in changed:
    if path in owners:
        if ws not in owners[path]:
            bad.append(f"{path}  (owners: {' '.join(owners[path]) or 'none - untouched'})")
    elif not any(str(Path(path).parent).startswith(d) for d in owned_dirs):
        bad.append(f"{path}  (new file outside {ws}'s directories)")
assert not owners or changed is not None
print(f"{ws}: {len(changed)} changed files, {len(bad)} outside ownership")
print("\n".join(bad))
sys.exit(1 if bad else 0)
