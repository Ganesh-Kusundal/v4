"""Registry-level thread safety: family creation and scrape-time iteration.

The per-metric (series) locks were already sound; the registry-level family
dicts were not. Two races pinned here:

1. ``counter("x")`` from many threads at once is a check-then-act on the
   family dict: two threads can both miss, build two ``_Counter`` objects,
   and the loser orphaned carries its increments with it.
2. ``snapshot()`` / ``render_prometheus()`` / ``series_snapshot()`` iterate
   the live family dicts, so a ``/metrics`` scrape coinciding with first
   use of a new metric name raised ``RuntimeError: dictionary changed
   size during iteration``.

Both tests run with a tiny switch interval and a barrier start so the
races are exercised on (almost) every trial, and restore the interval
afterwards regardless of outcome.
"""

from __future__ import annotations

import sys
import threading

from tradex_observability.metrics import MetricsRegistry


def test_concurrent_counter_creation_keeps_every_increment() -> None:
    threads_n = 10
    incs_per_thread = 5
    trials = 200
    old_interval = sys.getswitchinterval()
    sys.setswitchinterval(1e-6)
    try:
        for trial in range(trials):
            reg = MetricsRegistry()
            barrier = threading.Barrier(threads_n)
            created_ids: list[int] = []
            errors: list[BaseException] = []

            def worker() -> None:
                try:
                    barrier.wait()
                    created_ids.append(id(reg.counter("x")))
                    for _ in range(incs_per_thread):
                        reg.counter("x").inc()
                except BaseException as exc:  # surfaced by the assert below
                    errors.append(exc)

            threads = [threading.Thread(target=worker) for _ in range(threads_n)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()

            assert errors == [], f"trial {trial}: worker raised {errors!r}"
            # One family object per name: a second object means increments
            # on the orphaned family are invisible to the registry.
            assert len(set(created_ids)) == 1, (
                f"trial {trial}: racing creation built "
                f"{len(set(created_ids))} distinct counter objects"
            )
            assert reg.counter("x").value() == threads_n * incs_per_thread, (
                f"trial {trial}: lost increments"
            )
    finally:
        sys.setswitchinterval(old_interval)


def test_concurrent_snapshot_and_render_while_creating_families() -> None:
    trials = 20
    creators_n = 4
    names_per_creator = 100
    old_interval = sys.getswitchinterval()
    sys.setswitchinterval(1e-6)
    try:
        for trial in range(trials):
            reg = MetricsRegistry()
            reg.counter("seed").inc()
            stop = threading.Event()
            barrier = threading.Barrier(creators_n + 2)
            errors: list[BaseException] = []

            def creator(offset: int) -> None:
                try:
                    barrier.wait()
                    for i in range(names_per_creator):
                        reg.counter(f"created_{trial}_{offset}_{i}").inc()
                        reg.gauge(f"gauge_{trial}_{offset}_{i}").set(1.0)
                        reg.histogram(f"hist_{trial}_{offset}_{i}").observe(0.1)
                except BaseException as exc:  # surfaced by the assert below
                    errors.append(exc)

            def reader() -> None:
                try:
                    barrier.wait()
                    while not stop.is_set():
                        reg.snapshot()
                        reg.series_snapshot()
                        reg.render_prometheus()
                        reg.get("seed")
                except BaseException as exc:  # surfaced by the assert below
                    errors.append(exc)

            creators = [
                threading.Thread(target=creator, args=(n,)) for n in range(creators_n)
            ]
            readers = [threading.Thread(target=reader) for _ in range(2)]
            for t in creators + readers:
                t.start()
            for t in creators:
                t.join()
            stop.set()
            for t in readers:
                t.join()

            assert errors == [], f"trial {trial}: scrape raced creation: {errors!r}"
    finally:
        sys.setswitchinterval(old_interval)
