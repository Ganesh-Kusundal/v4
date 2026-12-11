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
# same commit (expected one-time change: W3A pipeline unification, when the
# protective-exit simulation starts firing in the supplied-engine journal).
EXPECTED_DIGESTS = {
    "trend": ("534ce11c3e42fbcd75585cf0d977156ea15338f3dd36c70033f8ada58368da70", 9),
    "gap-through-stop": (
        "7b0ef143ced853fb840b22447c7a96275a00152fa587211b8c9a94e47de44f4e",
        9,
    ),
    "circuit": ("72fdb954910dd0f8624c419d9c5087de8735d0c2505a2251e273a7f2255ec7c5", 9),
    "half-day": ("31b8485d9ff41f591503417377aa384030030a6202ecd4522fcfec7d15eada30", 9),
    "feed-drop": ("034c37da7e5d914f1704f0a35bb6ef59a711329c4d0eb390b25e12db3d24a30c", 9),
    "restart-mid-day": (
        "27dffb0b30016ffc40b696862c5aceb31f368c86172a28029f614e9e7171f782",
        10,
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
