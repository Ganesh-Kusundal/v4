"""W3A T8 (store half): a result is immutable and is reused for the same experiment.

The experiment key is the manifest hash, which covers the spec hashes, the lake
snapshot id and the execution (fill) model version.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from tradex_domain.research import RunError
from tradex_execution.research_run_store import ResearchRunStore, ResearchRunStoreError
from tradex_strategy.artifacts import ExperimentManifest

_RESULT = b"hand-written store mechanics result"


def _manifest(**overrides: Any) -> ExperimentManifest:
    fields: dict[str, Any] = {
        "experiment_id": "t8-reuse",
        "dataset_hash": "ds",
        "universe_hash": "u",
        "feature_version": "f1",
        "label_definition": "l",
        "split_definition": "s",
        "parameters": {"fast": 5},
        "search_budget": 1,
        "random_seed": 1,
        "code_revision": "t8",
        "screen_spec_hash": "spec-a",
        "data_snapshot_id": "lake-1",
        "execution_model_version": "fill-v1",
    }
    fields.update(overrides)
    return ExperimentManifest(**fields)


def _complete(store: ResearchRunStore, manifest: ExperimentManifest) -> Any:
    run = store.create_run(manifest)
    store.start_run(run.run_id)
    return store.complete_run(run.run_id, _RESULT)


@pytest.fixture
def store(tmp_path: Path) -> ResearchRunStore:
    return ResearchRunStore(tmp_path / "store")


def test_run_result_is_immutable(store: ResearchRunStore) -> None:
    done = _complete(store, _manifest())
    with pytest.raises(ResearchRunStoreError):
        store.complete_run(done.run_id, b"a different result")
    assert store.result_bytes(done.run_id) == _RESULT


def test_same_spec_same_data_reuses_result(store: ResearchRunStore) -> None:
    manifest = _manifest()
    done = _complete(store, manifest)
    reused = store.reusable_result(manifest.manifest_hash)
    assert reused is not None and reused.run_id == done.run_id
    assert len(store.runs()) == 1  # looking up reuse records no attempt


@pytest.mark.parametrize(
    "change",
    [
        {"screen_spec_hash": "spec-b"},
        {"data_snapshot_id": "lake-2"},
        {"execution_model_version": "fill-v2"},
    ],
)
def test_a_changed_spec_snapshot_or_fill_model_is_not_reused(
    store: ResearchRunStore, change: dict[str, str]
) -> None:
    _complete(store, _manifest())
    assert store.reusable_result(_manifest(**change).manifest_hash) is None


def test_only_a_completed_attempt_is_reusable(store: ResearchRunStore) -> None:
    manifest = _manifest()
    running = store.create_run(manifest)
    store.start_run(running.run_id)
    failed = store.create_run(manifest)
    store.start_run(failed.run_id)
    store.fail_run(failed.run_id, RunError(code="boom", stage="run", message="boom"))
    assert store.reusable_result(manifest.manifest_hash) is None
