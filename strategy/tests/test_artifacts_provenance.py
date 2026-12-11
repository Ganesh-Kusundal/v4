"""The C09 experiment manifest is a durable identity, not a convenience object.

T20 persists a run's inputs, so the manifest that describes them has to
survive a round trip and has to keep meaning the same thing afterwards.  Three
properties carry that weight, and they are what this file pins:

* **the identity is the canonical bytes.**  ``manifest_hash`` is the SHA256 of
  :meth:`ExperimentManifest.canonical_bytes`, so hashing the persisted bytes
  re-derives the recorded identity;
* **the identity cannot move under the caller.**  A manifest whose parameter
  mapping can still be edited after construction would change its own hash
  after the hash was recorded, so the mapping fields are frozen on
  construction;
* **the document form is strict.**  A manifest document with an unknown field
  or a missing required field is refused, because a lenient decode would
  build a manifest whose identity claims more (or less) than the document
  says.

These are hand-written cases about the manifest *mechanics*.  No market data,
no experiment result and no trading outcome appears here; the manifest is a
description of an experiment, never its result.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from tradex_domain.research import (
    ContractValidationError,
    InputFile,
    ProvenanceQuality,
)
from tradex_strategy.artifacts import MANIFEST_SCHEMA_VERSION, ExperimentManifest

#: A fixed instant, so a failure is reproducible and not a race.
_CREATED_AT = datetime(2026, 12, 9, 15, 30, 6, tzinfo=UTC)


def _manifest(**overrides: object) -> ExperimentManifest:
    """A legacy-shaped manifest: minimal, and honestly labelled LEGACY."""
    fields: dict[str, object] = {
        "experiment_id": "exp-1",
        "dataset_hash": "d1",
        "universe_hash": "u1",
        "feature_version": "f1",
        "label_definition": "next-open",
        "split_definition": "walk-forward",
        "parameters": {"fast": 5, "slow": 20},
        "search_budget": 10,
        "random_seed": 7,
        "code_revision": "abc123",
        "created_at": _CREATED_AT,
    }
    fields.update(overrides)
    return ExperimentManifest(**fields)  # type: ignore[arg-type]


def _strict_manifest(**overrides: object) -> ExperimentManifest:
    """A manifest carrying the full C09 evidence, one real input file."""
    fields: dict[str, object] = {
        "experiment_id": "exp-strict",
        "dataset_hash": "d1",
        "universe_hash": "u1",
        "feature_version": "f1",
        "label_definition": "next-open",
        "split_definition": "walk-forward",
        "parameters": {"fast": 5},
        "search_budget": 10,
        "random_seed": 7,
        "code_revision": "abc123",
        "created_at": _CREATED_AT,
        "source_tree_hash": "1" * 64,
        "dependency_lock_hash": "2" * 64,
        "data_snapshot_id": "snapshot-1",
        "universe_membership_hash": "3" * 64,
        "calendar_version_hash": "4" * 64,
        "action_evidence_hash": "5" * 64,
        "screen_spec_hash": "6" * 64,
        "selection_policy_hash": "7" * 64,
        "availability_policy": "availability-v1",
        "execution_model_version": "execution-v1",
        "clock_ordering_policy": "fifo-by-source-sequence",
        "warmup_policy": "warmup-v1",
        "strategy_artifact_ids": ("artifact-sma-1",),
        "fee_schedule_hashes": ("8" * 64,),
        "input_files": (
            InputFile(path="inputs/ohlcv.parquet", sha256="9" * 64, bytes=1024),
        ),
        "provenance_quality": ProvenanceQuality.STRICT,
    }
    fields.update(overrides)
    return ExperimentManifest(**fields)  # type: ignore[arg-type]


# --------------------------------------------------------------------- identity


def test_the_manifest_hash_is_the_hash_of_the_canonical_bytes() -> None:
    import hashlib

    manifest = _manifest()
    assert manifest.manifest_hash == hashlib.sha256(manifest.canonical_bytes()).hexdigest()


def test_the_canonical_bytes_are_stable_across_calls() -> None:
    manifest = _manifest()
    assert manifest.canonical_bytes() == manifest.canonical_bytes()


def test_the_creation_timestamp_is_outside_the_identity() -> None:
    """C09: a timestamp that does not affect execution is not part of the hash."""
    first = _manifest()
    second = _manifest(created_at=_CREATED_AT + timedelta(days=1))
    assert first.manifest_hash == second.manifest_hash


def test_a_changed_parameter_changes_the_identity() -> None:
    """The control for the timestamp rule: what *does* affect execution does."""
    first = _manifest()
    second = _manifest(parameters={"fast": 6, "slow": 20})
    assert first.manifest_hash != second.manifest_hash


def test_the_key_order_of_the_parameters_does_not_change_the_identity() -> None:
    first = _manifest(parameters={"fast": 5, "slow": 20})
    second = _manifest(parameters={"slow": 20, "fast": 5})
    assert first.manifest_hash == second.manifest_hash


def test_the_schema_version_is_part_of_the_identity() -> None:
    manifest = _manifest(schema_version=MANIFEST_SCHEMA_VERSION)
    assert manifest.schema_version == MANIFEST_SCHEMA_VERSION
    assert "schema_version" in manifest.canonical_payload()


def test_only_the_creation_timestamp_is_left_out_of_the_identity() -> None:
    """The excluded set is exactly ``created_at``, so the docstring cannot drift.

    The manifest's own docstring says which field is outside the identity.
    This test pins that claim against the dataclass, so a field added to the
    manifest later cannot quietly fall out of (or into) the hash without
    this test failing.
    """
    from dataclasses import fields

    manifest = _manifest()
    payload = manifest.canonical_payload()
    declared = {spec.name for spec in fields(manifest)}
    assert set(payload) == declared - {"created_at"}
    assert "created_at" not in payload


def test_the_experiment_identifier_is_part_of_the_identity() -> None:
    """Two experiments over the same inputs are two different things.

    The run store derives an attempt's id from the manifest identity, so an
    identity that ignored the experiment name would merge two experiments
    into one attempt sequence.
    """
    first = _manifest(experiment_id="exp-1")
    second = _manifest(experiment_id="exp-2")
    assert first.manifest_hash != second.manifest_hash
    assert "experiment_id" in first.canonical_payload()


# ------------------------------------------------------------- frozen identity


def test_the_parameters_cannot_be_edited_after_construction() -> None:
    """A manifest whose inputs can still change is not an identity.

    The manifest is frozen, so a caller that reaches for the parameters gets
    a refusal rather than a silent change to the hash that was recorded.
    """
    manifest = _manifest()
    with pytest.raises(TypeError):
        manifest.parameters["fast"] = 999  # type: ignore[index]


def test_a_caller_mutation_does_not_reach_the_manifest() -> None:
    """The mapping handed in is copied, not captured.

    The caller keeps a reference to the dict it passed.  If the manifest
    shared it, an edit made after construction -- by the caller, by a
    framework, by an accident -- would change the identity the caller
    already recorded.
    """
    parameters = {"fast": 5}
    manifest = _manifest(parameters=parameters)
    recorded = manifest.manifest_hash

    parameters["fast"] = 999
    parameters["slow"] = 20

    assert manifest.manifest_hash == recorded
    assert manifest.parameters["fast"] == 5


def test_a_nested_mapping_cannot_be_edited_after_construction() -> None:
    manifest = _manifest(parameters={"nested": {"fast": 5}})
    with pytest.raises(TypeError):
        manifest.parameters["nested"]["fast"] = 999  # type: ignore[index]


def test_the_frozen_parameters_still_serialize_to_the_same_canonical_bytes() -> None:
    """Freezing must not change what is hashed.

    The canonical payload thaws the frozen mappings again, so a manifest
    written before the freeze and one written after it have the same
    identity for the same content.
    """
    frozen = _manifest(parameters={"fast": 5, "slow": 20})
    plain = {
        "experiment_id": "exp-1",
        "dataset_hash": "d1",
        "universe_hash": "u1",
        "feature_version": "f1",
        "label_definition": "next-open",
        "split_definition": "walk-forward",
        "parameters": {"fast": 5, "slow": 20},
        "search_budget": 10,
        "random_seed": 7,
        "code_revision": "abc123",
        "created_at": _CREATED_AT,
    }
    assert frozen.canonical_bytes() == ExperimentManifest(**plain).canonical_bytes()


# ------------------------------------------------------------------- documents


def test_the_document_form_round_trips() -> None:
    manifest = _strict_manifest()
    document = manifest.to_dict()

    decoded = ExperimentManifest.from_dict(document)

    assert decoded == manifest
    assert decoded.manifest_hash == manifest.manifest_hash


def test_the_document_carries_the_creation_timestamp_and_the_bytes_do_not() -> None:
    """The document is the whole manifest; the identity is the execution part.

    ``created_at`` is in the document because a reader wants to know when the
    experiment was declared, and out of the hash because it does not affect
    what the experiment computed.
    """
    manifest = _manifest()
    document = manifest.to_dict()

    assert document["created_at"] == _CREATED_AT.isoformat()
    assert "created_at" not in manifest.canonical_payload()
    assert "created_at" not in manifest.canonical_bytes().decode("utf-8")


def test_the_document_round_trips_through_json() -> None:
    """A document that survives JSON is a document that can be persisted."""
    import json

    manifest = _strict_manifest()
    document = json.loads(json.dumps(manifest.to_dict()))

    decoded = ExperimentManifest.from_dict(document)

    assert decoded.manifest_hash == manifest.manifest_hash


def test_the_declared_input_files_survive_the_document() -> None:
    manifest = _strict_manifest()
    decoded = ExperimentManifest.from_dict(manifest.to_dict())

    assert decoded.input_files == manifest.input_files
    assert decoded.input_files[0].path == "inputs/ohlcv.parquet"


def test_an_unknown_field_is_refused() -> None:
    document = _manifest().to_dict()
    document["promotion_verdict"] = "PASSED"

    with pytest.raises(ValueError) as excinfo:
        ExperimentManifest.from_dict(document)

    assert "promotion_verdict" in str(excinfo.value)


def test_a_missing_required_field_is_refused() -> None:
    document = _manifest().to_dict()
    del document["random_seed"]

    with pytest.raises(ValueError) as excinfo:
        ExperimentManifest.from_dict(document)

    assert "random_seed" in str(excinfo.value)


def test_a_missing_input_file_field_is_refused() -> None:
    document = _strict_manifest().to_dict()
    del document["input_files"][0]["sha256"]

    with pytest.raises(ValueError) as excinfo:
        ExperimentManifest.from_dict(document)

    assert "sha256" in str(excinfo.value)


def test_a_naive_creation_timestamp_is_refused() -> None:
    """An ambiguous instant is not an instant."""
    document = _manifest().to_dict()
    document["created_at"] = "2026-12-09T15:30:06"

    with pytest.raises(ValueError) as excinfo:
        ExperimentManifest.from_dict(document)

    assert "timezone-aware" in str(excinfo.value)


def test_an_unknown_provenance_quality_is_refused() -> None:
    document = _manifest().to_dict()
    document["provenance_quality"] = "VERY_STRICT"

    with pytest.raises(ValueError):
        ExperimentManifest.from_dict(document)


def test_a_credential_shaped_input_path_is_refused_by_the_domain_contract() -> None:
    """The manifest never carries a credential or a live runtime file."""
    with pytest.raises(ContractValidationError):
        InputFile(path="secrets/token.txt", sha256="a" * 64, bytes=10)


# ------------------------------------------------------------------- provenance


def test_the_builder_upgrades_a_legacy_manifest_and_keeps_the_input_files() -> None:
    upgraded = ExperimentManifest.with_provenance(
        _manifest(),
        source_tree_hash="1" * 64,
        dependency_lock_hash="2" * 64,
        data_snapshot_id="snapshot-1",
        universe_membership_hash="3" * 64,
        calendar_version_hash="4" * 64,
        action_evidence_hash="5" * 64,
        screen_spec_hash="6" * 64,
        selection_policy_hash="7" * 64,
        availability_policy="availability-v1",
        execution_model_version="execution-v1",
        clock_ordering_policy="fifo-by-source-sequence",
        warmup_policy="warmup-v1",
        input_files=(InputFile(path="inputs/ohlcv.parquet", sha256="9" * 64, bytes=1024),),
    )

    assert upgraded.provenance_quality is ProvenanceQuality.STRICT
    assert upgraded.input_files[0].bytes == 1024
    assert len(upgraded.manifest_hash) == 64


def test_the_upgraded_manifest_keeps_the_identity_of_its_content() -> None:
    """The builder fills provenance; it does not rewrite the experiment.

    The input identity of the legacy manifest and of its strict upgrade are
    different (the upgrade carries more evidence), but the *experiment* --
    its id, dataset, parameters -- is the same experiment, so the document
    round trip still reproduces the upgraded manifest exactly.
    """
    upgraded = ExperimentManifest.with_provenance(
        _manifest(),
        source_tree_hash="1" * 64,
        dependency_lock_hash="2" * 64,
        data_snapshot_id="snapshot-1",
        universe_membership_hash="3" * 64,
        calendar_version_hash="4" * 64,
        action_evidence_hash="5" * 64,
        screen_spec_hash="6" * 64,
        selection_policy_hash="7" * 64,
        availability_policy="availability-v1",
        execution_model_version="execution-v1",
        clock_ordering_policy="fifo-by-source-sequence",
        warmup_policy="warmup-v1",
    )
    assert ExperimentManifest.from_dict(upgraded.to_dict()) == upgraded
