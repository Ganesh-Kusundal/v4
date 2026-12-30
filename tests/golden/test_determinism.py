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
# Re-pinned 2026-12-30, three causes (64364640 reproduces the previous pins exactly):
# - 3291f4bb, JSON v3 event codec: a naive journal timestamp revives as UTC-aware
#   (T09:15:00 -> T09:15:00+00:00), digits unchanged. Whether naive IST backtest
#   times should be labelled UTC is open; this pin does not settle it.
# - 800df495: strategy_id on risk/order/fill events is 'w0-golden-scripted', not None.
# - 77dc8023, default execution_policy="ohlc": the gap-through-stop protective exit
#   fills at 963.64 instead of 962.37.
EXPECTED_DIGESTS = {
    "trend": ("53a3d41b6e9e7f6bb455c75433faff9278d3b82c38af16d25fd48c41017e0d82", 13),
    "gap-through-stop": (
        "3c0125e9480156c2b0a1ee90cb0be6ef5b854dd26b1f5ebdf0c4a07ddd675466",
        18,
    ),
    "circuit": ("e844a92fa29e7be041516e86dff3445422602080c04f21ee394b0b2e9d8f9676", 13),
    "half-day": ("b701891713c0233668d9b0c14ad42ddfb8f94d0241966175ccf3d450e35da2a8", 13),
    "feed-drop": ("c4070eb4fd0294b9156b61ada0d8f1a3f8b3e1c8c5757dad06886d39298b4186", 13),
    "restart-mid-day": (
        "51990574d9dc91797b060b2c31194274ff9e42f7b573d59f45b7b8be476a0953",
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
