"""Evicted streams must purge their replay run spaces (audit S8).

``StreamRegistry.register_run`` keeps ``_runs[run_id] -> serializer`` alive for
the life of the process and ``StreamSerializer`` keeps every ``run:<id>`` space
it ever stamped — buffers of deep-copied frames (up to ``buffer_frames`` per
run), per-space seq heads, and tap payloads. Nothing removed them: an evicted
stream's run state leaked for the life of the process, though a dead
serializer can never be resumed again.

The contract pinned here: after ``evict``, no ``_runs`` entry maps to the
evicted stream's serializer, and that serializer holds no ``run:*`` state —
while its live spaces survive untouched.
"""

from __future__ import annotations

from unittest.mock import MagicMock

from tradex_interfaces.routes.stream_registry import StreamRegistry
from tradex_interfaces.routes.stream_serializer import StreamSerializer


def _quote_frame() -> dict:
    return {"type": "quote", "instrument": "NSE:RELIANCE", "ltp": "100"}


def _registry_with_run_stream(
    run_id: str = "abc",
):
    """A registry holding one evictable stream with a stamped run space.

    ``get_or_create`` wires ``serializer.on_run_space`` to ``register_run``,
    so stamping a ``run_id`` payload registers the space exactly the way the
    replay path does.
    """
    registry = StreamRegistry(detach_grace_seconds=120.0)
    stream, _created = registry.get_or_create("s1", outbound_max=16)
    serializer = stream.serializer
    # a live frame first: the live space must survive eviction
    serializer.stamp(_quote_frame(), default_stream="s1")
    # then a run frame: on_run_space registers run_id -> serializer
    serializer.stamp(
        {"type": "replay-started", "run_id": run_id}, default_stream="s1"
    )
    return registry, stream, serializer, run_id


def test_evict_purges_run_space() -> None:
    registry, stream, serializer, run_id = _registry_with_run_stream()
    stream_id = stream.stream_id
    assert f"run:{run_id}" in serializer._buffers  # a run frame was stamped
    assert registry._runs.get(run_id) is serializer

    registry.evict(stream_id)

    assert run_id not in registry._runs
    assert not [s for s in serializer._buffers if s.startswith("run:")]
    # the seq head dies with the space (a fresh run restarts at seq 1)
    assert f"run:{run_id}" not in serializer._seq
    # the run space's tap payloads die with it too
    assert not [k for k in serializer._tap if str(k[0]).startswith("run:")]


def test_evict_keeps_the_live_space() -> None:
    registry, stream, serializer, _run_id = _registry_with_run_stream()

    registry.evict(stream.stream_id)

    # the live stream's frames are untouched: resume for it is gone, but the
    # purge must not eat spaces that are not run spaces
    assert list(serializer._buffers) == ["s1"]
    assert serializer.head("s1") == 1
    assert [f["seq"] for f in serializer.buffered_since("s1", 0)] == [1]


def test_grace_timer_eviction_purges_run_space() -> None:
    """The normal detach path (grace timer) purges too, not just direct evict."""
    from tradex_interfaces.routes.stream_registry import StreamRegistry as _R

    class _ManualScheduler:
        def __init__(self) -> None:
            self.calls: list[tuple[float, object]] = []

        def __call__(self, delay, cb):
            handle = MagicMock()
            self.calls.append((delay, cb))
            return handle

    sched = _ManualScheduler()
    registry = _R(detach_grace_seconds=5.0, scheduler=sched)
    stream, _created = registry.get_or_create("s1", outbound_max=16)
    serializer = stream.serializer
    serializer.stamp(
        {"type": "replay-started", "run_id": "r-9"}, default_stream="s1"
    )
    registry.attach(stream)
    registry.attach(stream)
    registry.detach(stream)
    registry.detach(stream)
    assert registry.get("s1") is stream  # retained during grace

    delay, fire = sched.calls[0]
    assert delay == 5.0
    fire()  # the grace timer fires the eviction

    assert registry.get("s1") is None
    assert "r-9" not in registry._runs
    assert not [s for s in serializer._buffers if s.startswith("run:")]


def test_purge_run_spaces_is_a_noop_without_run_spaces() -> None:
    serializer = StreamSerializer()
    serializer.stamp(_quote_frame(), default_stream="live-1")

    serializer.purge_run_spaces()

    assert list(serializer._buffers) == ["live-1"]
    assert serializer.head("live-1") == 1


def test_purge_leaves_other_serializers_registered() -> None:
    """Only the evicted stream's run entries go: another stream's run space
    (a different serializer) must stay resumable."""
    registry, stream, serializer, run_id = _registry_with_run_stream()
    other_stream, _created = registry.get_or_create("s2", outbound_max=16)
    other_serializer = other_stream.serializer
    other_serializer.stamp(
        {"type": "replay-started", "run_id": "other"}, default_stream="s2"
    )

    registry.evict(stream.stream_id)

    assert registry._runs.get("other") is other_serializer
    assert run_id not in registry._runs
    assert "run:other" in other_serializer._buffers
