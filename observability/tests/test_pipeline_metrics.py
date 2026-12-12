"""W5A T1 — the pipeline recorder writes the four named series, and nothing else.

These are the properties the metrics catalog claims and an operator's alert
depends on. Each one is a way the recording path could be quietly wrong:

 1. A stage run produces one latency observation, labelled by stage, so p95 per
    stage is computable rather than a family-wide average.
 2. A stage that raises still records its time, and the exception still
    propagates. Measurement must not swallow the failure it timed.
 3. Counters carry their reasons as labels, so "dropped" stays diagnosable.
 4. Journal lag is a gauge: it must be able to fall again.
 5. A blank stage label is refused. A series labelled ``stage=""`` renders as a
    legal line and matches no query, which is the one shape of bad name that
    cannot be found later.
"""

from __future__ import annotations

import pytest
from tradex_observability import (
    METRIC_FRAMES_DROPPED,
    METRIC_JOURNAL_LAG,
    METRIC_STAGE_LATENCY,
    METRIC_STAGE_REJECTED,
    MetricsRegistry,
    PipelineMetrics,
)


@pytest.fixture
def recorder() -> PipelineMetrics:
    return PipelineMetrics(MetricsRegistry())


def test_a_stage_run_records_one_labelled_observation(recorder: PipelineMetrics) -> None:
    with recorder.stage("screen"):
        pass

    histogram = recorder.registry.histogram(METRIC_STAGE_LATENCY)
    assert histogram.count_for(stage="screen") == 1
    assert histogram.count == 1
    render = recorder.registry.render_prometheus()
    assert 'pipeline_stage_latency_seconds_bucket{le=' in render
    assert 'stage="screen"' in render


def test_stage_latency_is_per_stage_not_family_wide(recorder: PipelineMetrics) -> None:
    recorder.observe_stage("screen", 0.001)
    recorder.observe_stage("risk", 0.001)

    histogram = recorder.registry.histogram(METRIC_STAGE_LATENCY)
    assert histogram.count_for(stage="screen") == 1
    assert histogram.count_for(stage="risk") == 1
    assert histogram.count == 2


def test_a_raising_stage_is_timed_and_still_propagates(recorder: PipelineMetrics) -> None:
    with pytest.raises(RuntimeError, match="stage blew up"):
        with recorder.stage("execution"):
            raise RuntimeError("stage blew up")

    assert recorder.registry.histogram(METRIC_STAGE_LATENCY).count_for(stage="execution") == 1


def test_dropped_frames_are_counted_by_reason(recorder: PipelineMetrics) -> None:
    recorder.frame_dropped("queue_full")
    recorder.frame_dropped("queue_full")
    recorder.frame_dropped("decode_error")

    counter = recorder.registry.counter(METRIC_FRAMES_DROPPED)
    assert counter.value(reason="queue_full") == 2
    assert counter.value(reason="decode_error") == 1
    assert counter.value() == 3


def test_rejected_stages_are_counted_by_stage_and_reason(
    recorder: PipelineMetrics,
) -> None:
    recorder.stage_rejected("risk", "kill_switch")
    recorder.stage_rejected("risk", "kill_switch")
    recorder.stage_rejected("scan", "unknown_market_value")

    counter = recorder.registry.counter(METRIC_STAGE_REJECTED)
    assert counter.value(stage="risk", reason="kill_switch") == 2
    assert counter.value(stage="scan", reason="unknown_market_value") == 1


def test_journal_lag_is_a_gauge_that_can_fall(recorder: PipelineMetrics) -> None:
    recorder.journal_lag(4.5)
    assert recorder.registry.gauge(METRIC_JOURNAL_LAG).value() == 4.5

    recorder.journal_lag(0.25)
    assert recorder.registry.gauge(METRIC_JOURNAL_LAG).value() == 0.25


@pytest.mark.parametrize("bad", ["", "   "])
def test_a_blank_stage_name_is_refused(recorder: PipelineMetrics, bad: str) -> None:
    with pytest.raises(ValueError, match="non-empty"):
        recorder.observe_stage(bad, 0.01)
    with pytest.raises(ValueError, match="non-empty"):
        recorder.stage_rejected(bad, "why")
    with pytest.raises(ValueError, match="non-empty"):
        with recorder.stage(bad):
            pass


@pytest.mark.parametrize("bad", [-0.001, float("nan"), float("inf")])
def test_an_impossible_duration_is_refused(recorder: PipelineMetrics, bad: float) -> None:
    with pytest.raises(ValueError, match="finite, non-negative"):
        recorder.observe_stage("scan", bad)


def test_a_day_of_items_records_every_item_on_every_stage(
    recorder: PipelineMetrics,
) -> None:
    """The golden-day shape: one observation per item per stage, no losses.

    375 one-minute bars is one NSE cash session (09:15-15:29). The pipeline
    stages are the ones ``build_pipeline`` runs in order; this test does not
    import it (observability is a leaf) — it models the sequence, and asserts
    the recorder loses nothing across a session's worth of items. That is the
    part that must hold on a real day.
    """
    stages = ("universe", "screen", "scan", "strategy", "risk", "execution")
    bars = 375

    for _ in range(bars):
        for stage in stages:
            with recorder.stage(stage):
                pass
        recorder.journal_lag(0.0)

    histogram = recorder.registry.histogram(METRIC_STAGE_LATENCY)
    for stage in stages:
        assert histogram.count_for(stage=stage) == bars, stage
    assert histogram.count == bars * len(stages)
    assert recorder.registry.gauge(METRIC_JOURNAL_LAG).value() == 0.0


def test_concurrent_stage_recording_keeps_every_observation() -> None:
    import threading

    recorder = PipelineMetrics(MetricsRegistry())
    threads = 8
    per_thread = 50

    def work() -> None:
        for _ in range(per_thread):
            with recorder.stage("strategy"):
                pass

    workers = [threading.Thread(target=work) for _ in range(threads)]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join()

    histogram = recorder.registry.histogram(METRIC_STAGE_LATENCY)
    assert histogram.count_for(stage="strategy") == threads * per_thread
