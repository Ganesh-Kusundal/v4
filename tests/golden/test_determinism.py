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
# W3A one-time move (wave 3b, 2026-12-12): digests re-pinned after the
# pipeline rewire. Reasons, all recorded per brief §8.5: (1) journal on in
# every mode — the run's own pipeline journals CashAccountInitialized and
# reservation lifecycle the supplied-engine path never emitted; (2) fees
# mandatory — fills now carry schedule fees; (3) mandatory limits +
# fail-closed cash (C6) — the supplied engine ran allow_negative_cash=True
# with no risk manager; (4) the protective-exit model now fires on the run
# bus (gap-through-stop: 9 -> 16 events, the stop-market exit journalled).
EXPECTED_DIGESTS = {
    "trend": ("8889162f41e86e0a612431a4c1605436b576fcb8f9bc263f91a66d33e2633832", 11),
    "gap-through-stop": (
        "346468ec17def01b9858d7e0997528b6a30169ecfcb7a11459ff2e712696a925",
        16,
    ),
    "circuit": ("7b3b68eb6c6182b5b2802fac417cf0dfa63c5f61959758400ca3ad2b080cedde", 11),
    "half-day": ("76007a2dee6421722679a90469806d223c5d54e310783d2ad1bc19ff46e226d7", 11),
    "feed-drop": ("7b607de3bdf3084b53aef5f3e621940046c584bbe9dcdf0036ed234ded41ce8b", 11),
    "restart-mid-day": (
        "97bd569e8e9dfc6524dd5d705f3bc0bacb28cec87419c5495bba9daa71af951d",
        12,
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
