"""W0 determinism gate: a golden day hashes identically twice, in-process
and across a process restart (master §5 W0 T2; corrections R11).

``test_hash_survives_process_restart`` re-runs the harness in a fresh
subprocess, because in-process repetition cannot catch wall-clock or
module-state leakage: a hash that only matches because the second run
reused the first run's state is not an oracle.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tests.golden.harness import JournalDigest, run_golden_day  # noqa: E402

DAY = "trend"


def test_same_day_same_hash_twice() -> None:
    first = run_golden_day(DAY, driver="backtest")
    second = run_golden_day(DAY, driver="backtest")

    assert isinstance(first, JournalDigest)
    assert first.events > 0, "golden day produced an empty journal"
    assert first.sha256 == second.sha256
    assert first.events == second.events


def test_hash_survives_process_restart() -> None:
    in_process = run_golden_day(DAY, driver="backtest")

    env = dict(os.environ)
    pythonpath = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = f"{REPO_ROOT}{os.pathsep}{pythonpath}" if pythonpath else str(REPO_ROOT)
    proc = subprocess.run(
        [
            sys.executable,
            "-c",
            "from tests.golden.harness import run_golden_day; "
            f"print(run_golden_day({DAY!r}, driver='backtest').sha256)",
        ],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )

    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == in_process.sha256


# Pinned digests (INT, wave-0 review): the stop condition "a golden hash
# changes without a listed reason" is only enforceable if the expected
# hashes live in the suite. Update these ONLY with a written reason in the
# same commit.
#
# W3A fix-round move (wave 3b follow-up): ScreenEvaluated + ScanCompleted
# stage events are now journalled at pipeline build (+2 events/segment;
# restart-mid-day +4 for two segments), hashes re-pinned for that reason.
#
# W3A one-time move (wave 3b, 2026-12-12): digests re-pinned after the
# pipeline rewire. Reasons, all recorded per brief §8.5: (1) journal on in
# every mode — the run's own pipeline journals CashAccountInitialized and
# reservation lifecycle the supplied-engine path never emitted; (2) fees
# mandatory — fills now carry schedule fees; (3) mandatory limits +
# fail-closed cash (C6) — the supplied engine ran allow_negative_cash=True
# with no risk manager; (4) the protective-exit model now fires on the run
# bus (gap-through-stop: 9 -> 16 events, the stop-market exit journalled).
# W3G (wave 6, 2026-12-12): digests re-pinned because fills now carry the model
# that produced them. Every scenario keeps its event COUNT (13/18/13/13/13/16) —
# only the fill payload moved: `Fill.fill_model` was declared nullable by W2A and
# left empty, and the harness hashes a nullable field only while it is None. So
# this is a label arriving, not a behaviour change; a price or quantity change
# would have moved the counts or a PnL assertion too.
EXPECTED_DIGESTS = {
    "trend": ("59f3674f94607bc130c9ceb7c49e354fe13186b800649935f1c526446007c0ba", 13),
    "gap-through-stop": (
        "a17328f85a21b496db70c3ee624577b34eb4b89d9aca107052afeb3efd3ccd63",
        18,
    ),
    "circuit": ("5b50483602a09db0525e0bc5b8fefc8bce2f33ce63c6fc2f7d032abc9e2a5e0c", 13),
    "half-day": ("455c64948cae9d214e66111ef54d9422485a155c292a879216e35e055287c886", 13),
    "feed-drop": ("8f4128e399fecb470c43badc27817b09b6fdaaf03e0754210ec115330170bafb", 13),
    "restart-mid-day": (
        "716cb50d9e932db1c7a1adf20945567daf035800c1c27334d07153721b86f531",
        16,
    ),
}


def test_golden_digests_are_pinned() -> None:
    for name, (sha256, events) in EXPECTED_DIGESTS.items():
        digest = run_golden_day(name, driver="backtest")
        assert digest.sha256 == sha256, f"{name}: digest drifted from pin"
        assert digest.events == events, f"{name}: event count drifted from pin"


def test_all_golden_days_produce_digests() -> None:
    days_dir = REPO_ROOT / "tests" / "golden" / "days"
    names = sorted(p.stem for p in days_dir.glob("*.json"))
    assert names == [
        "circuit",
        "feed-drop",
        "gap-through-stop",
        "half-day",
        "restart-mid-day",
        "trend",
    ]
    for name in names:
        digest = run_golden_day(name, driver="backtest")
        assert digest.events > 0, f"{name}: empty journal"
