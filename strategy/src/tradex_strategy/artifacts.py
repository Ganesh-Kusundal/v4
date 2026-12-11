"""Versioned strategy and research artifacts."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import MISSING, dataclass, field, fields, replace
from datetime import UTC, datetime
from enum import StrEnum
from types import MappingProxyType
from typing import Any

from tradex_domain.research import (
    InputFile,
    ProvenanceQuality,
    require_strict_input_hashes,
)

#: Schema version of the extended (C09) experiment manifest. A manifest
#: written before the extension has no ``schema_version`` and is treated as
#: a legacy (``LEGACY`` provenance) manifest by :meth:`ExperimentManifest.
#: with_provenance`, which upgrades it.
MANIFEST_SCHEMA_VERSION = 1


class ApprovalState(StrEnum):
    DRAFT = "draft"
    APPROVED = "approved"
    RETIRED = "retired"


def _freeze_value(value: Any) -> Any:
    """A deeply immutable copy of *value*.

    A manifest's identity is the hash of its canonical payload, so a value
    the caller can still mutate is a value that can change the identity
    *after* the identity was recorded.  Mappings become read-only views and
    sequences become tuples; anything else (JSON has no other shape) is
    stored as it is.
    """
    if isinstance(value, Mapping):
        return MappingProxyType(
            {key: _freeze_value(item) for key, item in value.items()}
        )
    if isinstance(value, (list, tuple)):
        return tuple(_freeze_value(item) for item in value)
    return value


def _thaw_value(value: Any) -> Any:
    """The JSON-safe form of a frozen *value*.

    The inverse of :func:`_freeze_value` for the shapes JSON can carry: a
    mapping is a dict again and a sequence is a list again, so the canonical
    bytes of a manifest are the same whether it was frozen or not.
    """
    if isinstance(value, Mapping):
        return {str(key): _thaw_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_thaw_value(item) for item in value]
    return value


def _decode_instant(value: Any, name: str) -> datetime:
    """A timezone-aware instant from an ISO 8601 string.

    A naive instant is refused rather than pinned to UTC: a manifest whose
    creation time is ambiguous cannot be compared with another manifest's.
    """
    if isinstance(value, datetime):
        instant = value
    elif isinstance(value, str):
        try:
            instant = datetime.fromisoformat(value)
        except ValueError as exc:
            raise ValueError(
                f"{name} must be an ISO 8601 instant, got {value!r}"
            ) from exc
    else:
        raise ValueError(f"{name} must be an ISO 8601 instant, got {value!r}")
    if instant.tzinfo is None or instant.utcoffset() is None:
        raise ValueError(f"{name} must be timezone-aware, got naive {value!r}")
    return instant


def _decode_input_file(item: Any) -> InputFile:
    """One declared input file from its document form.

    Unknown or missing fields are refused: a declared input that lost a
    field is a declared input nobody can verify.
    """
    if not isinstance(item, Mapping):
        raise ValueError(f"an input file must be an object, got {item!r}")
    payload = {
        str(key): value for key, value in item.items() if not str(key).startswith("__")
    }
    unknown = sorted(set(payload) - {"path", "sha256", "bytes"})
    if unknown:
        raise ValueError(f"unknown input file field(s): {unknown}")
    missing = sorted({"path", "sha256", "bytes"} - set(payload))
    if missing:
        raise ValueError(f"missing input file field(s): {missing}")
    return InputFile(
        path=str(payload["path"]),
        sha256=str(payload["sha256"]),
        bytes=int(payload["bytes"]),
    )


@dataclass(frozen=True, slots=True)
class StrategyArtifact:
    strategy_id: str
    version: str
    parameters: dict[str, Any] = field(default_factory=dict)
    feature_version: str = "unversioned"
    dataset_version: str = "unversioned"
    universe_version: str = "unversioned"
    execution_policy_version: str = "unversioned"
    code_revision: str = "unknown"
    approval: ApprovalState = ApprovalState.DRAFT

    def __post_init__(self) -> None:
        if not self.strategy_id.strip() or not self.version.strip():
            raise ValueError("strategy artifact requires strategy_id and version")
        if self.approval is ApprovalState.APPROVED and self.code_revision == "unknown":
            raise ValueError("approved strategy artifact requires a code revision")

    @property
    def artifact_id(self) -> str:
        payload = json.dumps(
            {
                "strategy_id": self.strategy_id,
                "version": self.version,
                "parameters": self.parameters,
                "feature_version": self.feature_version,
                "dataset_version": self.dataset_version,
                "universe_version": self.universe_version,
                "execution_policy_version": self.execution_policy_version,
                "code_revision": self.code_revision,
            },
            sort_keys=True,
            separators=(",", ":"),
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:24]


@dataclass(frozen=True, slots=True)
class ExperimentManifest:
    """Immutable description of one experiment attempt.

    **Shape choice (blueprint C09).** The C09 fields are appended to this
    existing manifest as *defaulted* fields instead of being a separate
    versioned model: a manifest written before the extension still
    constructs unchanged, and :meth:`with_provenance` upgrades a legacy
    manifest into a fully-provenanced one. The C09 names that already
    existed under a different name are NOT duplicated — ``random_seed`` is
    the C09 ``seed`` and ``split_definition`` is the C09
    ``validation_split_definition``.

    ``manifest_hash`` is the full SHA256 of the canonical identity payload
    (:meth:`canonical_bytes`).  The only field left out of the identity is
    ``created_at``: a timestamp does not affect execution.  The manifest
    carries no run identifier at all -- the attempt has its own id and its
    own measured instants on the run record -- while ``experiment_id`` *is*
    part of the identity, because it names the experiment these inputs
    belong to and two experiments over the same inputs are two different
    things to compare.  No credential, token, account secret or live
    runtime file may enter a manifest -- the input-file paths are screened
    for that.
    """

    experiment_id: str
    dataset_hash: str
    universe_hash: str
    feature_version: str
    label_definition: str
    split_definition: str
    parameters: Mapping[str, Any]
    search_budget: int
    random_seed: int
    code_revision: str
    cost_assumptions: Mapping[str, Any] = field(default_factory=dict)
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    # -- C09 provenance fields (all defaulted: legacy manifests still build)
    schema_version: int = MANIFEST_SCHEMA_VERSION
    source_tree_hash: str = ""
    dependency_lock_hash: str = ""
    data_snapshot_id: str = ""
    input_files: tuple[InputFile, ...] = ()
    universe_membership_hash: str = ""
    calendar_version_hash: str = ""
    action_evidence_hash: str = ""
    availability_policy: str = ""
    screen_spec_hash: str = ""
    selection_policy_hash: str = ""
    strategy_artifact_ids: tuple[str, ...] = ()
    account_and_strategy_risk_policy: Mapping[str, Any] = field(default_factory=dict)
    fee_schedule_hashes: tuple[str, ...] = ()
    execution_model_version: str = ""
    clock_ordering_policy: str = ""
    warmup_policy: str = ""
    provenance_quality: ProvenanceQuality = ProvenanceQuality.LEGACY

    def __post_init__(self) -> None:
        if not self.experiment_id.strip():
            raise ValueError("experiment_id is required")
        if self.search_budget <= 0:
            raise ValueError("search_budget must be positive")
        if self.provenance_quality is ProvenanceQuality.STRICT:
            # A strict manifest without every input hash cannot be reproduced
            # or attributed, so the missing hashes are a refusal, not a warning.
            require_strict_input_hashes(self._strict_hashes())
        # The identity is the hash of the canonical payload, so the payload's
        # contents must not be mutable behind the manifest's back.  The
        # mapping fields are frozen here, on construction, so the identity a
        # caller reads is the identity that was recorded.
        object.__setattr__(self, "parameters", _freeze_value(self.parameters))
        object.__setattr__(
            self, "cost_assumptions", _freeze_value(self.cost_assumptions)
        )
        object.__setattr__(
            self,
            "account_and_strategy_risk_policy",
            _freeze_value(self.account_and_strategy_risk_policy),
        )

    def _strict_hashes(self) -> dict[str, str]:
        return {
            "source_tree_hash": self.source_tree_hash,
            "dependency_lock_hash": self.dependency_lock_hash,
            "data_snapshot_id": self.data_snapshot_id,
            "universe_membership_hash": self.universe_membership_hash,
            "calendar_version_hash": self.calendar_version_hash,
            "action_evidence_hash": self.action_evidence_hash,
            "screen_spec_hash": self.screen_spec_hash,
            "selection_policy_hash": self.selection_policy_hash,
        }

    # -- immutable identity ---------------------------------------------
    def canonical_payload(self) -> dict[str, Any]:
        """The identity payload hashed into :attr:`manifest_hash`.

        Everything that affects execution, and nothing that does not:
        ``created_at`` is excluded on purpose.  ``experiment_id`` is kept,
        because it names the experiment the inputs belong to.  The frozen
        mapping fields are thawed here, so the canonical bytes
        of a manifest are the same whether or not it was frozen.
        """
        payload: dict[str, Any] = {}
        for spec in fields(self):
            if spec.name == "created_at":
                continue
            value = getattr(self, spec.name)
            if isinstance(value, tuple) and value and hasattr(value[0], "to_dict"):
                payload[spec.name] = [item.to_dict() for item in value]
            elif hasattr(value, "to_dict"):
                payload[spec.name] = value.to_dict()
            elif isinstance(value, Mapping):
                payload[spec.name] = _thaw_value(value)
            else:
                payload[spec.name] = value
        return payload

    def canonical_bytes(self) -> bytes:
        """Canonical JSON bytes of :meth:`canonical_payload`."""
        return json.dumps(
            self.canonical_payload(),
            sort_keys=True,
            separators=(",", ":"),
            default=str,
        ).encode("utf-8")

    @property
    def manifest_hash(self) -> str:
        """Full SHA256 of the canonical inputs."""
        return hashlib.sha256(self.canonical_bytes()).hexdigest()

    # -- document form --------------------------------------------------
    def to_dict(self) -> dict[str, Any]:
        """The manifest as a JSON-safe document, ``created_at`` included.

        The *identity* is :meth:`canonical_bytes`, which deliberately leaves
        ``created_at`` out.  This document is the other thing a durable
        store needs: the whole manifest, readable and re-readable, with the
        fields spelled out rather than hashed.
        """
        document = self.canonical_payload()
        document["input_files"] = [
            {"path": item.path, "sha256": item.sha256, "bytes": item.bytes}
            for item in self.input_files
        ]
        document["provenance_quality"] = self.provenance_quality.value
        document["created_at"] = self.created_at.isoformat()
        return document

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> ExperimentManifest:
        """Decode a manifest document, refusing unknown and missing fields.

        A manifest that lost a field, or that carries a field this version
        does not know, is not a manifest: decoding it leniently would
        produce a manifest whose identity says something the document does
        not.  Unknown fields are therefore a refusal, and so are missing
        required ones.
        """
        if not isinstance(data, Mapping):
            raise ValueError(f"a manifest document must be an object, got {data!r}")
        payload = {
            str(key): value
            for key, value in data.items()
            if not str(key).startswith("__")
        }
        known = {spec.name for spec in fields(cls)}
        unknown = sorted(set(payload) - known)
        if unknown:
            raise ValueError(f"unknown manifest field(s): {unknown}")
        required = {
            spec.name
            for spec in fields(cls)
            if spec.default is MISSING and spec.default_factory is MISSING
        }
        missing = sorted(required - set(payload))
        if missing:
            raise ValueError(f"missing required manifest field(s): {missing}")
        kwargs: dict[str, Any] = dict(payload)
        if "created_at" in kwargs:
            kwargs["created_at"] = _decode_instant(kwargs["created_at"], "created_at")
        if "input_files" in kwargs:
            kwargs["input_files"] = tuple(
                _decode_input_file(item) for item in kwargs["input_files"] or ()
            )
        if "provenance_quality" in kwargs:
            quality = kwargs["provenance_quality"]
            if isinstance(quality, str):
                kwargs["provenance_quality"] = ProvenanceQuality(quality)
        for name in ("strategy_artifact_ids", "fee_schedule_hashes"):
            if kwargs.get(name) is not None:
                kwargs[name] = tuple(kwargs[name])
        for name in (
            "parameters",
            "cost_assumptions",
            "account_and_strategy_risk_policy",
        ):
            if kwargs.get(name) is not None:
                kwargs[name] = dict(kwargs[name])
        return cls(**kwargs)

    # -- builder --------------------------------------------------------
    @classmethod
    def with_provenance(
        cls,
        manifest: ExperimentManifest,
        *,
        source_tree_hash: str,
        dependency_lock_hash: str,
        data_snapshot_id: str,
        universe_membership_hash: str,
        calendar_version_hash: str,
        action_evidence_hash: str,
        screen_spec_hash: str,
        selection_policy_hash: str,
        availability_policy: str,
        execution_model_version: str,
        clock_ordering_policy: str,
        warmup_policy: str,
        strategy_artifact_ids: tuple[str, ...] = (),
        account_and_strategy_risk_policy: Mapping[str, Any] | None = None,
        fee_schedule_hashes: tuple[str, ...] = (),
        input_files: tuple[InputFile, ...] = (),
        provenance_quality: ProvenanceQuality = ProvenanceQuality.STRICT,
    ) -> ExperimentManifest:
        """Upgrade a (possibly legacy) manifest with the C09 evidence.

        The builder is the only supported way to turn a legacy manifest
        into a strict one: it fills the provenance fields and lets
        ``__post_init__`` refuse the result when a required input hash is
        missing.
        """
        return replace(
            manifest,
            schema_version=MANIFEST_SCHEMA_VERSION,
            source_tree_hash=source_tree_hash,
            dependency_lock_hash=dependency_lock_hash,
            data_snapshot_id=data_snapshot_id,
            universe_membership_hash=universe_membership_hash,
            calendar_version_hash=calendar_version_hash,
            action_evidence_hash=action_evidence_hash,
            screen_spec_hash=screen_spec_hash,
            selection_policy_hash=selection_policy_hash,
            availability_policy=availability_policy,
            execution_model_version=execution_model_version,
            clock_ordering_policy=clock_ordering_policy,
            warmup_policy=warmup_policy,
            strategy_artifact_ids=strategy_artifact_ids,
            account_and_strategy_risk_policy=(
                account_and_strategy_risk_policy or {}
            ),
            fee_schedule_hashes=fee_schedule_hashes,
            input_files=input_files,
            provenance_quality=provenance_quality,
        )


@dataclass(frozen=True, slots=True)
class StrategySnapshot:
    """Point-in-time snapshot of a strategy runtime's mutable state.

    Captured by ``StrategyRuntime.snapshot()`` and consumed by
    ``StrategyRuntime.restore()``.  Frozen so it is safe to pass around
    and store without defensive copying.
    """

    strategy_id: str
    version: str
    lifecycle: str  # StrategyLifecycle value at capture time
    state: dict[str, Any] = field(default_factory=dict)
    artifact_id: str | None = None
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))

    def __post_init__(self) -> None:
        if not self.strategy_id.strip():
            raise ValueError("StrategySnapshot requires strategy_id")


@dataclass(frozen=True, slots=True)
class StrategyRestoreResult:
    """Result returned by ``StrategyRuntime.restore(snapshot)``."""

    success: bool
    error: str | None = None


