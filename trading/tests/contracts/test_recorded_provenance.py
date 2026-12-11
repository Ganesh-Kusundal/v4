"""Provenance contract for the recorded evidence manifest (blueprint T02).

The manifest at ``trading/tests/fixtures/recorded/manifest.json`` is the freeze
of what REAL evidence exists in this environment.  This test does not
qualify the evidence - it qualifies the *manifest*, so that a later reader can
trust every hash, every provenance line and every "this does not exist" claim
in it.

The rules it enforces, in the blueprint's words:

* every entry parses and carries the contract fields (C01/C02/C08/C09);
* every recorded sha256 equals the bytes it points at, for everything that
  lives in the repository or is a copied fixture;
* every AVAILABLE entry has a non-empty provenance and a capture method that
  is a *recorder*, never a generator (a simulator, a synthesizer or a
  hand-authored fixture may not be presented as a capture);
* no entry claims a hash for a file that does not exist, and an UNAVAILABLE
  entry claims no hash at all;
* changing one byte of a copied fixture invalidates its recorded identity.

Nothing here writes to the repository, and the byte-mutation proof is done on
an in-memory copy so no mutated file ever lands on disk.
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

#: Repository root: trading/tests/contracts/<this file> -> parents[3].
REPO_ROOT = Path(__file__).resolve().parents[3]
MANIFEST_PATH = REPO_ROOT / "trading" / "tests" / "fixtures" / "recorded" / "manifest.json"

#: Every entry must carry these keys.  ``path`` and ``source_ref`` are
#: alternatives - an entry names a file or names where the evidence came from.
REQUIRED_ENTRY_KEYS = (
    "id",
    "kind",
    "sha256",
    "bytes",
    "captured_or_modified_utc",
    "provenance",
    "availability",
)

KNOWN_KINDS = {
    "market_data",
    "fundamentals",
    "universe_membership",
    "calendar",
    "corporate_action",
    "fee_schedule",
    "broker_capture",
    "recorded_edge_case",
}

#: A recorder wrote the bytes down.  A generator made them up.
RECORDER_METHODS = {
    "vendor_api_capture",
    "vendor_file_capture",
    "operator_file_capture",
    "broker_store_capture",
    "byte_identical_copy_of_recorded_source",
}
NON_RECORDER_METHODS = {"checked_in_constant_set", "none"}

#: Kinds whose evidence is market or broker data: these may only ever be
#: backed by a recorder.
DATA_KINDS = {
    "market_data",
    "fundamentals",
    "universe_membership",
    "broker_capture",
    "recorded_edge_case",
}

#: A source that manufactures rather than records.  No AVAILABLE entry may
#: point at one of these.
GENERATOR_SOURCE_MARKERS = (
    "brokers/src/tradex_brokers/paper",
    "trading/tests/parity",
    "trading/tests/execution",
    "trading/tests/replay",
    "synthetic",
    "simulator",
)


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _epoch(iso: str | None) -> float | None:
    if not iso:
        return None
    return datetime.fromisoformat(iso).astimezone(UTC).timestamp()


@pytest.fixture(scope="module")
def manifest() -> dict[str, Any]:
    assert MANIFEST_PATH.is_file(), f"recorded evidence manifest missing: {MANIFEST_PATH}"
    with MANIFEST_PATH.open(encoding="utf-8") as handle:
        parsed = json.load(handle)
    assert isinstance(parsed, dict), "manifest must be a JSON object"
    return parsed


@pytest.fixture(scope="module")
def entries(manifest: dict[str, Any]) -> list[dict[str, Any]]:
    return list(manifest["entries"])


def _by_id(entries: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {entry["id"]: entry for entry in entries}


# ---------------------------------------------------------------------------
# Shape of the manifest
# ---------------------------------------------------------------------------

def test_manifest_declares_its_contract_scope(manifest: dict[str, Any]) -> None:
    assert manifest["schema_version"] == 1
    assert manifest["task_ref"] == "T02"
    assert set(manifest["contract_refs"]) == {"C01", "C02", "C08", "C09"}
    for finding in ("F1", "F3", "F4", "F9", "F10", "F11", "F17", "F18", "F19"):
        assert finding in manifest["findings_served"], f"finding {finding} not served"
    vocabulary = manifest["capture_method_vocabulary"]
    assert set(vocabulary["recorder_methods"]) == RECORDER_METHODS
    assert set(vocabulary["non_recorder_methods"]) == NON_RECORDER_METHODS
    assert set(vocabulary["kinds_requiring_recorder_method"]) == DATA_KINDS


def test_the_generator_rule_points_at_a_section_that_exists(
    manifest: dict[str, Any],
) -> None:
    """The integrity rule names ``generator_sources``; it must be there.

    The rule that keeps a generator from masquerading as a recorder pointed
    at a section the manifest did not have, and the generator inventory lived
    only inside this test file. The manifest now carries the list, and this
    check keeps the artefact and the enforcement from drifting apart.
    """
    assert "generator_sources" in manifest, "the manifest must list its generators"
    listed = manifest["generator_sources"]
    assert isinstance(listed, list) and listed
    assert set(listed) == set(GENERATOR_SOURCE_MARKERS), (
        "the manifest's generator inventory and the enforced marker list differ"
    )


def test_every_entry_parses_and_carries_the_contract_fields(
    entries: list[dict[str, Any]],
) -> None:
    for entry in entries:
        missing = [key for key in REQUIRED_ENTRY_KEYS if key not in entry]
        assert not missing, f"{entry.get('id')}: missing field(s) {missing}"
        assert entry["kind"] in KNOWN_KINDS, f"{entry['id']}: unknown kind {entry['kind']}"
        assert entry["availability"] in {"AVAILABLE", "UNAVAILABLE"}
        assert entry["id"], "every entry needs an id"
        has_source = bool(entry.get("path")) or bool(entry.get("source_ref"))
        assert has_source, f"{entry['id']}: no path and no source_ref"
        assert isinstance(entry["provenance"], str) and entry["provenance"].strip(), (
            f"{entry['id']}: provenance must be a non-empty string"
        )


def test_entry_ids_are_unique(entries: list[dict[str, Any]]) -> None:
    ids = [entry["id"] for entry in entries]
    duplicates = {item for item in ids if ids.count(item) > 1}
    assert not duplicates, f"duplicate entry ids: {sorted(duplicates)}"


# ---------------------------------------------------------------------------
# Identity: hashes must equal the bytes on disk
# ---------------------------------------------------------------------------

def test_repository_scoped_entries_match_the_bytes_on_disk(
    entries: list[dict[str, Any]],
) -> None:
    checked = 0
    for entry in entries:
        if entry.get("scope") != "repository":
            continue
        path_value = entry.get("path")
        if not path_value:
            # A repository-scoped entry with no file may not claim a hash.
            assert entry["sha256"] is None, (
                f"{entry['id']}: no path, so it may not carry a sha256"
            )
            continue
        target = REPO_ROOT / path_value
        assert target.is_file(), f"{entry['id']}: recorded file is missing: {target}"
        assert entry["sha256"], f"{entry['id']}: a repository file needs a sha256"
        assert _sha256(target) == entry["sha256"], (
            f"{entry['id']}: recorded sha256 does not match the bytes on disk; "
            "the manifest is stale and must be re-frozen"
        )
        assert target.stat().st_size == entry["bytes"], (
            f"{entry['id']}: recorded byte count does not match the file"
        )
        checked += 1
    assert checked >= 6, "the repository-scoped entries must actually be verified"


def test_environment_scoped_entries_are_verified_when_unchanged(
    entries: list[dict[str, Any]],
) -> None:
    """Machine-local evidence is checked, but a file that moved on is reported.

    The datalake is rewritten by the daily sync and the live journals are
    appended to by the runtime, so a byte change after the capture instant is
    a fact about the machine, not a manifest defect.  A file whose mtime is
    still at or before the capture instant, however, must match exactly.
    """
    for entry in entries:
        if entry.get("scope") != "environment":
            continue
        path_value = entry.get("path")
        if not path_value or not entry.get("sha256"):
            continue
        target = REPO_ROOT / path_value
        if not target.exists():
            continue
        captured = _epoch(entry.get("captured_or_modified_utc"))
        if captured is not None and target.stat().st_mtime > captured:
            continue  # changed after capture: machine state, not a frozen input
        assert _sha256(target) == entry["sha256"], (
            f"{entry['id']}: recorded sha256 does not match the bytes on disk"
        )


def test_no_entry_claims_a_hash_for_a_file_that_does_not_exist(
    entries: list[dict[str, Any]],
) -> None:
    for entry in entries:
        if entry.get("availability") == "UNAVAILABLE":
            assert entry.get("sha256") is None, (
                f"{entry['id']}: an unavailable entry may not claim a hash"
            )
            assert entry.get("bytes") in (None, 0), (
                f"{entry['id']}: an unavailable entry may not claim a byte count"
            )
            assert not entry.get("path"), (
                f"{entry['id']}: an unavailable entry may not point at an existing file"
            )
            continue
        path_value = entry.get("path")
        if not path_value or not entry.get("sha256"):
            continue
        target = REPO_ROOT / path_value
        assert target.exists(), (
            f"{entry['id']}: claims a sha256 for {path_value}, which does not exist"
        )


def test_source_code_references_point_at_real_code(
    manifest: dict[str, Any],
) -> None:
    for reference in manifest["source_code_references"]:
        target = REPO_ROOT / reference["path"]
        assert target.is_file(), f"{reference['id']}: {reference['path']} is missing"
        captured = _epoch(reference.get("captured_or_modified_utc"))
        if reference.get("volatile"):
            # Another writer owns this file; a later change is not a defect.
            continue
        if captured is not None and target.stat().st_mtime > captured:
            continue
        assert _sha256(target) == reference["sha256"], (
            f"{reference['id']}: recorded sha256 does not match the code on disk"
        )


# ---------------------------------------------------------------------------
# Provenance: a recorder is not a generator
# ---------------------------------------------------------------------------

def test_available_entries_have_provenance_and_a_capture_method(
    entries: list[dict[str, Any]],
) -> None:
    for entry in entries:
        if entry["availability"] != "AVAILABLE":
            continue
        assert entry["provenance"].strip(), f"{entry['id']}: empty provenance"
        method = entry.get("capture_method")
        assert method in RECORDER_METHODS | NON_RECORDER_METHODS, (
            f"{entry['id']}: unknown capture method {method!r}"
        )
        if entry["kind"] in DATA_KINDS:
            assert method in RECORDER_METHODS, (
                f"{entry['id']}: {entry['kind']} evidence must come from a recorder, "
                f"not from {method!r}"
            )


def test_available_entries_never_cite_a_generator_as_their_source(
    entries: list[dict[str, Any]],
) -> None:
    for entry in entries:
        if entry["availability"] != "AVAILABLE":
            continue
        if entry["kind"] not in DATA_KINDS:
            continue
        cited = f"{entry.get('path') or ''} {entry.get('source_ref') or ''}".lower()
        for marker in GENERATOR_SOURCE_MARKERS:
            assert marker not in cited, (
                f"{entry['id']}: cites {marker!r} as the source of recorded evidence"
            )


def test_code_embedded_evidence_is_not_presented_as_a_capture(
    entries: list[dict[str, Any]],
) -> None:
    """A constant set in code is not a captured artefact and must say so."""
    for entry in entries:
        if entry["availability"] != "AVAILABLE":
            continue
        if entry.get("evidence_class") == "code_embedded":
            assert entry.get("capture_method") in NON_RECORDER_METHODS
            assert entry.get("qualification", "").strip(), (
                f"{entry['id']}: code-embedded evidence must carry a qualification"
            )
        else:
            assert entry.get("evidence_class") == "recorded", (
                f"{entry['id']}: evidence_class must be recorded or code_embedded"
            )


# ---------------------------------------------------------------------------
# Unavailability must be explicit
# ---------------------------------------------------------------------------

def test_unavailable_entries_declare_a_reason_and_an_unblock_path(
    entries: list[dict[str, Any]],
) -> None:
    for entry in entries:
        if entry["availability"] != "UNAVAILABLE":
            continue
        assert entry.get("reason", "").strip(), f"{entry['id']}: no reason given"
        assert entry.get("unblocked_by", "").strip(), (
            f"{entry['id']}: no unblock path given"
        )
        assert entry.get("blocks"), f"{entry['id']}: does not say what it blocks"


def test_the_unavailable_section_lists_every_unavailable_entry(
    manifest: dict[str, Any],
    entries: list[dict[str, Any]],
) -> None:
    listed = {item["id"] for item in manifest["unavailable"]}
    for item in manifest["unavailable"]:
        assert item.get("reason", "").strip(), f"{item['id']}: no reason given"
        assert item.get("unblocked_by", "").strip(), f"{item['id']}: no unblock path"
    for entry in entries:
        if entry["availability"] == "UNAVAILABLE":
            assert entry["id"] in listed, (
                f"{entry['id']} is UNAVAILABLE but missing from the unavailable section"
            )


def test_every_required_recorded_edge_case_is_answered(
    manifest: dict[str, Any],
    entries: list[dict[str, Any]],
) -> None:
    """The seven edge cases the blueprint names must each be answered."""
    required = {
        "partial_fill",
        "zero_fill",
        "rejected_order",
        "restart_with_intervening_fill",
        "terminal_exit_at_session_close",
        "quiet_but_healthy_order_stream",
        "never_ready_order_stream",
    }
    by_id = _by_id(entries)
    seen = {
        key.removeprefix("recorded_edge_case."): entry
        for key, entry in by_id.items()
        if key.startswith("recorded_edge_case.")
    }
    assert set(seen) == required, f"edge cases answered: {sorted(seen)}"
    for name, entry in seen.items():
        assert entry["kind"] == "recorded_edge_case"
        assert entry["availability"] in {"AVAILABLE", "UNAVAILABLE"}
        assert entry.get("branch_exercised", "").strip(), (
            f"recorded_edge_case.{name}: no branch note"
        )
        if entry["availability"] == "UNAVAILABLE":
            assert entry.get("unblocked_by", "").strip()


def test_the_three_headline_findings_are_recorded_plainly(
    manifest: dict[str, Any],
) -> None:
    conclusions = manifest["conclusions"]
    for key in (
        "historical_dated_membership",
        "dated_fee_schedule",
        "recorded_broker_capture",
    ):
        answer = conclusions[key]
        assert answer["answer"].strip(), f"{key}: no answer recorded"
        assert answer["answer"].upper().startswith("NO"), (
            f"{key}: this environment has no such evidence, so the answer must "
            f"start with NO, got {answer['answer']!r}"
        )
        assert len(answer["detail"]) > 200, f"{key}: the detail must be substantive"


def test_membership_entries_admit_they_are_current_snapshots_only(
    entries: list[dict[str, Any]],
) -> None:
    for entry in entries:
        if entry["kind"] != "universe_membership":
            continue
        assert entry.get("has_per_member_effective_dates") is False, (
            f"{entry['id']}: the manifest must state plainly that no per-member "
            "effective dates exist"
        )
        assert entry.get("effective_as_of", "").strip(), (
            f"{entry['id']}: no effective as-of date recorded"
        )
        assert entry["membership_hash"] == entry["sha256"], (
            f"{entry['id']}: membership_hash must be the content hash of the list"
        )
        assert entry.get("row_count", 0) > 0
        assert entry.get("header")


# ---------------------------------------------------------------------------
# The copied fixture: identical to its source, and one byte breaks it
# ---------------------------------------------------------------------------

def test_changing_one_byte_of_a_copied_fixture_invalidates_its_identity(
    entries: list[dict[str, Any]],
) -> None:
    """Prove on an in-memory copy that identity is byte-exact.

    No mutated file is written anywhere: the mutation happens in a bytearray
    and only its digest is compared.
    """
    copies = [
        entry
        for entry in entries
        if entry.get("capture_method") == "byte_identical_copy_of_recorded_source"
    ]
    assert copies, "no copied fixture is recorded"
    for entry in copies:
        target = REPO_ROOT / entry["path"]
        original = target.read_bytes()
        assert hashlib.sha256(original).hexdigest() == entry["sha256"], (
            f"{entry['id']}: the fixture on disk does not match its recorded hash"
        )

        mutated = bytearray(original)
        assert mutated, "the fixture is empty"
        mutated[0] ^= 0x01  # exactly one byte differs
        assert len(mutated) == len(original)
        mutated_digest = hashlib.sha256(bytes(mutated)).hexdigest()
        assert mutated_digest != entry["sha256"], (
            f"{entry['id']}: a one-byte change did not invalidate the recorded identity"
        )

        # The file on disk is untouched by the proof.
        assert hashlib.sha256(target.read_bytes()).hexdigest() == entry["sha256"]


def test_copied_fixture_is_byte_identical_to_its_recorded_source(
    entries: list[dict[str, Any]],
) -> None:
    for entry in entries:
        if entry.get("capture_method") != "byte_identical_copy_of_recorded_source":
            continue
        source_ref = entry.get("source_path") or entry.get("source_ref")
        assert source_ref, f"{entry['id']}: the copied fixture must name its source"
        assert entry.get("source_sha256") == entry["sha256"], (
            f"{entry['id']}: the copy's hash must equal the source partition's hash"
        )
        source = REPO_ROOT / source_ref
        if not source.is_file():
            continue  # the lake is machine-local; the copy is the frozen artefact
        assert _sha256(source) == entry["source_sha256"], (
            f"{entry['id']}: the source partition no longer matches its recorded hash"
        )
        assert source.read_bytes() == (REPO_ROOT / entry["path"]).read_bytes(), (
            f"{entry['id']}: the copy is not byte-identical to its source"
        )


def test_copied_fixture_still_reads_as_the_recorded_market_data(
    entries: list[dict[str, Any]],
) -> None:
    pq = pytest.importorskip("pyarrow.parquet")
    for entry in entries:
        if entry.get("capture_method") != "byte_identical_copy_of_recorded_source":
            continue
        table = pq.ParquetFile(REPO_ROOT / entry["path"]).read()
        recorded = entry["recorded_content"]
        assert table.num_rows == recorded["rows"], (
            f"{entry['id']}: row count differs from the recorded shape"
        )
        assert list(table.schema.names) == recorded["columns"]
        timestamps = table.column("timestamp").to_pylist()
        assert str(timestamps[0]) == recorded["first_timestamp"]
        assert str(timestamps[-1]) == recorded["last_timestamp"]
        symbols = set(table.column("symbol").to_pylist())
        assert len(symbols) == 1, f"{entry['id']}: the fixture must hold one symbol"
