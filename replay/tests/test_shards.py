"""W3F T1 — a sharded run hashes the same as the same work run serially.

The gate is the hash, so these tests are about the one way a split changes a
result: order. Completion order is not shard order, and a merge that follows
completion gives a different digest on a busy machine than on an idle one —
a result that reproduces only sometimes.

The shard bodies here are trivial on purpose (the runner does not know what a
shard computes); what is under test is the runner and the merge.
"""

from __future__ import annotations

import hashlib
import time

import pytest
from tradex_replay.shards import Shard, merged_digest, run_sharded


def _work(name: str, *, sleep: float = 0.0, size: int = 5) -> list[str]:
    def run() -> list[str]:
        if sleep:
            time.sleep(sleep)
        return [
            hashlib.sha256(f"{name}:{index}".encode()).hexdigest()[:8]
            for index in range(size)
        ]

    return Shard(name=name, run=run)


def test_sharded_hash_equals_single_process() -> None:
    # Later shards sleep less, so a completion-ordered merge would reorder.
    shards = [
        _work("a", sleep=0.03),
        _work("b", sleep=0.02),
        _work("c", sleep=0.0),
    ]

    serial = [shard.run() for shard in shards]
    sharded = run_sharded(shards, workers=3)

    assert merged_digest(shards, sharded) == merged_digest(shards, serial)
    assert sharded == serial


def test_results_come_back_in_shard_order_not_completion_order() -> None:
    shards = [_work("slow", sleep=0.05), _work("fast", sleep=0.0), _work("mid", sleep=0.02)]

    results = run_sharded(shards, workers=3)

    assert results[0][0] == hashlib.sha256(b"slow:0").hexdigest()[:8]
    assert results[1][0] == hashlib.sha256(b"fast:0").hexdigest()[:8]
    assert results[2][0] == hashlib.sha256(b"mid:0").hexdigest()[:8]


def test_a_running_twice_gives_the_same_digest() -> None:
    shards = [_work("a"), _work("b")]
    first = merged_digest(shards, run_sharded(shards, workers=2))
    second = merged_digest(shards, run_sharded(shards, workers=2))
    assert first == second


def test_shard_names_are_part_of_the_digest() -> None:
    left = [_work("a"), _work("b")]
    right = [_work("b"), _work("a")]

    assert merged_digest(left, run_sharded(left, workers=1)) != merged_digest(
        right, run_sharded(right, workers=1)
    )


def test_a_failing_shard_propagates() -> None:
    def boom() -> None:
        raise RuntimeError("shard blew up")

    shards = [_work("a"), Shard(name="bad", run=boom)]

    with pytest.raises(RuntimeError, match="shard blew up"):
        run_sharded(shards, workers=2)


def test_a_partial_run_has_no_digest() -> None:
    shards = [_work("a"), _work("b")]

    with pytest.raises(ValueError, match="partial run"):
        merged_digest(shards, [_work("a").run()])


@pytest.mark.parametrize("bad", ["", "   "])
def test_a_shard_needs_a_name(bad: str) -> None:
    with pytest.raises(ValueError, match="non-empty"):
        Shard(name=bad, run=lambda: None)


def test_no_shards_is_an_empty_run() -> None:
    assert run_sharded([], workers=4) == []


def test_workers_must_be_positive() -> None:
    with pytest.raises(ValueError, match="at least 1"):
        run_sharded([_work("a")], workers=0)


def test_one_worker_matches_many() -> None:
    shards = [_work("a"), _work("b"), _work("c")]
    assert merged_digest(shards, run_sharded(shards, workers=1)) == merged_digest(
        shards, run_sharded(shards, workers=4)
    )
