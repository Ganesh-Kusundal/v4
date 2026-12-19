"""Deterministic shard runner (W3F T1, wave 6).

A research run over a year of one-minute bars is dominated by the per-bar work
of the pipeline, not by I/O. Splitting that work is the only way a grid or a
walk-forward sweep finishes inside a session, but a split that is not
deterministic is worse than a slow run: two results labelled with the same
spec would disagree, and re-running to check which is right is exactly the
cost the split was meant to remove.

ponytail: ``run_sharded`` uses a thread pool, not processes. CPU-bound Python
bar work barely parallelises under the GIL — the win here is overlapping I/O
(lake reads, report writes) and keeping results deterministic, not raw speed.
Upgrade path: ``ProcessPoolExecutor`` once shards are picklable (top-level
functions, not closures).

So the primitive here is small on purpose:

* a :class:`Shard` is one *independent* unit of work — its own journal, its own
  capital, its own fill source — and it returns whatever the caller wants
  compared;
* :func:`run_sharded` runs them with at most *workers* threads and returns the
  results **in shard order**, never in completion order;
* :func:`merged_digest` folds them into one hash, again in shard order.

The contract that makes the hash equal a single process is independence. This
module does not simulate a shared book across shards, because it cannot: cash,
risk limits and per-strategy baselines are process state, so two shards of one
shared-cash backtest would each fill against their own cash and the merged
result would be a claim about a portfolio that never existed. A caller that
needs one shared book must run one shard. A caller with a symbol-independent,
own-capital unit (a per-day walk-forward window, a per-symbol sweep) gets a
deterministic split and the same hash it would have got serially.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True, slots=True)
class Shard:
    """One independent unit of work: its own journal, its own capital.

    ``name`` is not decoration — it is part of the merged digest, so two shards
    that swap names produce a different hash rather than the same one.
    """

    name: str
    run: Callable[[], Any]

    def __post_init__(self) -> None:
        if not self.name or not self.name.strip():
            raise ValueError("a shard must have a non-empty name")
        if not callable(self.run):
            raise ValueError(f"shard {self.name!r}: run must be callable")


def run_sharded(shards: Sequence[Shard], *, workers: int = 1) -> list[Any]:
    """Run every shard, returning results in shard order.

    *workers* bounds the thread pool (``1`` runs serially). A shard that raises
    propagates its exception and the remaining shards' results are discarded —
    a partial merge is a result that looks complete, which is the failure this
    whole module exists to avoid.
    """
    if workers < 1:
        raise ValueError("workers must be at least 1")
    if not shards:
        return []
    if workers == 1 or len(shards) == 1:
        return [shard.run() for shard in shards]
    with ThreadPoolExecutor(max_workers=min(workers, len(shards))) as pool:
        futures = [pool.submit(shard.run) for shard in shards]
        # ``f.result()`` in submission order is what makes the merge
        # deterministic: the pool's completion order never reaches the caller.
        return [future.result() for future in futures]


def _canonical(value: Any) -> Any:
    """Reduce one shard result to something hashable.

    A result may be a journal digest, a list of trade records, or a summary
    mapping — the runner does not know or care. Dataclass-like results use
    their declared fields when they expose them, mappings keep their keys, and
    anything else is rendered by ``repr``. Two results that print the same hash
    the same way, which is the property the gate needs.
    """
    fields = getattr(value, "__dataclass_fields__", None)
    if fields is not None:
        return {
            name: _canonical(getattr(value, name))
            for name in fields
            if name != "shard"
        }
    if isinstance(value, dict):
        return {str(key): _canonical(item) for key, item in sorted(value.items())}
    if isinstance(value, (list, tuple)):
        return [_canonical(item) for item in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return repr(value)


def merged_digest(shards: Sequence[Shard], results: Sequence[Any]) -> str:
    """Fold shard results into one sha256, in shard order."""
    if len(shards) != len(results):
        raise ValueError(
            f"{len(results)} results for {len(shards)} shards: a partial run has "
            "no digest"
        )
    payload = json.dumps(
        [
            {"shard": shard.name, "result": _canonical(result)}
            for shard, result in zip(shards, results, strict=True)
        ],
        sort_keys=True,
        default=str,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


__all__ = ["Shard", "merged_digest", "run_sharded"]
