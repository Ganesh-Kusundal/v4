"""``/api/research-artifacts`` — revisioned artifacts over the agent entity store (W4A T8).

Node kept artifacts in a process list of revisions; here each artifact is one
entity (kind ``research-artifacts``) in the W4D ``AgentStore`` whose payload
holds its ordered revisions, so compare/export compute over durable rows
instead of re-inventing persistence. Hashes, honest defaults
(``unverified``/``unknown``/evidence-derived ``evidence_missing``), the LCS
line diff and the comparison envelope are ported from Node
``workspaceRoutes.ts`` unchanged in shape. Registration by INT at the 4a
merge: ``app.include_router(artifacts_router)``.
"""

from __future__ import annotations

import hashlib
import json
import re
import secrets
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException

from tradex_interfaces.agent.store import AgentStore
from tradex_interfaces.auth.deps import require_auth, require_csrf_if_session
from tradex_interfaces.contracts import (
    ArtifactCompareEnvelope,
    ArtifactComparisonResponse,
    ArtifactExportResponse,
    ResearchArtifactCreate,
    ResearchArtifactCreateResponse,
    ResearchArtifactListResponse,
    ResearchArtifactOneResponse,
    ResearchArtifactRevision,
)
from tradex_interfaces.routes.agent import get_agent_store

router = APIRouter(prefix="/api/research-artifacts", tags=["research-artifacts"])

_KIND = "research-artifacts"
_MAX_DIFF_CELLS = 1_000_000
_METADATA_FIELDS = (
    "subject",
    "universe",
    "data_as_of",
    "verification_status",
    "completeness",
    "hypothesis_id",
    "goal_id",
    "session_id",
    "run_id",
)


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _revisions(store: AgentStore, artifact_id: str) -> list[dict[str, Any]]:
    row = store.get_entity(_KIND, artifact_id)
    if row is None:
        return []
    return list((row.get("data") or {}).get("revisions") or [])


def _all_revisions(store: AgentStore) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for row in store.list_entities(_KIND):
        out.extend((row.get("data") or {}).get("revisions") or [])
    return out


def _line_diff(from_lines: list[str], to_lines: list[str]) -> tuple[list[str], bool]:
    """LCS line diff (Node port); truncated past the cell budget."""
    if len(from_lines) * len(to_lines) > _MAX_DIFF_CELLS:
        return [], True
    rows, cols = len(from_lines) + 1, len(to_lines) + 1
    lcs = [[0] * cols for _ in range(rows)]
    for i in range(len(from_lines) - 1, -1, -1):
        for j in range(len(to_lines) - 1, -1, -1):
            if from_lines[i] == to_lines[j]:
                lcs[i][j] = lcs[i + 1][j + 1] + 1
            else:
                lcs[i][j] = max(lcs[i + 1][j], lcs[i][j + 1])
    diff: list[str] = []
    i = j = 0
    while i < len(from_lines) and j < len(to_lines):
        if from_lines[i] == to_lines[j]:
            diff.append(f" {from_lines[i]}")
            i += 1
            j += 1
        elif lcs[i + 1][j] >= lcs[i][j + 1]:
            diff.append(f"-{from_lines[i]}")
            i += 1
        else:
            diff.append(f"+{to_lines[j]}")
            j += 1
    while i < len(from_lines):
        diff.append(f"-{from_lines[i]}")
        i += 1
    while j < len(to_lines):
        diff.append(f"+{to_lines[j]}")
        j += 1
    return diff, False


def _newline_style(content: str) -> str:
    return "crlf" if "\r\n" in content else "lf"


def _evidence_delta(
    from_ev: list[Any], to_ev: list[Any]
) -> tuple[list[Any], list[Any], int, bool]:
    def key(item: Any) -> str:
        return json.dumps(item, sort_keys=True, default=str)

    from_keys = [key(x) for x in from_ev]
    to_keys = [key(x) for x in to_ev]
    pool: dict[str, int] = {}
    for k in from_keys:
        pool[k] = pool.get(k, 0) + 1
    added: list[Any] = []
    unchanged = 0
    for item, k in zip(to_ev, to_keys, strict=True):
        if pool.get(k, 0) > 0:
            pool[k] -= 1
            unchanged += 1
        else:
            added.append(item)
    to_pool: dict[str, int] = {}
    for k in to_keys:
        to_pool[k] = to_pool.get(k, 0) + 1
    removed: list[Any] = []
    for item, k in zip(from_ev, from_keys, strict=True):
        if to_pool.get(k, 0) > 0:
            to_pool[k] -= 1
        else:
            removed.append(item)
    same_multiset = not added and not removed
    order_changed = same_multiset and from_keys != to_keys
    return added, removed, unchanged, order_changed


def _build_comparison(
    artifact_id: str, frm: dict[str, Any], to: dict[str, Any]
) -> ArtifactComparisonResponse:
    # Node splits on /\r?\n/ (a trailing newline yields a final empty line).
    from_lines = re.split(r"\r?\n", str(frm["content"]))
    to_lines = re.split(r"\r?\n", str(to["content"]))
    diff, truncated = _line_diff(from_lines, to_lines)
    added, removed, unchanged, order_changed = _evidence_delta(
        list(frm.get("evidence") or []), list(to.get("evidence") or [])
    )
    metadata = {
        field: {"from": frm.get(field), "to": to.get(field)}
        for field in _METADATA_FIELDS
        if frm.get(field) != to.get(field)
    }
    return ArtifactComparisonResponse(
        artifact_id=artifact_id,
        from_ref={
            "revision_id": frm["revision_id"],
            "revision_number": frm["revision_number"],
            "created_at": frm["created_at"],
            "content_hash": frm["content_hash"],
            "provenance_hash": frm["provenance_hash"],
        },
        to_ref={
            "revision_id": to["revision_id"],
            "revision_number": to["revision_number"],
            "created_at": to["created_at"],
            "content_hash": to["content_hash"],
            "provenance_hash": to["provenance_hash"],
        },
        content={
            "changed": frm["content"] != to["content"],
            "from_hash": frm["content_hash"],
            "to_hash": to["content_hash"],
            "from_line_count": len(from_lines),
            "to_line_count": len(to_lines),
            "from_newline_style": _newline_style(str(frm["content"])),
            "to_newline_style": _newline_style(str(to["content"])),
            "diff": diff,
            "truncated": truncated,
        },
        evidence={
            "added": added,
            "removed": removed,
            "unchanged_count": unchanged,
            "order_changed": order_changed,
            "changed": bool(added or removed or order_changed),
        },
        metadata=metadata,
    )


def _find_pair(
    store: AgentStore, artifact_id: str, from_id: str, to_id: str
) -> tuple[dict[str, Any], dict[str, Any]]:
    revisions = {r["revision_id"]: r for r in _revisions(store, artifact_id)}
    frm = revisions.get(from_id)
    to = revisions.get(to_id)
    if frm is None or to is None:
        raise HTTPException(
            status_code=404,
            detail=(
                "Both revisions must exist and belong to this artifact "
                "(from_revision_id, to_revision_id)."
            ),
        )
    return frm, to


@router.get("", dependencies=[Depends(require_auth)], response_model=ResearchArtifactListResponse)
async def list_artifacts(
    query: str = "", store: AgentStore = Depends(get_agent_store)
) -> ResearchArtifactListResponse:
    needle = query.lower()
    filtered = [
        r
        for r in _all_revisions(store)
        if not needle
        or needle in str(r.get("subject", "")).lower()
        or needle in str(r.get("universe", "")).lower()
        or needle in str(r.get("content", "")).lower()
    ]
    return ResearchArtifactListResponse(
        count=len(filtered),
        artifacts=[ResearchArtifactRevision(**r) for r in filtered],
    )


@router.post(
    "",
    dependencies=[Depends(require_auth), Depends(require_csrf_if_session)],
    response_model=ResearchArtifactCreateResponse,
)
async def create_artifact(
    body: ResearchArtifactCreate, store: AgentStore = Depends(get_agent_store)
) -> ResearchArtifactCreateResponse:
    artifact_id = body.artifact_id or f"art_{secrets.token_hex(4)}"
    existing = _revisions(store, artifact_id)
    prev = existing[-1] if existing else None
    content = body.content
    evidence = list(body.evidence)
    revision = {
        "revision_id": f"rev_{secrets.token_hex(5)}",
        "artifact_id": artifact_id,
        "revision_number": (prev["revision_number"] + 1) if prev else 1,
        "previous_revision_id": prev["revision_id"] if prev else None,
        "subject": body.subject
        or (prev["subject"] if prev else "Untitled Research Artifact"),
        "universe": body.universe
        or (prev["universe"] if prev else "US Equities"),
        "content": content,
        "content_hash": _sha(content),
        "provenance_hash": _sha(artifact_id + content),
        "identity_hash": _sha(artifact_id),
        "data_as_of": body.data_as_of or datetime.now(UTC).date().isoformat(),
        "created_at": datetime.now(UTC).isoformat(),
        "evidence": evidence,
        "evidence_missing": not evidence,
        "verification_status": body.verification_status or "unverified",
        "completeness": body.completeness or "unknown",
        "hypothesis_id": body.hypothesis_id,
        "goal_id": body.goal_id,
        "session_id": body.session_id,
        "run_id": body.run_id,
    }
    row = store.get_entity(_KIND, artifact_id)
    store.put_entity(
        _KIND,
        artifact_id,
        {"revisions": [*existing, revision]},
        revision=row["revision"] if row else None,
    )
    return ResearchArtifactCreateResponse(
        revision=ResearchArtifactRevision(**revision), created=True
    )


@router.get(
    "/revision/{revision_id}",
    dependencies=[Depends(require_auth)],
    response_model=ResearchArtifactCreateResponse,
)
async def get_revision(
    revision_id: str, store: AgentStore = Depends(get_agent_store)
) -> ResearchArtifactCreateResponse:
    for rev in _all_revisions(store):
        if rev["revision_id"] == revision_id:
            return ResearchArtifactCreateResponse(
                revision=ResearchArtifactRevision(**rev), created=False
            )
    raise HTTPException(status_code=404, detail="Revision not found")


@router.get(
    "/{artifact_id}/compare",
    dependencies=[Depends(require_auth)],
    response_model=ArtifactCompareEnvelope,
)
async def compare_revisions(
    artifact_id: str,
    from_revision_id: str = "",
    to_revision_id: str = "",
    store: AgentStore = Depends(get_agent_store),
) -> ArtifactCompareEnvelope:
    frm, to = _find_pair(store, artifact_id, from_revision_id, to_revision_id)
    return ArtifactCompareEnvelope(
        comparison=_build_comparison(artifact_id, frm, to)
    )


@router.get(
    "/{artifact_id}/export",
    dependencies=[Depends(require_auth)],
    response_model=ArtifactExportResponse,
)
async def export_artifact(
    artifact_id: str,
    format: str = "json",
    from_revision_id: str | None = None,
    to_revision_id: str | None = None,
    store: AgentStore = Depends(get_agent_store),
) -> ArtifactExportResponse:
    revisions = _revisions(store, artifact_id)
    if not revisions:
        raise HTTPException(status_code=404, detail="Artifact not found")
    latest = revisions[-1]
    fmt = "markdown" if format == "markdown" else "json"
    if from_revision_id is not None or to_revision_id is not None:
        frm, to = _find_pair(
            store, artifact_id, from_revision_id or "", to_revision_id or ""
        )
        comparison = _build_comparison(artifact_id, frm, to)
        if fmt == "markdown":
            lines = [
                "# Research revision comparison",
                "",
                f"- Artifact: {comparison.artifact_id}",
                f"- From: r{frm['revision_number']} ({frm['revision_id']})",
                f"- To: r{to['revision_number']} ({to['revision_id']})",
                "",
                *comparison.content["diff"],
            ]
            if comparison.content["truncated"]:
                lines += ["", "(diff truncated: too many lines to diff exactly)"]
            content = "\n".join(lines) + "\n"
        else:
            content = json.dumps(
                comparison.model_dump(by_alias=True, exclude={"schema_version"}),
                indent=2,
                default=str,
            )
        return ArtifactExportResponse(
            filename=f"{artifact_id}-comparison.{'md' if fmt == 'markdown' else 'json'}",
            media_type="text/markdown" if fmt == "markdown" else "application/json",
            content=content,
            sha256=_sha(content),
        )
    content = (
        str(latest["content"])
        if fmt == "markdown"
        else json.dumps(latest, indent=2, default=str)
    )
    return ArtifactExportResponse(
        filename=f"{artifact_id}.{'md' if fmt == 'markdown' else 'json'}",
        media_type="text/markdown" if fmt == "markdown" else "application/json",
        content=content,
        sha256=_sha(content),
    )


@router.get(
    "/{artifact_id}",
    dependencies=[Depends(require_auth)],
    response_model=ResearchArtifactOneResponse,
)
async def get_artifact(
    artifact_id: str, store: AgentStore = Depends(get_agent_store)
) -> ResearchArtifactOneResponse:
    revisions = _revisions(store, artifact_id)
    if not revisions:
        raise HTTPException(status_code=404, detail="Artifact not found")
    return ResearchArtifactOneResponse(
        artifact=ResearchArtifactRevision(**revisions[-1]),
        revisions=[ResearchArtifactRevision(**r) for r in revisions],
    )
