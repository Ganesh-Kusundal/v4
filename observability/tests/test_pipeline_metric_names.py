"""W5A T1 — canonical pipeline metric names and their label contract."""
from __future__ import annotations

import tradex_observability as obs
from tradex_observability.metrics import MetricsRegistry


def test_pipeline_metric_names_exported_and_distinct() -> None:
    names = {
        obs.METRIC_STAGE_LATENCY,
        obs.METRIC_FRAMES_DROPPED,
        obs.METRIC_STAGE_REJECTED,
        obs.METRIC_JOURNAL_LAG,
    }
    assert len(names) == 4


def test_stage_latency_is_a_labelled_histogram() -> None:
    reg = MetricsRegistry()
    h = reg.histogram(obs.METRIC_STAGE_LATENCY, "per-stage latency (s)")
    h.observe(0.002, stage="gate")
    h.observe(0.2, stage="broker")
    assert h.count_for(stage="gate") == 1
    assert h.count_for(stage="broker") == 1
    text = reg.render_prometheus()
    assert 'stage="gate"' in text and "_bucket" in text
