"""Durable storage for research run attempts, their results and their artifacts.

The blueprint's finding F18 is that a saved run is a ``Map`` of values plus a
row-count hash, and that such a record cannot reproduce an experiment.  This
module is the durable replacement: it persists what was run (the canonical
manifest bytes), what state the attempt reached, and the artifacts themselves,
addressed by the hash of their content.

Three ideas carry the whole design.

**Input identity is not an attempt.**  The *identity* of an experiment is the
SHA256 of its canonical manifest bytes -- the inputs that decide what runs.
An *attempt* is one execution of those inputs, and it has its own run id, its
own measured instants and its own result.  The same inputs may be attempted
many times (``attempts``); each attempt is kept, none of them overwrites
another.

**A result is written once.**  When a run completes, the result bytes are
written to the content-addressed blob store and the run's own completion
record is written afterwards.  Completing the same run again with the same
bytes is a no-op; completing it with *different* bytes is refused loudly and
the stored result is left alone.  The same holds for an artifact: a name that
already holds content X refuses content Y.

**An interrupted write never reads as COMPLETED.**  The completion record is
the last thing written and it is written atomically (temporary file, fsync,
rename).  A worker that dies before that rename leaves the attempt in
``RUNNING``, which the next process reconciles into ``INTERRUPTED``; it never
leaves a run that claims to have completed.

Nothing here invents data.  The store never materializes a run, never
fabricates a result and never guesses an elapsed time: every instant is
measured and every duration comes from a monotonic clock reading taken at the
two ends of the work.

Dependency direction
--------------------
``tradex_execution`` may import ``tradex_domain`` only, so the manifest type
(which lives in ``tradex_strategy``) is not imported here.  The store is typed
against the *bytes* and the *hash* through :class:`CanonicalManifest`, which
``tradex_strategy.artifacts.ExperimentManifest`` satisfies.  The declared
input files are read back out of the canonical payload and validated with the
domain's :class:`~tradex_domain.research.InputFile`, so an absolute path, a
parent-directory escape or a credential-shaped path is refused at the store's
front door.

On-disk layout
--------------
::

    <root>/
      blobs/<aa>/<sha256>          content-addressed payload bytes
      runs/<run_id>/
        manifest.json               the canonical manifest bytes, verbatim
        run.json                    the run envelope (status + worker record)
        artifacts.json              name -> {sha256, media_type, bytes}

``manifest.json`` holds the manifest's canonical bytes **exactly as they were
produced**: their SHA256 is the run's ``manifest_hash``, so the persisted
identity can be re-verified by hashing the file.  The canonical identity
payload deliberately excludes ``created_at`` (C09: a timestamp that does not
affect execution is outside the identity), so the attempt's own measured
instants live in ``run.json`` instead.

``run.json`` is the run envelope::

    {"schema_version": 1,
     "status": {...the domain RunStatus...},
     "worker": {"pid": 1234, "hostname": "...", "started_at": "..."} | null}

``artifacts.json`` maps an allowlisted artifact name to the content-addressed
blob that holds it.  The blob itself is immutable: its path *is* its digest,
and a blob that already exists is never rewritten with different bytes.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import socket
import tempfile
import time
from collections.abc import Callable, Mapping
from contextlib import suppress
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from tradex_domain.research import (
    ArtifactBytes,
    ContractValidationError,
    InputFile,
    QualificationLevel,
    RunError,
    RunState,
    RunStatus,
)
from tradex_domain.serialization import from_dict as _domain_from_dict
from tradex_domain.serialization import to_dict as _domain_to_dict

__all__ = [
    "STORE_SCHEMA_VERSION",
    "CanonicalManifest",
    "ResearchRunStore",
    "ResearchRunStoreError",
    "validate_artifact_name",
]


#: Version of the on-disk run envelope.  A store that meets a newer envelope
#: refuses to read it rather than guessing what it means.
STORE_SCHEMA_VERSION = 1

#: An artifact name is a plain name, never a path.  The whitelist is
#: deliberately narrower than the domain's rule: the domain refuses a name
#: that carries a separator, this store refuses anything that could be read
#: as a directory entry at all.
_SAFE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")

#: States from which no further transition is allowed.
_TERMINAL_STATES = frozenset(
    {
        RunState.COMPLETED,
        RunState.FAILED,
        RunState.CANCELLED,
        RunState.INTERRUPTED,
    }
)


class ResearchRunStoreError(RuntimeError):
    """A run, result or artifact could not be persisted or read.

    Loud on purpose.  A research record that is written with a field missing,
    or a result that is silently replaced, is a number nobody can attribute
    to an experiment.
    """


@runtime_checkable
class CanonicalManifest(Protocol):
    """What the store needs from a manifest: canonical bytes and their hash.

    The manifest type lives in ``tradex_strategy`` and this package may not
    import it, so the store is typed against the identity contract itself.
    ``tradex_strategy.artifacts.ExperimentManifest`` satisfies it.
    """

    @property
    def manifest_hash(self) -> str:
        """The SHA256 of :meth:`canonical_bytes`."""

    def canonical_bytes(self) -> bytes:
        """The canonical serialization of the manifest's identity."""


def validate_artifact_name(name: str) -> str:
    """Return *name* if it is a safe artifact name, else raise.

    A safe name is a single path component: no separator, no parent
    directory escape, no absolute path, no empty name, no leading dot and
    nothing outside a conservative character set.  The rule is applied to the
    name *before* it is joined to a directory, so a traversal attempt never
    reaches the filesystem at all.
    """
    if not isinstance(name, str):
        raise ResearchRunStoreError(
            f"an artifact name must be a string, got {type(name).__name__}"
        )
    if not name or not name.strip():
        raise ResearchRunStoreError("an artifact name must not be empty")
    if name != name.strip():
        raise ResearchRunStoreError(
            f"an artifact name must not carry surrounding whitespace, got {name!r}"
        )
    if "\x00" in name:
        raise ResearchRunStoreError("an artifact name must not contain a NUL byte")
    if "/" in name or "\\" in name:
        raise ResearchRunStoreError(
            f"an artifact name must be a name, not a path, got {name!r}"
        )
    if name in {".", ".."} or ".." in name:
        raise ResearchRunStoreError(
            f"an artifact name must not traverse a parent directory, got {name!r}"
        )
    if not _SAFE_NAME.match(name):
        raise ResearchRunStoreError(
            f"an artifact name must match {_SAFE_NAME.pattern}, got {name!r}"
        )
    return name


def _sha256(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def _canonical_json(document: Any) -> bytes:
    """Canonical JSON bytes: sorted keys, no whitespace, UTF-8."""
    return json.dumps(
        document,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        default=str,
    ).encode("utf-8")


def _atomic_write(path: Path, payload: bytes) -> None:
    """Write *payload* to *path* atomically and durably.

    The bytes land in a temporary file in the same directory, are fsynced and
    are then renamed over the target.  A crash before the rename leaves the
    previous content in place; a crash after it leaves the new content in
    place.  There is no in-between state, which is what lets a run's
    completion record be the single commit point of a completion.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(
        dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp"
    )
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    except BaseException:
        with suppress(OSError):
            os.unlink(temporary)
        raise
    directory = os.open(str(path.parent), os.O_RDONLY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


class ResearchRunStore:
    """Durable store for research run attempts, results and artifacts.

    Parameters
    ----------
    root:
        Directory that holds ``runs/`` and ``blobs/``.  Nothing is created
        there until a run is actually written: an empty store is an empty
        directory, never a materialized default run.
    input_root:
        Directory the manifest's declared input files are resolved against.
        The manifest's input paths are relative, so a store needs to be told
        where they are relative *to*.  When a manifest declares input files
        and no ``input_root`` is configured, the store refuses the run
        rather than skipping the check.
    now:
        Clock returning the current instant.  Defaults to
        ``datetime.now(UTC)``.  Injectable so a test can assert that an
        instant was *measured* rather than assumed.
    monotonic:
        Monotonic clock used for durations.  Defaults to
        ``time.monotonic``.  A duration is always the difference of two
        readings of this clock; no duration is ever defaulted or rounded to a
        plausible-looking number.
    """

    def __init__(
        self,
        root: str | Path,
        *,
        input_root: str | Path | None = None,
        now: Callable[[], datetime] | None = None,
        monotonic: Callable[[], float] | None = None,
    ) -> None:
        self._root = Path(root)
        self._runs_dir = self._root / "runs"
        self._blobs_dir = self._root / "blobs"
        self._input_root = Path(input_root) if input_root is not None else None
        self._now = now if now is not None else (lambda: datetime.now(UTC))
        self._monotonic = monotonic if monotonic is not None else time.monotonic

    # ------------------------------------------------------------------ paths

    @property
    def root(self) -> Path:
        """The store's root directory."""
        return self._root

    def _run_dir(self, run_id: str) -> Path:
        return self._runs_dir / validate_artifact_name(run_id)

    def _blob_path(self, digest: str) -> Path:
        return self._blobs_dir / digest[:2] / digest

    # --------------------------------------------------------------- creation

    def create_run(
        self,
        manifest: CanonicalManifest,
        *,
        run_id: str | None = None,
        progress_stage: str = "queued",
    ) -> RunStatus:
        """Record a new attempt of *manifest* and return its status.

        The manifest's canonical bytes are persisted verbatim and their
        SHA256 becomes the run's ``manifest_hash``: the identity of the
        inputs.  The attempt itself gets its own run id, so two attempts of
        the same inputs are two records, not one overwritten record.

        The declared input files are checked *before* the attempt starts: a
        file whose content does not match its declared hash is a refusal,
        not a warning.
        """
        canonical = bytes(manifest.canonical_bytes())
        digest = _sha256(canonical)
        declared_hash = str(manifest.manifest_hash)
        if declared_hash != digest:
            raise ResearchRunStoreError(
                "the manifest's hash does not match its canonical bytes "
                f"({declared_hash!r} != {digest!r}); the identity of the run "
                "would be a guess"
            )
        payload = self._parse_manifest(canonical)
        self._verify_declared_inputs(payload)

        attempt_id = run_id if run_id is not None else self._next_attempt_id(digest)
        validate_artifact_name(attempt_id)
        directory = self._run_dir(attempt_id)
        if directory.exists():
            raise ResearchRunStoreError(
                f"run {attempt_id!r} already exists; an attempt identity is "
                "never reused, because that would overwrite a recorded result"
            )
        status = RunStatus(
            run_id=attempt_id,
            state=RunState.QUEUED,
            manifest_hash=digest,
            submitted_at=self._now(),
            progress_stage=progress_stage,
        )
        _atomic_write(directory / "manifest.json", canonical)
        self._save_envelope(attempt_id, status, worker=None)
        return status

    def _next_attempt_id(self, manifest_hash: str) -> str:
        """The next attempt id for *manifest_hash*.

        Derived from the input identity and the number of attempts already
        recorded against it, so the id of an attempt is reproducible from the
        store's own content.

        An id whose directory already exists is skipped rather than reused:
        a directory without a run envelope is the orphan of an interrupted
        creation -- bytes on disk that never became a recorded run -- and it
        must not wedge the sequence with the attempt ids that follow it.
        """
        sequence = len(self.attempts(manifest_hash)) + 1
        while True:
            candidate = f"attempt-{manifest_hash[:16]}-{sequence:03d}"
            if not self._run_dir(candidate).exists():
                return candidate
            sequence += 1

    # ------------------------------------------------------------ transitions

    def start_run(self, run_id: str) -> RunStatus:
        """Move a queued attempt to ``RUNNING`` and record the worker.

        The worker's process id and host are recorded so that a later
        process can tell a live attempt from one whose worker died.
        """
        envelope = self._load_envelope(run_id)
        status = self._status(envelope)
        if status.state is not RunState.QUEUED:
            raise ResearchRunStoreError(
                f"run {run_id!r} is {status.state.value} and cannot be started"
            )
        started = self._now()
        updated = self._replace_status(
            status,
            state=RunState.RUNNING,
            started_at=started,
            progress_stage="running",
        )
        worker = {
            "pid": os.getpid(),
            "hostname": socket.gethostname(),
            "started_at": started.isoformat(),
            "monotonic_start": self._monotonic(),
        }
        self._save_envelope(run_id, updated, worker=worker)
        return updated

    def write_artifact(
        self,
        run_id: str,
        name: str,
        payload: bytes,
        *,
        media_type: str = "application/octet-stream",
    ) -> ArtifactBytes:
        """Store *payload* under the artifact *name* of run *run_id*.

        The bytes are content-addressed: the blob's path is the SHA256 of its
        content, so a blob is never written twice with different bytes.  The
        *name* is immutable in the other direction: a name that already holds
        content X refuses content Y instead of replacing it.  Writing the same
        bytes again under the same name is a no-op that returns the same
        artifact.
        """
        safe_name = validate_artifact_name(name)
        envelope = self._load_envelope(run_id)
        status = self._status(envelope)
        if status.state in _TERMINAL_STATES:
            raise ResearchRunStoreError(
                f"run {run_id!r} is {status.state.value}; its artifacts are frozen"
            )
        body = bytes(payload)
        digest = _sha256(body)
        artifacts = self._read_artifacts(run_id)
        existing = artifacts.get(safe_name)
        if existing is not None:
            if existing.get("sha256") == digest:
                return ArtifactBytes(
                    name=safe_name,
                    media_type=str(existing.get("media_type", media_type)),
                    sha256=digest,
                    bytes=body,
                )
            raise ResearchRunStoreError(
                f"artifact {safe_name!r} of run {run_id!r} already holds content "
                f"{existing.get('sha256')!r}; refusing to replace it with "
                f"{digest!r}. A recorded artifact is immutable."
            )
        self._write_blob(body, digest)
        artifacts[safe_name] = {
            "sha256": digest,
            "media_type": media_type,
            "bytes": len(body),
        }
        _atomic_write(self._run_dir(run_id) / "artifacts.json", _canonical_json(artifacts))
        return ArtifactBytes(
            name=safe_name, media_type=media_type, sha256=digest, bytes=body
        )

    def complete_run(
        self,
        run_id: str,
        result: bytes,
        *,
        progress_stage: str = "completed",
        validation_refs: tuple[str, ...] = (),
        qualification: QualificationLevel = QualificationLevel.UNQUALIFIED,
        reason_codes: tuple[str, ...] = (),
    ) -> RunStatus:
        """Store *result* as the immutable result of run *run_id*.

        The result bytes are written to the content-addressed blob store and
        fsynced *before* the run's completion record is written, so a
        ``COMPLETED`` run always has a durable result behind it.  The
        completion record itself is the last write and it is atomic: if the
        process dies before it lands, the attempt stays ``RUNNING`` (and is
        reconciled to ``INTERRUPTED``), never ``COMPLETED``.

        Completing a run that is already complete with the *same* bytes is a
        no-op.  Completing it with different bytes is refused: a result is
        written once.
        """
        body = bytes(result)
        digest = _sha256(body)
        envelope = self._load_envelope(run_id)
        status = self._status(envelope)
        if status.state is RunState.COMPLETED:
            if status.result_ref == digest:
                return status
            raise ResearchRunStoreError(
                f"run {run_id!r} already completed with result "
                f"{status.result_ref!r}; refusing to replace it with {digest!r}. "
                "A recorded result is immutable -- run a new attempt instead."
            )
        if status.state is not RunState.RUNNING:
            raise ResearchRunStoreError(
                f"run {run_id!r} is {status.state.value}; only a running attempt "
                "can complete"
            )
        self._verify_declared_inputs(self.manifest_payload(run_id))
        self._write_blob(body, digest)
        ended = self._now()
        updated = self._replace_status(
            status,
            state=RunState.COMPLETED,
            ended_at=ended,
            elapsed_seconds=self._elapsed(envelope, status, ended),
            progress_stage=progress_stage,
            result_ref=digest,
            validation_refs=validation_refs,
            qualification=qualification,
            reason_codes=reason_codes,
        )
        self._save_envelope(run_id, updated, worker=None)
        return updated

    def fail_run(
        self, run_id: str, error: RunError, *, progress_stage: str = "failed"
    ) -> RunStatus:
        """Record a failed attempt, with the error that ended it."""
        envelope = self._load_envelope(run_id)
        status = self._status(envelope)
        if status.state in _TERMINAL_STATES:
            raise ResearchRunStoreError(
                f"run {run_id!r} is already {status.state.value}; a terminal "
                "attempt is never re-decided"
            )
        ended = self._now()
        updated = self._replace_status(
            status,
            state=RunState.FAILED,
            ended_at=ended,
            elapsed_seconds=self._elapsed(envelope, status, ended),
            progress_stage=progress_stage,
            error=error,
        )
        self._save_envelope(run_id, updated, worker=None)
        return updated

    def cancel_run(self, run_id: str, *, reason: str = "") -> RunStatus:
        """Cancel an attempt.  Cancellation is a terminal state, not a delete."""
        envelope = self._load_envelope(run_id)
        status = self._status(envelope)
        if status.state in _TERMINAL_STATES:
            raise ResearchRunStoreError(
                f"run {run_id!r} is already {status.state.value}; a terminal "
                "attempt is never re-decided"
            )
        ended = self._now()
        updated = self._replace_status(
            status,
            state=RunState.CANCELLED,
            ended_at=ended,
            elapsed_seconds=self._elapsed(envelope, status, ended),
            progress_stage="cancelled",
            reason_codes=(reason,) if reason else (),
        )
        self._save_envelope(run_id, updated, worker=None)
        return updated

    def interrupt_run(self, run_id: str, *, reason: str = "worker death") -> RunStatus:
        """Record that the worker of a running attempt died.

        An interrupted attempt has no successful report: it carries no
        ``result_ref``, and the artifacts it did write stay readable as
        evidence of what was produced before the interruption.
        """
        envelope = self._load_envelope(run_id)
        status = self._status(envelope)
        if status.state in _TERMINAL_STATES:
            raise ResearchRunStoreError(
                f"run {run_id!r} is already {status.state.value}; a terminal "
                "attempt is never re-decided"
            )
        ended = self._now()
        updated = self._replace_status(
            status,
            state=RunState.INTERRUPTED,
            ended_at=ended,
            elapsed_seconds=self._elapsed(envelope, status, ended),
            progress_stage="interrupted",
            error=RunError(
                code="worker_interrupted",
                stage=status.progress_stage or "running",
                message=reason,
            ),
        )
        self._save_envelope(run_id, updated, worker=None)
        return updated

    def reconcile_interrupted(self) -> tuple[str, ...]:
        """Turn attempts whose worker died into ``INTERRUPTED`` attempts.

        An attempt left in ``RUNNING`` by a dead worker is not a run in
        progress, it is an interruption that nobody recorded.  The worker
        record carries the process id and the host, so an attempt started on
        another machine is left alone: this process cannot judge it.

        Returns the ids of the attempts it interrupted.
        """
        interrupted: list[str] = []
        for run_id in self.run_ids():
            envelope = self._load_envelope(run_id)
            status = self._status(envelope)
            if status.state is not RunState.RUNNING:
                continue
            worker = envelope.get("worker")
            if not isinstance(worker, Mapping):
                continue
            if self._worker_is_alive(worker):
                continue
            self.interrupt_run(run_id, reason="the worker process is gone")
            interrupted.append(run_id)
        return tuple(interrupted)

    def _worker_is_alive(self, worker: Mapping[str, Any]) -> bool:
        """Whether the recorded worker is still running.

        An attempt recorded on another host cannot be judged from here, so it
        is reported as alive: interrupting another machine's live attempt
        would be worse than leaving a stale one for its own supervisor.
        """
        hostname = str(worker.get("hostname", ""))
        if hostname and hostname != socket.gethostname():
            return True
        try:
            pid = int(worker.get("pid", -1))
        except (TypeError, ValueError):
            return False
        if pid <= 0:
            return False
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        except OSError:
            return True
        return True

    # ------------------------------------------------------------------ reads

    def get(self, run_id: str) -> RunStatus:
        """The status of run *run_id*.

        An unknown run is an error.  A read never materializes a run, and it
        never invents a default one.
        """
        return self._status(self._load_envelope(run_id))

    def run_ids(self) -> tuple[str, ...]:
        """Every run id in the store, sorted."""
        if not self._runs_dir.is_dir():
            return ()
        return tuple(
            sorted(
                entry.name
                for entry in self._runs_dir.iterdir()
                if entry.is_dir() and (entry / "run.json").is_file()
            )
        )

    def runs(self) -> tuple[RunStatus, ...]:
        """Every recorded attempt, oldest first."""
        statuses = [self.get(run_id) for run_id in self.run_ids()]
        statuses.sort(key=lambda status: (status.submitted_at, status.run_id))
        return tuple(statuses)

    def attempts(self, manifest_hash: str) -> tuple[RunStatus, ...]:
        """Every attempt made against the inputs identified by *manifest_hash*.

        Several attempts of the same inputs are normal and are all kept: the
        identity is shared, the attempt is not.
        """
        matching = [
            status for status in self.runs() if status.manifest_hash == manifest_hash
        ]
        matching.sort(key=lambda status: (status.submitted_at, status.run_id))
        return tuple(matching)

    def reusable_result(self, manifest_hash: str) -> RunStatus | None:
        """The latest COMPLETED attempt for *manifest_hash*, or ``None``.

        The manifest hash already covers the spec hashes, the lake snapshot id
        and the execution (fill) model version, so a match is the same
        experiment on the same data: its recorded result is reused instead of
        recomputed.  A lookup records nothing.
        """
        done = [s for s in self.attempts(manifest_hash) if s.state is RunState.COMPLETED]
        return done[-1] if done else None

    def manifest_bytes(self, run_id: str) -> bytes:
        """The canonical manifest bytes persisted for *run_id*."""
        path = self._run_dir(run_id) / "manifest.json"
        if not path.is_file():
            raise ResearchRunStoreError(f"run {run_id!r} has no persisted manifest")
        return path.read_bytes()

    def manifest_payload(self, run_id: str) -> dict[str, Any]:
        """The persisted canonical manifest payload, decoded."""
        document = json.loads(self.manifest_bytes(run_id).decode("utf-8"))
        if not isinstance(document, dict):
            raise ResearchRunStoreError(
                f"the persisted manifest of run {run_id!r} is not a JSON object"
            )
        return document

    def manifest_hash(self, run_id: str) -> str:
        """The identity of the inputs of *run_id*, re-hashed from the file."""
        digest = _sha256(self.manifest_bytes(run_id))
        recorded = self.get(run_id).manifest_hash
        if digest != recorded:
            raise ResearchRunStoreError(
                f"the persisted manifest of run {run_id!r} hashes to {digest!r} "
                f"but the run records {recorded!r}; the stored identity was edited"
            )
        return digest

    def result_bytes(self, run_id: str) -> bytes:
        """The stored result bytes of *run_id*."""
        status = self.get(run_id)
        if status.result_ref is None:
            raise ResearchRunStoreError(
                f"run {run_id!r} has no result; it is {status.state.value}"
            )
        path = self._blob_path(status.result_ref)
        if not path.is_file():
            raise ResearchRunStoreError(
                f"the result blob of run {run_id!r} is missing from the store"
            )
        payload = path.read_bytes()
        digest = _sha256(payload)
        if digest != status.result_ref:
            raise ResearchRunStoreError(
                f"the result blob of run {run_id!r} hashes to {digest!r} but the "
                f"run records {status.result_ref!r}"
            )
        return payload

    def read_artifact(self, run_id: str, name: str) -> ArtifactBytes:
        """The artifact *name* of run *run_id*."""
        safe_name = validate_artifact_name(name)
        artifacts = self._read_artifacts(run_id)
        entry = artifacts.get(safe_name)
        if entry is None:
            raise ResearchRunStoreError(
                f"run {run_id!r} has no artifact named {safe_name!r}"
            )
        digest = str(entry["sha256"])
        path = self._blob_path(digest)
        if not path.is_file():
            raise ResearchRunStoreError(
                f"the artifact blob of {safe_name!r} is missing from the store"
            )
        payload = path.read_bytes()
        if _sha256(payload) != digest:
            raise ResearchRunStoreError(
                f"the artifact blob of {safe_name!r} does not match its digest"
            )
        return ArtifactBytes(
            name=safe_name,
            media_type=str(entry.get("media_type", "application/octet-stream")),
            sha256=digest,
            bytes=payload,
        )

    def list_artifacts(self, run_id: str) -> tuple[ArtifactBytes, ...]:
        """Every artifact of run *run_id*, sorted by name."""
        artifacts = self._read_artifacts(run_id)
        return tuple(
            self.read_artifact(run_id, name) for name in sorted(artifacts)
        )

    # --------------------------------------------------------------- internals

    def _run_document(self, run_id: str) -> Path:
        return self._run_dir(run_id) / "run.json"

    def _load_envelope(self, run_id: str) -> dict[str, Any]:
        path = self._run_document(run_id)
        if not path.is_file():
            raise ResearchRunStoreError(f"unknown run {run_id!r}")
        document = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(document, dict):
            raise ResearchRunStoreError(
                f"the run envelope of {run_id!r} is not a JSON object"
            )
        version = document.get("schema_version")
        if version != STORE_SCHEMA_VERSION:
            raise ResearchRunStoreError(
                f"run {run_id!r} uses envelope schema {version!r}; this store "
                f"reads version {STORE_SCHEMA_VERSION}"
            )
        return document

    def _save_envelope(
        self,
        run_id: str,
        status: RunStatus,
        *,
        worker: Mapping[str, Any] | None,
    ) -> None:
        document = {
            "schema_version": STORE_SCHEMA_VERSION,
            "status": _domain_to_dict(status),
            "worker": dict(worker) if worker is not None else None,
        }
        _atomic_write(self._run_document(run_id), _canonical_json(document))

    @staticmethod
    def _status(envelope: Mapping[str, Any]) -> RunStatus:
        status = envelope.get("status")
        if not isinstance(status, Mapping):
            raise ResearchRunStoreError("a run envelope carries no status")
        return _domain_from_dict(RunStatus, dict(status))

    @staticmethod
    def _replace_status(status: RunStatus, **changes: Any) -> RunStatus:
        """The same status with *changes* applied.

        The domain contract does the validating: ``replace`` rebuilds the
        frozen dataclass, so a ``COMPLETED`` status without a result or a
        ``FAILED`` status without an error is refused by the contract rather
        than by a check written twice here.
        """
        return replace(status, **changes)

    def _elapsed(
        self, envelope: Mapping[str, Any], status: RunStatus, ended: datetime
    ) -> float | None:
        """The measured duration of the attempt, in seconds.

        The duration is the difference of two readings of the monotonic clock:
        one taken when the attempt started and one taken now.  When the
        attempt never started there is no duration to report, and ``None`` is
        returned rather than a made-up number.
        """
        worker = envelope.get("worker")
        if not isinstance(worker, Mapping):
            return None
        try:
            started = float(worker["monotonic_start"])
        except (KeyError, TypeError, ValueError):
            started = None
        if started is not None:
            now = self._monotonic()
            if now < started:
                raise ResearchRunStoreError(
                    "the monotonic clock moved backwards; the duration of "
                    f"run {status.run_id!r} cannot be measured"
                )
            return now - started
        if status.started_at is None:
            return None
        return (ended - status.started_at).total_seconds()

    def _read_artifacts(self, run_id: str) -> dict[str, dict[str, Any]]:
        path = self._run_dir(run_id) / "artifacts.json"
        if not path.is_file():
            return {}
        document = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(document, dict):
            raise ResearchRunStoreError(
                f"the artifact index of run {run_id!r} is not a JSON object"
            )
        return {str(name): dict(entry) for name, entry in document.items()}

    def _write_blob(self, payload: bytes, digest: str) -> None:
        """Write *payload* to its content-addressed blob path.

        The path is the digest, so a blob that exists already holds exactly
        these bytes -- unless the file was tampered with, which is checked
        rather than assumed.
        """
        path = self._blob_path(digest)
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists():
            if path.read_bytes() != payload:
                raise ResearchRunStoreError(
                    f"the content-addressed blob {digest!r} already holds "
                    "different bytes; the store is inconsistent"
                )
            return
        try:
            handle = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
        except FileExistsError:
            if path.read_bytes() != payload:
                raise ResearchRunStoreError(
                    f"the content-addressed blob {digest!r} already holds "
                    "different bytes; the store is inconsistent"
                ) from None
            return
        with os.fdopen(handle, "wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())

    @staticmethod
    def _parse_manifest(canonical: bytes) -> dict[str, Any]:
        try:
            document = json.loads(canonical.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ResearchRunStoreError(
                f"the manifest's canonical bytes are not JSON: {exc}"
            ) from exc
        if not isinstance(document, dict):
            raise ResearchRunStoreError(
                "the manifest's canonical bytes are not a JSON object"
            )
        return document

    @staticmethod
    def _declared_input(entry: Mapping[str, Any]) -> InputFile:
        """The declared input file, validated by the domain contract.

        The domain's :class:`~tradex_domain.research.InputFile` refuses an
        absolute path, a parent-directory escape and a credential-shaped
        path, so a manifest that declares one is refused here rather than
        resolved.  The contract error is re-raised as a store error so a
        caller has one exception type to catch.
        """
        try:
            return InputFile(
                path=str(entry.get("path", "")),
                sha256=str(entry.get("sha256", "")),
                bytes=int(entry.get("bytes", -1)),
            )
        except (ContractValidationError, TypeError, ValueError) as exc:
            raise ResearchRunStoreError(
                f"a declared input file is not a valid input: {exc}"
            ) from exc

    def _verify_declared_inputs(self, payload: Mapping[str, Any]) -> None:
        """Check every input file the manifest declares, before and after a run.

        C09: input files are immutable and are checked before and after the
        run.  Mutating a file without changing its path invalidates the run,
        so a mismatch is a refusal -- the run does not start, or does not
        complete.
        """
        declared = payload.get("input_files") or []
        if not declared:
            return
        if self._input_root is None:
            raise ResearchRunStoreError(
                "the manifest declares input files but this store has no "
                "input_root; the files cannot be checked, so the run is refused"
            )
        root = self._input_root.resolve()
        for entry in declared:
            if not isinstance(entry, Mapping):
                raise ResearchRunStoreError(
                    "a declared input file is not an object"
                )
            declared_file = self._declared_input(entry)
            target = (root / declared_file.path).resolve()
            if root != target and root not in target.parents:
                raise ResearchRunStoreError(
                    f"the declared input file {declared_file.path!r} resolves "
                    "outside the store's input root"
                )
            if not target.is_file():
                raise ResearchRunStoreError(
                    f"the declared input file {declared_file.path!r} does not "
                    f"exist under {self._input_root}"
                )
            payload_bytes = target.read_bytes()
            digest = _sha256(payload_bytes)
            if len(payload_bytes) != declared_file.bytes or digest != declared_file.sha256:
                raise ResearchRunStoreError(
                    f"the declared input file {declared_file.path!r} changed: it "
                    f"is {len(payload_bytes)} bytes with sha256 {digest!r}, the "
                    f"manifest declares {declared_file.bytes} bytes with sha256 "
                    f"{declared_file.sha256!r}. A run over mutated inputs cannot "
                    "be reproduced, so it is refused."
                )
