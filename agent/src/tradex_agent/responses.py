"""Response models for ``routes/agent.py`` (W4A's schema snapshot reads these)."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict


class ToolsOut(BaseModel):
    tools: list[dict[str, Any]]  # JSON-Schema tool specs: opaque by design


class CoverageOut(BaseModel):
    """``data_coverage`` result; the tool owns the exact keys."""

    model_config = ConfigDict(extra="allow")
    symbol: str | None = None
    exchange: str
    first: str | None = None
    last: str | None = None
    sessions: int = 0
    source: str


class ModelEntry(BaseModel):
    id: str
    name: str
    context: int
    free: bool = False
    reasoning: bool = False
    pricing_prompt: str | None = None
    pricing_completion: str | None = None
    input_modalities: list[str] = []


class ModelsOut(BaseModel):
    models: list[ModelEntry]
    default: str
    provider: str


class ProviderModelsOut(BaseModel):
    provider: str
    models: list[ModelEntry]


class KeyState(BaseModel):
    configured: bool
    hint: str


class LlmSettingsOut(BaseModel):
    provider: str
    model: str
    providers: list[str]
    keys: dict[str, KeyState]


class LlmTestOut(BaseModel):
    ok: bool
    error: str | None = None


class SessionCreatedOut(BaseModel):
    session_id: str


class SessionOut(BaseModel):
    id: str
    title: str
    created_at: str
    updated_at: str
    message_count: int | None = None


class CancelOut(BaseModel):
    cancelled: bool


class MessageOut(BaseModel):
    id: int
    role: str
    content: str
    created_at: str


class ToolCallOut(BaseModel):
    """One tool call of a chat, with its result: what a chat page draws from."""

    call_id: str
    tool_name: str
    args: dict[str, Any]
    result: Any = None
    status: str
    error: str | None = None
    started_at: str
    duration_ms: int = 0


class VisualPlanOut(BaseModel):
    """How a turn's tables are drawn; blocks name tables and columns, never values."""

    source: str
    text: str
    blocks: list[dict[str, Any]]


class EntityOut(BaseModel):
    kind: str
    entity_id: str
    data: Any  # opaque JSON document
    revision: int
    created_at: str
    updated_at: str


class EntityPutOut(BaseModel):
    kind: str
    entity_id: str
    revision: int
    updated_at: str | None = None


class RunSummaryOut(BaseModel):
    run_id: str
    call_id: str | None = None
    args: Any
    created_at: str


class RunOut(RunSummaryOut):
    session_id: str
    result: Any  # the tool's result, stored verbatim


class ReportCreatedOut(BaseModel):
    report_id: str
    markdown: str


class ReportOut(BaseModel):
    report_id: str
    session_id: str
    title: str
    run_ids: list[str]
    markdown: str
    created_at: str
