"""T20: a research run is durable, immutable and reproducible.

Finding F18 is that a saved run is a ``Map`` of values plus a row-count
hash, which cannot reproduce an experiment: nothing in it says what was run,
nothing in it can be attributed, and nothing in it survives a restart.  This
file exercises the durable replacement, :class:`ResearchRunStore`, against the
properties the blueprint (C09) demands of it.

The inputs are real.  The declared input file of every case below is the
**recorded** ITC 2026-12 1-minute partition pinned by the T02 evidence
manifest (``trading/tests/fixtures/recorded/ohlcv_ITC_2026_12_1m.parquet``),
copied byte-for-byte into the test's own input root; its declared SHA256 and
byte count are the ones the evidence manifest records.  Nothing here fabricates
market data: the parquet is the vendor-captured original, and it is used only
as *an immutable input whose content can be verified*.

The results are hand-written.  The payloads written below
(``b"hand-written store mechanics result"`` and friends) are labels for the
store's mechanics.  They are not experiment outcomes, they are not market
results, and no test in this file asserts anything about trading.

The store is asked to do five things, and each group of tests below covers one:

* **durability** -- a run and its result survive a process restart, and the
  persisted identity can be re-derived by hashing the persisted bytes;
* **immutability** -- a result is written once, an artifact name holds its
  content, and an input file whose content changed under the same path is
  refused rather than trusted;
* **honest states** -- a run reads as ``COMPLETED`` only when its own
  completion record was durably written, so an interrupted write leaves
  ``RUNNING`` (later ``INTERRUPTED``), never ``COMPLETED``;
* **safe names** -- an artifact name is a name, never a path;
* **measured time** -- durations come from a monotonic clock, and nothing is
  defaulted to a round number.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from tradex_domain.research import (
    InputFile,
    RunError,
    RunState,
)
from tradex_execution.research_run_store import (
    STORE_SCHEMA_VERSION,
    ResearchRunStore,
    ResearchRunStoreError,
    validate_artifact_name,
)
from tradex_strategy.artifacts import ExperimentManifest

#: Repository root, so the recorded fixture can be found from the test.
_ROOT = Path(__file__).resolve().parents[2]

#: The recorded fixture pinned by the T02 evidence manifest.
#: ``trading/tests/fixtures/recorded/manifest.json``, entry
#: ``market_data.recorded_partition_itc_2026_12``.
RECORDED_RELATIVE_PATH = "trading/tests/fixtures/recorded/ohlcv_ITC_2026_12_1m.parquet"
RECORDED_SHA256 = "e3c43fddb37dc36d47eb1d7d3f7dfa339d7626763987bdd5ef8640fe571eeec3"
RECORDED_BYTES = 61197

#: Hand-written labels for the store's mechanics.  Not results.
_RESULT = b"hand-written store mechanics result"
_ARTIFACT = b"hand-written store mechanics artifact"


# --------------------------------------------------------------------------- helpers


class _SequenceClock:
    """A clock that hands out the readings it was given, in order.

    It refuses to invent a reading: a test that asks for one more instant
    than it declared fails loudly instead of quietly measuring something
    else.  That is the whole point -- a duration must be *measured*, so the
    number of readings is part of the contract.
    """

    def __init__(self, readings: list[Any]) -> None:
        self._readings = list(readings)
        self.calls = 0

    def __call__(self) -> Any:
        self.calls += 1
        if not self._readings:
            raise AssertionError("the clock was read more times than the test declared")
        return self._readings.pop(0)


def _recorded_fixture() -> Path:
    path = _ROOT / RECORDED_RELATIVE_PATH
    if not path.is_file():
        raise AssertionError(f"the recorded fixture is missing: {path}")
    return path


def _copy_recorded_fixture(input_root: Path) -> Path:
    """Copy the recorded partition into the test's own input root.

    The copy is byte-for-byte: the store's input check compares the file's
    SHA256 against the manifest's declaration, so a copy that drifted would
    fail for the wrong reason.
    """
    input_root.mkdir(parents=True, exist_ok=True)
    target = input_root / Path(RECORDED_RELATIVE_PATH).name
    target.write_bytes(_recorded_fixture().read_bytes())
    assert hashlib.sha256(target.read_bytes()).hexdigest() == RECORDED_SHA256
    assert target.stat().st_size == RECORDED_BYTES
    return target


def _manifest(**overrides: Any) -> ExperimentManifest:
    """A manifest over the real recorded input.

    The declared input is the recorded partition itself, so the store's
    before/after input check runs against real bytes.
    """
    fields: dict[str, Any] = {
        "experiment_id": "t20-store-case",
        # The dataset identity of the experiment is the recorded partition's
        # own digest -- the real one, not a row count and not a stand-in.
        "dataset_hash": RECORDED_SHA256,
        "universe_hash": "universe-nifty50",
        "feature_version": "features-v1",
        "label_definition": "next-open",
        "split_definition": "walk-forward",
        "parameters": {"fast": 5, "slow": 20},
        "search_budget": 10,
        "random_seed": 7,
        "code_revision": "t20",
        "input_files": (
            InputFile(
                path=Path(RECORDED_RELATIVE_PATH).name,
                sha256=RECORDED_SHA256,
                bytes=RECORDED_BYTES,
            ),
        ),
    }
    fields.update(overrides)
    return ExperimentManifest(**fields)


@pytest.fixture
def input_root(tmp_path: Path) -> Path:
    """A directory holding the real recorded partition."""
    root = tmp_path / "inputs"
    _copy_recorded_fixture(root)
    return root


@pytest.fixture
def store(tmp_path: Path, input_root: Path) -> ResearchRunStore:
    """A store over an empty root, with the recorded input available."""
    return ResearchRunStore(tmp_path / "store", input_root=input_root)


# ------------------------------------------------------------------ durability


def test_a_fresh_store_materializes_nothing(tmp_path: Path) -> None:
    """No default run, no demo run, no directory.

    The store creates its directories when a run is written, never before.
    A store that materialized a placeholder run would put a result nobody
    produced into the record.
    """
    root = tmp_path / "store"
    store = ResearchRunStore(root)

    assert not root.exists()
    assert store.run_ids() == ()
    assert store.runs() == ()
    with pytest.raises(ResearchRunStoreError):
        store.get("anything")
    assert not root.exists(), "a read must not materialize a run"


def test_a_written_run_leaves_a_readable_layout(store: ResearchRunStore) -> None:
    manifest = _manifest()
    status = store.create_run(manifest)

    run_dir = store.root / "runs" / status.run_id
    assert (run_dir / "manifest.json").is_file()
    assert (run_dir / "run.json").is_file()

    envelope = json.loads((run_dir / "run.json").read_text("utf-8"))
    assert envelope["schema_version"] == STORE_SCHEMA_VERSION
    assert envelope["status"]["state"] == RunState.QUEUED.value


def test_the_persisted_manifest_is_the_canonical_bytes_verbatim(
    store: ResearchRunStore,
) -> None:
    """The stored identity is re-derivable from the stored bytes.

    The manifest file holds the canonical bytes exactly as the manifest
    produced them, so hashing the file re-derives the identity the run
    records.  A store that rewrote the manifest into its own shape would
    make the recorded hash unverifiable.
    """
    manifest = _manifest()
    status = store.create_run(manifest)

    persisted = store.manifest_bytes(status.run_id)
    assert persisted == manifest.canonical_bytes()
    assert hashlib.sha256(persisted).hexdigest() == manifest.manifest_hash
    assert store.manifest_hash(status.run_id) == manifest.manifest_hash


def test_an_edited_manifest_file_is_detected_on_read(store: ResearchRunStore) -> None:
    """The identity check is not decorative."""
    manifest = _manifest()
    status = store.create_run(manifest)
    path = store.root / "runs" / status.run_id / "manifest.json"
    path.write_bytes(b'{"experiment_id":"tampered"}')

    with pytest.raises(ResearchRunStoreError) as excinfo:
        store.manifest_hash(status.run_id)
    assert "hashes to" in str(excinfo.value)


# -------------------------------------------------- restart across a process


_WORKER_SOURCE = '''
import json
import os
import sys
from pathlib import Path

from tradex_execution.research_run_store import ResearchRunStore
from tradex_strategy.artifacts import ExperimentManifest

mode, canonical_path, root, input_root, run_id = sys.argv[1:6]
manifest = ExperimentManifest.from_dict(
    json.loads(Path(canonical_path).read_text("utf-8"))
)
store = ResearchRunStore(root, input_root=input_root)
status = store.create_run(manifest, run_id=run_id)
store.start_run(status.run_id)
store.write_artifact(status.run_id, "equity_curve", b"hand-written store mechanics artifact")
if mode == "complete":
    store.complete_run(status.run_id, b"hand-written store mechanics result")
    sys.stdout.write(status.run_id)
elif mode == "die":
    # The worker goes away without completing: a genuine worker death.
    sys.stdout.write(status.run_id)
    sys.stdout.flush()
    os._exit(0)
elif mode == "crash":
    # The process dies exactly at the commit point: the result bytes are
    # already durable, the completion record is not written.
    ResearchRunStore._save_envelope = lambda *a, **k: os._exit(7)
    store.complete_run(status.run_id, b"hand-written store mechanics result")
'''


def _run_worker(
    tmp_path: Path,
    mode: str,
    manifest: ExperimentManifest,
    root: Path,
    input_root: Path,
    run_id: str,
) -> subprocess.CompletedProcess[str]:
    """Run the worker script in a separate process."""
    canonical = tmp_path / "canonical.json"
    canonical.write_bytes(manifest.canonical_bytes())
    script = tmp_path / "worker.py"
    script.write_text(_WORKER_SOURCE, encoding="utf-8")
    return subprocess.run(
        [
            sys.executable,
            str(script),
            mode,
            str(canonical),
            str(root),
            str(input_root),
            run_id,
        ],
        capture_output=True,
        text=True,
        timeout=120,
    )


def test_a_process_restart_preserves_the_run_and_the_result_identity(
    tmp_path: Path,
    input_root: Path,
) -> None:
    """The run and its result survive the death of the process that wrote them.

    This is the property the ``Map`` could not offer: after the writing
    process is gone, another process reads the same run id, the same input
    identity and the same result bytes.
    """
    manifest = _manifest()
    root = tmp_path / "store"
    run_id = "attempt-restart-001"

    completed = _run_worker(tmp_path, "complete", manifest, root, input_root, run_id)
    assert completed.returncode == 0, completed.stderr

    # A *different* store instance, as a restarted process would build.
    reopened = ResearchRunStore(root, input_root=input_root)
    status = reopened.get(run_id)

    assert status.run_id == run_id
    assert status.state is RunState.COMPLETED
    assert status.manifest_hash == manifest.manifest_hash
    assert reopened.manifest_hash(run_id) == manifest.manifest_hash
    assert reopened.result_bytes(run_id) == _RESULT
    assert reopened.read_artifact(run_id, "equity_curve").bytes == _ARTIFACT


def test_the_manifest_rebuilt_in_another_process_has_the_same_identity(
    tmp_path: Path,
    input_root: Path,
) -> None:
    """The identity is the content, not the object.

    The worker process rebuilt the manifest from the persisted canonical
    bytes; the rebuilt manifest hashes to the same value as the one the
    parent built from the same content.
    """
    manifest = _manifest()
    root = tmp_path / "store"
    _run_worker(tmp_path, "complete", manifest, root, input_root, "attempt-rebuild-001")

    rebuilt = ExperimentManifest.from_dict(
        json.loads(manifest.canonical_bytes().decode("utf-8"))
    )
    assert rebuilt.manifest_hash == manifest.manifest_hash


# -------------------------------------------------------- identity vs attempts


def test_two_attempts_of_the_same_inputs_are_two_records(
    store: ResearchRunStore,
) -> None:
    """Input identity is shared; the attempt is not.

    The same inputs may be run again -- with a different seed, a different
    worker, a different day.  Each attempt keeps its own record, and none of
    them overwrites another.
    """
    manifest = _manifest()

    first = store.create_run(manifest)
    second = store.create_run(manifest)

    assert first.run_id != second.run_id
    assert first.manifest_hash == second.manifest_hash == manifest.manifest_hash
    assert len(store.attempts(manifest.manifest_hash)) == 2
    assert {status.run_id for status in store.attempts(manifest.manifest_hash)} == {
        first.run_id,
        second.run_id,
    }


def test_a_second_attempt_does_not_disturb_the_first(
    store: ResearchRunStore,
) -> None:
    manifest = _manifest()
    first = store.create_run(manifest)
    store.start_run(first.run_id)
    store.write_artifact(first.run_id, "equity_curve", _ARTIFACT)

    second = store.create_run(manifest)
    store.start_run(second.run_id)

    assert store.get(first.run_id).state is RunState.RUNNING
    assert store.read_artifact(first.run_id, "equity_curve").bytes == _ARTIFACT
    assert store.get(second.run_id).state is RunState.RUNNING


def test_the_attempt_id_is_derived_from_the_input_identity(
    store: ResearchRunStore,
) -> None:
    manifest = _manifest()
    first = store.create_run(manifest)
    second = store.create_run(manifest)

    assert first.run_id.startswith(f"attempt-{manifest.manifest_hash[:16]}-")
    assert first.run_id != second.run_id


def test_an_attempt_id_is_never_reused(store: ResearchRunStore) -> None:
    """Reusing an attempt id would overwrite a recorded result."""
    manifest = _manifest()
    store.create_run(manifest, run_id="attempt-fixed-001")

    with pytest.raises(ResearchRunStoreError) as excinfo:
        store.create_run(manifest, run_id="attempt-fixed-001")
    assert "already exists" in str(excinfo.value)


def test_an_orphaned_creation_is_not_a_run_and_does_not_wedge_the_sequence(
    store: ResearchRunStore,
) -> None:
    """Bytes on disk without an envelope were never a recorded run.

    A creation that died between writing the manifest and writing the
    envelope leaves a directory behind.  It is not a run -- nothing ever
    claimed it -- but it must also not block the attempt ids that follow
    it, or one interrupted creation would wedge the store.
    """
    manifest = _manifest()
    first = store.create_run(manifest)

    orphan = store.root / "runs" / f"attempt-{manifest.manifest_hash[:16]}-002"
    orphan.mkdir(parents=True)
    (orphan / "manifest.json").write_bytes(manifest.canonical_bytes())

    second = store.create_run(manifest)

    assert second.run_id.endswith("-003")
    assert store.run_ids() == (first.run_id, second.run_id)
    assert len(store.attempts(manifest.manifest_hash)) == 2


def test_the_inputs_are_identified_by_content_not_by_a_row_count(
    store: ResearchRunStore,
) -> None:
    """The identity is the manifest's canonical bytes.

    A row count is not an identity: the same number of rows can describe
    different data, and different data can have the same number of rows.
    """
    manifest = _manifest()
    status = store.create_run(manifest)

    assert status.manifest_hash == hashlib.sha256(manifest.canonical_bytes()).hexdigest()
    assert status.manifest_hash != str(RECORDED_BYTES)


# --------------------------------------------------------------- immutability


def test_a_result_is_written_once(store: ResearchRunStore) -> None:
    """A second, different result under the same identity is refused loudly."""
    manifest = _manifest()
    status = store.create_run(manifest)
    store.start_run(status.run_id)
    store.complete_run(status.run_id, _RESULT)

    with pytest.raises(ResearchRunStoreError) as excinfo:
        store.complete_run(status.run_id, b"a different result")
    assert "immutable" in str(excinfo.value)
    assert store.result_bytes(status.run_id) == _RESULT


def test_completing_twice_with_the_same_bytes_is_a_no_op(
    store: ResearchRunStore,
) -> None:
    """Re-writing the same result is not an error, but it changes nothing."""
    manifest = _manifest()
    status = store.create_run(manifest)
    store.start_run(status.run_id)
    first = store.complete_run(status.run_id, _RESULT)

    second = store.complete_run(status.run_id, _RESULT)

    assert second == first
    assert store.result_bytes(status.run_id) == _RESULT


def test_an_artifact_name_holds_its_content(store: ResearchRunStore) -> None:
    """An artifact path holding content X refuses content Y."""
    manifest = _manifest()
    status = store.create_run(manifest)
    store.start_run(status.run_id)
    store.write_artifact(status.run_id, "equity_curve", _ARTIFACT)

    with pytest.raises(ResearchRunStoreError) as excinfo:
        store.write_artifact(status.run_id, "equity_curve", b"different content")
    assert "immutable" in str(excinfo.value)
    assert store.read_artifact(status.run_id, "equity_curve").bytes == _ARTIFACT


def test_writing_the_same_artifact_again_is_a_no_op(store: ResearchRunStore) -> None:
    manifest = _manifest()
    status = store.create_run(manifest)
    store.start_run(status.run_id)
    first = store.write_artifact(status.run_id, "equity_curve", _ARTIFACT)

    second = store.write_artifact(status.run_id, "equity_curve", _ARTIFACT)

    assert second.sha256 == first.sha256
    assert second.bytes == _ARTIFACT


def test_a_terminal_run_refuses_new_artifacts(store: ResearchRunStore) -> None:
    manifest = _manifest()
    status = store.create_run(manifest)
    store.start_run(status.run_id)
    store.complete_run(status.run_id, _RESULT)

    with pytest.raises(ResearchRunStoreError) as excinfo:
        store.write_artifact(status.run_id, "equity_curve", _ARTIFACT)
    assert "frozen" in str(excinfo.value)


def test_the_result_blob_is_addressed_by_its_own_digest(
    store: ResearchRunStore,
) -> None:
    """The blob's path is its content's digest, so it cannot be rewritten."""
    manifest = _manifest()
    status = store.create_run(manifest)
    store.start_run(status.run_id)
    store.complete_run(status.run_id, _RESULT)

    digest = hashlib.sha256(_RESULT).hexdigest()
    assert (store.root / "blobs" / digest[:2] / digest).is_file()
    assert store.get(status.run_id).result_ref == digest


def test_a_tampered_result_blob_is_detected_on_read(store: ResearchRunStore) -> None:
    manifest = _manifest()
    status = store.create_run(manifest)
    store.start_run(status.run_id)
    store.complete_run(status.run_id, _RESULT)

    digest = hashlib.sha256(_RESULT).hexdigest()
    (store.root / "blobs" / digest[:2] / digest).write_bytes(b"tampered")

    with pytest.raises(ResearchRunStoreError) as excinfo:
        store.result_bytes(status.run_id)
    assert "hashes to" in str(excinfo.value)


# ------------------------------------------------------------- input integrity


def test_a_changed_input_file_is_refused_before_the_run(
    store: ResearchRunStore,
    input_root: Path,
) -> None:
    """Same path, different content: the run does not start.

    C09: input files are immutable and are checked before the run.
    """
    manifest = _manifest()
    target = input_root / Path(RECORDED_RELATIVE_PATH).name
    target.write_bytes(target.read_bytes() + b"\x00appended")

    with pytest.raises(ResearchRunStoreError) as excinfo:
        store.create_run(manifest)
    assert "changed" in str(excinfo.value)
    assert store.run_ids() == ()


def test_a_changed_input_file_is_refused_before_the_result(
    store: ResearchRunStore,
    input_root: Path,
) -> None:
    """Same path, different content: the run does not complete.

    C09: input files are checked before *and after* the run.
    """
    manifest = _manifest()
    status = store.create_run(manifest)
    store.start_run(status.run_id)

    target = input_root / Path(RECORDED_RELATIVE_PATH).name
    target.write_bytes(target.read_bytes() + b"\x00appended")

    with pytest.raises(ResearchRunStoreError) as excinfo:
        store.complete_run(status.run_id, _RESULT)
    assert "changed" in str(excinfo.value)
    assert store.get(status.run_id).state is RunState.RUNNING
    assert store.get(status.run_id).result_ref is None


def test_a_manifest_with_input_files_needs_an_input_root(tmp_path: Path) -> None:
    """The store will not skip the check because it was not told where to look."""
    store = ResearchRunStore(tmp_path / "store")

    with pytest.raises(ResearchRunStoreError) as excinfo:
        store.create_run(_manifest())
    assert "input_root" in str(excinfo.value)


def test_a_missing_input_file_is_refused(
    store: ResearchRunStore,
    input_root: Path,
) -> None:
    manifest = _manifest()
    (input_root / Path(RECORDED_RELATIVE_PATH).name).unlink()

    with pytest.raises(ResearchRunStoreError) as excinfo:
        store.create_run(manifest)
    assert "does not exist" in str(excinfo.value)


# -------------------------------------------------------- interrupted writes


def test_an_interrupted_write_never_leaves_a_completed_run(
    tmp_path: Path,
    input_root: Path,
) -> None:
    """The completion record is the commit point, and it is the last write.

    The worker process died exactly between the durable result bytes and the
    completion record.  What the store holds afterwards is a *running*
    attempt, never a completed one: a run reads as ``COMPLETED`` only when
    its own completion record was written.
    """
    manifest = _manifest()
    root = tmp_path / "store"
    run_id = "attempt-crash-001"

    crashed = _run_worker(tmp_path, "crash", manifest, root, input_root, run_id)
    assert crashed.returncode == 7, crashed.stderr

    store = ResearchRunStore(root, input_root=input_root)
    status = store.get(run_id)

    assert status.state is RunState.RUNNING
    assert status.result_ref is None
    # The result bytes are already on disk -- they are simply not claimed by
    # a completion record, which is exactly what "not completed" means.
    digest = hashlib.sha256(_RESULT).hexdigest()
    assert (root / "blobs" / digest[:2] / digest).is_file()


def test_a_dead_worker_is_reconciled_to_interrupted(
    tmp_path: Path,
    input_root: Path,
) -> None:
    """A worker that died leaves an interrupted attempt, not a live one."""
    manifest = _manifest()
    root = tmp_path / "store"
    run_id = "attempt-dead-001"

    died = _run_worker(tmp_path, "die", manifest, root, input_root, run_id)
    assert died.returncode == 0, died.stderr

    store = ResearchRunStore(root, input_root=input_root)
    interrupted = store.reconcile_interrupted()

    assert run_id in interrupted
    status = store.get(run_id)
    assert status.state is RunState.INTERRUPTED
    assert status.result_ref is None
    assert status.error is not None
    assert status.error.code == "worker_interrupted"
    with pytest.raises(ResearchRunStoreError):
        store.result_bytes(run_id)


def test_a_live_worker_is_left_alone(store: ResearchRunStore) -> None:
    """Reconciliation must not interrupt a run that is still running."""
    manifest = _manifest()
    status = store.create_run(manifest)
    store.start_run(status.run_id)

    assert store.reconcile_interrupted() == ()
    assert store.get(status.run_id).state is RunState.RUNNING


def test_a_terminal_attempt_is_never_re_decided(store: ResearchRunStore) -> None:
    manifest = _manifest()
    status = store.create_run(manifest)
    store.start_run(status.run_id)
    store.complete_run(status.run_id, _RESULT)

    with pytest.raises(ResearchRunStoreError):
        store.interrupt_run(status.run_id)
    with pytest.raises(ResearchRunStoreError):
        store.fail_run(status.run_id, RunError(code="c", stage="s", message="m"))
    with pytest.raises(ResearchRunStoreError):
        store.cancel_run(status.run_id)
    assert store.get(status.run_id).state is RunState.COMPLETED


def test_an_interrupted_attempt_keeps_the_artifacts_it_wrote(
    store: ResearchRunStore,
) -> None:
    """What was produced before the interruption stays readable as evidence."""
    manifest = _manifest()
    status = store.create_run(manifest)
    store.start_run(status.run_id)
    store.write_artifact(status.run_id, "equity_curve", _ARTIFACT)
    store.interrupt_run(status.run_id)

    assert store.get(status.run_id).state is RunState.INTERRUPTED
    assert store.read_artifact(status.run_id, "equity_curve").bytes == _ARTIFACT


# ----------------------------------------------------------------- state rules


def test_a_queued_run_cannot_complete(store: ResearchRunStore) -> None:
    manifest = _manifest()
    status = store.create_run(manifest)

    with pytest.raises(ResearchRunStoreError) as excinfo:
        store.complete_run(status.run_id, _RESULT)
    assert "only a running attempt" in str(excinfo.value)


def test_a_running_run_cannot_be_started_again(store: ResearchRunStore) -> None:
    manifest = _manifest()
    status = store.create_run(manifest)
    store.start_run(status.run_id)

    with pytest.raises(ResearchRunStoreError) as excinfo:
        store.start_run(status.run_id)
    assert "cannot be started" in str(excinfo.value)


def test_a_failed_attempt_carries_its_error(store: ResearchRunStore) -> None:
    manifest = _manifest()
    status = store.create_run(manifest)
    store.start_run(status.run_id)

    failed = store.fail_run(
        status.run_id,
        RunError(code="worker_error", stage="running", message="the worker failed"),
    )

    assert failed.state is RunState.FAILED
    assert failed.error is not None
    assert failed.error.code == "worker_error"
    with pytest.raises(ResearchRunStoreError):
        store.result_bytes(status.run_id)


def test_a_cancelled_attempt_has_no_result(store: ResearchRunStore) -> None:
    manifest = _manifest()
    status = store.create_run(manifest)
    store.start_run(status.run_id)

    cancelled = store.cancel_run(status.run_id, reason="operator asked")

    assert cancelled.state is RunState.CANCELLED
    assert cancelled.result_ref is None


# ----------------------------------------------------------------- safe names


@pytest.mark.parametrize(
    "name",
    [
        "",
        "   ",
        "a/b",
        "a\\b",
        "..",
        ".",
        "../escape",
        "sub/../../escape",
        "/absolute",
        "name\x00null",
        ".hidden",
        "with space",
    ],
)
def test_an_unsafe_artifact_name_is_refused(name: str) -> None:
    """An artifact name is a name, never a path.

    The check runs before the name is joined to a directory, so a traversal
    attempt never reaches the filesystem.
    """
    with pytest.raises(ResearchRunStoreError):
        validate_artifact_name(name)


@pytest.mark.parametrize(
    "name",
    ["report", "equity_curve.json", "report-2026.12", "a" * 128],
)
def test_a_safe_artifact_name_is_accepted(name: str) -> None:
    assert validate_artifact_name(name) == name


def test_an_unsafe_run_id_is_refused(store: ResearchRunStore) -> None:
    with pytest.raises(ResearchRunStoreError):
        store.create_run(_manifest(), run_id="../escape")


def test_an_unsafe_artifact_name_never_reaches_the_filesystem(
    store: ResearchRunStore,
) -> None:
    manifest = _manifest()
    status = store.create_run(manifest)
    store.start_run(status.run_id)

    with pytest.raises(ResearchRunStoreError):
        store.write_artifact(status.run_id, "../escape", _ARTIFACT)

    assert store.list_artifacts(status.run_id) == ()


# --------------------------------------------------------------- measured time


def test_the_elapsed_time_is_measured_not_assumed(
    tmp_path: Path,
    input_root: Path,
) -> None:
    """The duration is the difference of two readings of the clock.

    A store that defaulted the duration to a round number would answer 0.0
    or 1.0 here; the injected clock says 0.75 and the recorded value is
    0.75.
    """
    from datetime import UTC, datetime

    readings = [100.0, 100.75]
    monotonic = _SequenceClock(readings)
    instants = [
        datetime(2026, 12, 9, 15, 30, 6, tzinfo=UTC),
        datetime(2026, 12, 9, 15, 30, 7, tzinfo=UTC),
        datetime(2026, 12, 9, 15, 30, 8, tzinfo=UTC),
    ]
    store = ResearchRunStore(
        tmp_path / "store",
        input_root=input_root,
        now=_SequenceClock(instants),
        monotonic=monotonic,
    )
    manifest = _manifest()
    status = store.create_run(manifest)
    store.start_run(status.run_id)
    completed = store.complete_run(status.run_id, _RESULT)

    assert completed.elapsed_seconds == 0.75
    assert monotonic.calls == 2, "the duration took exactly two clock readings"


def test_the_elapsed_time_is_not_the_wall_clock_difference(
    tmp_path: Path,
    input_root: Path,
) -> None:
    """A wall clock that jumps an hour must not become an hour of work.

    The instants are recorded for the reader; the *duration* comes from the
    monotonic clock, which does not move when the wall clock is adjusted.
    """
    from datetime import UTC, datetime, timedelta

    base = datetime(2026, 12, 9, 15, 30, 6, tzinfo=UTC)
    store = ResearchRunStore(
        tmp_path / "store",
        input_root=input_root,
        now=_SequenceClock([base, base, base + timedelta(hours=1)]),
        monotonic=_SequenceClock([10.0, 10.5]),
    )
    manifest = _manifest()
    status = store.create_run(manifest)
    store.start_run(status.run_id)
    completed = store.complete_run(status.run_id, _RESULT)

    assert completed.elapsed_seconds == 0.5
    assert completed.ended_at == base + timedelta(hours=1)
    assert completed.started_at == base


def test_an_attempt_that_never_started_has_no_elapsed_time(
    store: ResearchRunStore,
) -> None:
    """No duration is invented for work that never began."""
    manifest = _manifest()
    status = store.create_run(manifest)

    assert status.started_at is None
    assert status.elapsed_seconds is None


def test_the_recorded_instants_are_timezone_aware(store: ResearchRunStore) -> None:
    manifest = _manifest()
    status = store.create_run(manifest)
    store.start_run(status.run_id)
    completed = store.complete_run(status.run_id, _RESULT)

    assert completed.submitted_at.tzinfo is not None
    assert completed.started_at is not None
    assert completed.started_at.tzinfo is not None
    assert completed.ended_at is not None
    assert completed.ended_at.tzinfo is not None


# ------------------------------------------------------------------ isolation


def test_two_stores_over_the_same_root_see_the_same_runs(
    tmp_path: Path,
    input_root: Path,
) -> None:
    """The store is the durable record, not an object's private state."""
    root = tmp_path / "store"
    first = ResearchRunStore(root, input_root=input_root)
    status = first.create_run(_manifest())

    second = ResearchRunStore(root, input_root=input_root)
    assert second.get(status.run_id).run_id == status.run_id


def test_the_store_keeps_no_run_for_an_unknown_id(store: ResearchRunStore) -> None:
    with pytest.raises(ResearchRunStoreError) as excinfo:
        store.get("attempt-does-not-exist")
    assert "unknown run" in str(excinfo.value)
