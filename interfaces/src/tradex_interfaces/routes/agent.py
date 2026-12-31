"""``/api/agent`` — sessions, turns over SSE, replay, and the tool schema.

The MCP stdio server and this router are two adapters over the same registry:
``TOOL_SPECS`` advertises it, ``_dispatch`` (via the loop) enforces it. Nothing
in this module can widen the tool surface.

A turn is streamed rather than returned because a backtest is slow and silent:
without ``tool.started`` a UI has an empty screen for tens of seconds and no way
to tell a slow tool from a hung request. The stream is also the transcript —
every event is persisted with a monotonic id before it is yielded, so
``GET /sessions/{id}/events?after=<id>`` (or ``Last-Event-ID``) reconstructs
exactly what a dropped connection missed.
"""

from __future__ import annotations

import asyncio
import json
import os
import threading
import time
from collections.abc import AsyncIterator
from typing import Any

from fastapi import APIRouter, Body, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from tradex_agent import responses as R
from tradex_agent.events import Event, ToolCallFinished, ToolCallStarted, TurnError
from tradex_agent.llm import (
    PROVIDERS,
    AgentConfigError,
    ChatMessage,
    ChatModel,
    configured_provider,
    get_chat_model,
)
from tradex_agent.loop import run_turn
from tradex_agent.reports import render_report
from tradex_agent.schemas import tool_specs
from tradex_agent.services import install_from_state
from tradex_agent.store import AgentStore, EntityConflict, default_db_path
from tradex_agent.visualize import plan_visuals

#: Longest user turn accepted. Beyond this the text is a paste, not a question,
#: and it would spend a turn's whole context budget on itself.
MAX_MESSAGE_CHARS = 8000

_SSE_HEADERS = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}

#: Seconds of silence on a turn stream before a keep-alive frame is sent.
_KEEPALIVE_S = 10.0

#: Static catalogue. No network call: the picker must work offline, and an
#: unreachable provider's own /models endpoint is not a dependency of the UI.
_MODEL_CATALOG: dict[str, list[dict[str, Any]]] = {
    "echo": [{"id": "echo", "name": "Echo (offline, no model)", "context": 0}],
    "openai": [
        {"id": "gpt-4o-mini", "name": "GPT-4o mini", "context": 128_000},
        {"id": "gpt-4o", "name": "GPT-4o", "context": 128_000},
    ],
    "anthropic": [
        {
            "id": "claude-3-5-sonnet-latest",
            "name": "Claude 3.5 Sonnet",
            "context": 200_000,
        }
    ],
    "openrouter": [
        {
            "id": "openai/gpt-4o-mini",
            "name": "GPT-4o mini (OpenRouter)",
            "context": 128_000,
        }
    ],
}

_STORE_LOCK = threading.Lock()

_OR_CACHE: tuple[float, list[dict[str, Any]]] | None = None
_OR_TTL_S = 300.0


def _or_entry(r: dict[str, Any]) -> dict[str, Any]:
    pr = r.get("pricing") or {}
    arch = r.get("architecture") or {}
    return {
        "id": r["id"],
        "name": r.get("name") or r["id"],
        "context": int(r.get("context_length") or 0),
        "free": r["id"].endswith(":free")
        or (pr.get("prompt") == "0" and pr.get("completion") == "0"),
        "reasoning": "reasoning" in (r.get("supported_parameters") or []),
        "pricing_prompt": pr.get("prompt"),
        "pricing_completion": pr.get("completion"),
        "input_modalities": list(arch.get("input_modalities") or []),
    }


def _models_for(key: str, refresh: bool = False) -> list[dict[str, Any]]:
    """Static catalogue, except OpenRouter: its public /models list (free ones included).

    shortcut: process-local 5min cache (``refresh`` bypasses it), any fetch failure falls
    back to the static list.
    """
    global _OR_CACHE
    if key != "openrouter":
        return _MODEL_CATALOG[key]
    now = time.monotonic()
    if refresh or _OR_CACHE is None or now - _OR_CACHE[0] > _OR_TTL_S:
        try:
            import httpx

            base = os.getenv("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1")
            rows = httpx.get(f"{base}/models", timeout=10).raise_for_status().json()["data"]
            live = [_or_entry(r) for r in rows]
            _OR_CACHE = (now, live or _MODEL_CATALOG[key])
        except Exception:  # noqa: BLE001 — the picker must still work offline
            return _OR_CACHE[1] if _OR_CACHE else _MODEL_CATALOG[key]
    return _OR_CACHE[1]

router = APIRouter(
    prefix="/api/agent",
    tags=["agent"],
)


class SessionCreate(BaseModel):
    title: str | None = None


class MessageIn(BaseModel):
    text: str
    model: str | None = None


class EntityPut(BaseModel):
    """Opaque JSON document plus the revision the caller last saw."""

    data: dict[str, Any]
    revision: int | None = None


def get_agent_store(request: Request) -> AgentStore:
    """The app's store, created on first use (``TRADEX_AGENT_DB`` honoured).

    On ``app.state`` rather than module-global so a test (or a second app in
    the same process) gets its own database instead of sharing one.
    """
    store = getattr(request.app.state, "agent_store", None)
    if store is not None:
        return store
    with _STORE_LOCK:
        store = getattr(request.app.state, "agent_store", None)
        if store is None:
            store = AgentStore(default_db_path())
            request.app.state.agent_store = store
        return store


def _llm_choice(store: AgentStore) -> dict[str, Any]:
    """The persisted provider/model choice (``{}`` until a PUT), not a secret."""
    stored = store.get_entity("settings", "llm")
    return dict(stored["data"]) if stored is not None else {}


def get_agent_model(request: Request, model_id: str | None = None) -> ChatModel:
    """The injected model (tests) or the provider chosen in settings / env.

    A stored key wins over the environment; an unusable provider is a 503, never
    a different model than the one selected.
    """
    injected = getattr(request.app.state, "agent_model", None)
    if injected is not None:
        return injected
    store = get_agent_store(request)
    choice = _llm_choice(store)
    provider = choice.get("provider") or configured_provider()
    try:
        return get_chat_model(
            provider,
            model=model_id or choice.get("model"),
            api_key=store.get_provider_key(_catalog_key(provider)),
        )
    except AgentConfigError as exc:
        # A deployment problem, not a bad turn: say so before the stream opens.
        raise HTTPException(status_code=503, detail=str(exc)) from exc


def _require_session(store: AgentStore, session_id: str) -> dict[str, Any]:
    session = store.get_session(session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="unknown session")
    return session


@router.get("/tools")
def list_tools() -> R.ToolsOut:
    """The read-only tool schema — the UI's only source for it."""
    return R.ToolsOut.model_validate({"tools": tool_specs()})


@router.get("/coverage", response_model=R.CoverageOut)
def get_coverage(symbol: str | None = None, exchange: str = "NSE") -> Any:
    """Where the lake's coverage for a symbol begins and ends.

    The same function the agent's ``data_coverage`` tool calls, so a coverage
    card and a model's answer cannot disagree about where the lake ends.
    """
    from tradex_agent.tools import data_coverage

    try:
        return data_coverage(symbol=symbol, exchange=exchange)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def _catalog_key(provider: str) -> str:
    provider = (provider or "").strip().lower()
    key = "anthropic" if provider in ("anthropic", "claude") else provider
    return key if key in _MODEL_CATALOG else "echo"


@router.get("/models")
def list_models(store: AgentStore = Depends(get_agent_store)) -> R.ModelsOut:
    choice = _llm_choice(store)
    key = _catalog_key(choice.get("provider") or configured_provider())
    models = _models_for(key)
    default = choice.get("model") or os.getenv("TRADEX_AGENT_MODEL") or models[0]["id"]
    return R.ModelsOut.model_validate({"models": models, "default": default, "provider": key})


class LlmSettingsIn(BaseModel):
    provider: str
    model: str | None = None
    #: Set to store/replace the provider's key; ``""`` clears it; ``None`` keeps it.
    api_key: str | None = None


def _llm_settings(store: AgentStore) -> dict[str, Any]:
    choice = _llm_choice(store)
    provider = _catalog_key(choice.get("provider") or configured_provider())
    keys: dict[str, Any] = {}
    for name in (p for p in PROVIDERS if p != "echo"):
        key = store.get_provider_key(name)
        keys[name] = {"configured": key is not None, "hint": key[-4:] if key else ""}
    models = _models_for(provider)
    return {
        "provider": provider,
        "model": choice.get("model") or os.getenv("TRADEX_AGENT_MODEL") or models[0]["id"],
        "providers": list(PROVIDERS),
        "keys": keys,
    }


@router.get("/settings/llm")
def get_llm_settings(store: AgentStore = Depends(get_agent_store)) -> R.LlmSettingsOut:
    """The chosen provider and model; keys are reported as set/not set plus a 4-char hint."""
    return R.LlmSettingsOut.model_validate(_llm_settings(store))


@router.put("/settings/llm")
def put_llm_settings(
    body: LlmSettingsIn, store: AgentStore = Depends(get_agent_store)
) -> R.LlmSettingsOut:
    provider = body.provider.strip().lower()
    if provider not in PROVIDERS:
        raise HTTPException(status_code=422, detail=f"unknown provider {provider!r}")
    if body.model is not None and body.model not in {m["id"] for m in _models_for(provider)}:
        raise HTTPException(
            status_code=422, detail=f"model {body.model!r} is not offered by {provider!r}"
        )
    if body.api_key is not None:
        store.set_provider_key(provider, body.api_key.strip())
    current = store.get_entity("settings", "llm")
    store.put_entity(
        "settings",
        "llm",
        {"provider": provider, "model": body.model},
        current["revision"] if current is not None else None,
    )
    return R.LlmSettingsOut.model_validate(_llm_settings(store))


@router.get("/settings/llm/models")
def list_provider_models(
    provider: str | None = None, refresh: bool = False
) -> R.ProviderModelsOut:
    key = _catalog_key(provider or configured_provider())
    return R.ProviderModelsOut.model_validate(
        {"provider": key, "models": _models_for(key, refresh)}
    )


@router.post("/settings/llm/test")
def test_llm(request: Request) -> R.LlmTestOut:
    """One tiny completion with the selected model; failure is a result, not a 5xx."""
    try:
        get_agent_model(request).complete([ChatMessage(role="user", content="ping")], [])
    except HTTPException as exc:
        return R.LlmTestOut.model_validate({"ok": False, "error": str(exc.detail)})
    except Exception as exc:
        return R.LlmTestOut.model_validate({"ok": False, "error": str(exc) or type(exc).__name__})
    return R.LlmTestOut.model_validate({"ok": True})


@router.post("/sessions", status_code=201)
def create_session(
    payload: SessionCreate | None = Body(default=None),
    store: AgentStore = Depends(get_agent_store),
) -> R.SessionCreatedOut:
    title = (payload.title if payload is not None else None) or ""
    return R.SessionCreatedOut.model_validate({"session_id": store.create_session(title)})


@router.get("/sessions")
def list_sessions(store: AgentStore = Depends(get_agent_store)) -> list[R.SessionOut]:
    return [R.SessionOut.model_validate(item) for item in store.list_sessions()]


class SessionRename(BaseModel):
    title: str


@router.patch("/sessions/{session_id}")
def rename_session(
    session_id: str, body: SessionRename, store: AgentStore = Depends(get_agent_store)
) -> R.SessionOut:
    _require_session(store, session_id)
    title = body.title.strip()
    if not title:
        raise HTTPException(status_code=422, detail="title must be non-empty")
    store.rename_session(session_id, title)
    return R.SessionOut.model_validate(_require_session(store, session_id))


@router.delete(
    "/sessions/{session_id}",
    status_code=204,
)
def delete_session(session_id: str, store: AgentStore = Depends(get_agent_store)) -> None:
    _require_session(store, session_id)
    store.delete_session(session_id)


@router.post("/sessions/{session_id}/cancel")
def cancel_run(
    session_id: str, request: Request, store: AgentStore = Depends(get_agent_store)
) -> R.CancelOut:
    """Ask the session's running turn to stop at its next step boundary."""
    _require_session(store, session_id)
    flag = _cancel_flags(request).get(session_id)
    if flag is None:
        return R.CancelOut.model_validate({"cancelled": False})
    flag.set()
    return R.CancelOut.model_validate({"cancelled": True})


def _cancel_flags(request: Request) -> dict[str, threading.Event]:
    flags = getattr(request.app.state, "agent_cancels", None)
    if flags is None:
        flags = request.app.state.agent_cancels = {}
    return flags


@router.get("/sessions/{session_id}/messages")
def list_messages(
    session_id: str, store: AgentStore = Depends(get_agent_store)
) -> list[R.MessageOut]:
    _require_session(store, session_id)
    return [R.MessageOut.model_validate(item) for item in store.list_messages(session_id)]


@router.get("/sessions/{session_id}/tool-calls")
def list_tool_calls(
    session_id: str, store: AgentStore = Depends(get_agent_store)
) -> list[R.ToolCallOut]:
    """The chat's tool calls with their results, oldest first.

    The message stream carries a call's name and arguments but not its result,
    and a page that draws charts needs the result itself.
    """
    _require_session(store, session_id)
    return [R.ToolCallOut.model_validate(row) for row in store.list_tool_calls(session_id)]


class VisualTableIn(BaseModel):
    """One loaded table as the page describes it: its columns and a few rows."""

    id: str = Field(max_length=200)
    tool: str = Field(default="", max_length=100)
    title: str = Field(default="", max_length=200)
    row_count: int = 0
    columns: list[str] = Field(max_length=40)
    rows: list[dict[str, Any]] = Field(default_factory=list, max_length=5)


class VisualizeIn(BaseModel):
    question: str = Field(max_length=4000)
    answer: str = Field(default="", max_length=20000)
    tables: list[VisualTableIn] = Field(default_factory=list, max_length=8)
    model: str | None = None


@router.post("/visualize")
def visualize(request: Request, body: VisualizeIn) -> R.VisualPlanOut:
    """Pick how an answer's tables are drawn; fixed rules answer when the model cannot."""
    try:
        model: ChatModel | None = get_agent_model(request, body.model)
    except HTTPException:
        model = None
    tables = [t.model_dump() for t in body.tables]
    return R.VisualPlanOut.model_validate(
        plan_visuals(model, body.question, body.answer, tables)
    )


# -- durable entities -------------------------------------------------------
# One revision-checked JSON primitive backs every BFF entity (chat sessions
# with their goal snapshots, settings, swarm runs, research artifacts, lab
# jobs, scheduled runs). The Node layer is a cache over these rows; a
# revision mismatch is a 409 carrying the stored revision, mirroring the
# workspace blob route.

_MAX_ENTITY_KEY = 128


def _validate_entity_key(value: str) -> None:
    if not value or len(value) > _MAX_ENTITY_KEY or value.strip() != value:
        raise HTTPException(status_code=422, detail=f"invalid entity key {value!r}")


@router.get("/entities/{kind}")
def list_entities(kind: str, store: AgentStore = Depends(get_agent_store)) -> list[R.EntityOut]:
    _validate_entity_key(kind)
    return [R.EntityOut.model_validate(item) for item in store.list_entities(kind)]


@router.get("/entities/{kind}/{entity_id}")
def get_entity(
    kind: str, entity_id: str, store: AgentStore = Depends(get_agent_store)
) -> R.EntityOut:
    _validate_entity_key(kind)
    _validate_entity_key(entity_id)
    stored = store.get_entity(kind, entity_id)
    if stored is None:
        raise HTTPException(status_code=404, detail=f"no entity {kind}/{entity_id}")
    return R.EntityOut.model_validate(stored)


@router.put(
    "/entities/{kind}/{entity_id}",
)
def put_entity(
    kind: str,
    entity_id: str,
    body: EntityPut,
    store: AgentStore = Depends(get_agent_store),
) -> R.EntityPutOut:
    _validate_entity_key(kind)
    _validate_entity_key(entity_id)
    try:
        revision = store.put_entity(kind, entity_id, body.data, body.revision)
    except EntityConflict as exc:
        raise HTTPException(
            status_code=409,
            detail={"message": "stale revision", "stored_revision": exc.stored_revision},
        ) from exc
    stored = store.get_entity(kind, entity_id)
    return R.EntityPutOut.model_validate({
        "kind": kind,
        "entity_id": entity_id,
        "revision": revision,
        "updated_at": stored["updated_at"] if stored is not None else None,
    })


@router.delete(
    "/entities/{kind}/{entity_id}",
    status_code=204,
)
def delete_entity(kind: str, entity_id: str, store: AgentStore = Depends(get_agent_store)) -> None:
    _validate_entity_key(kind)
    _validate_entity_key(entity_id)
    store.delete_entity(kind, entity_id)


@router.post(
    "/sessions/{session_id}/messages",
)
async def post_message(
    session_id: str,
    body: MessageIn,
    request: Request,
    store: AgentStore = Depends(get_agent_store),
) -> StreamingResponse:
    """Run one turn and stream it as ``text/event-stream``."""
    _require_session(store, session_id)
    text = body.text.strip()
    if len(body.text) > MAX_MESSAGE_CHARS:
        raise HTTPException(
            status_code=413,
            detail=f"message too long (max {MAX_MESSAGE_CHARS} characters)",
        )
    if not text:
        raise HTTPException(status_code=400, detail="message text must be non-empty")

    model = get_agent_model(request, body.model)
    loop = asyncio.get_running_loop()
    queue: asyncio.Queue[Event | None] = asyncio.Queue()
    flags = _cancel_flags(request)
    if session_id in flags:
        # A second turn beside a running one doubled every lake scan and
        # interleaved two answers into one transcript.
        raise HTTPException(
            status_code=409,
            detail="this chat is still answering the previous message; stop it or wait",
        )
    cancel_flag = flags[session_id] = threading.Event()

    # The tool the worker is inside, for the keep-alive below: (name, call_id, since).
    running: list[tuple[str, str, float]] = []

    def emit(event: Event) -> None:
        if isinstance(event, ToolCallStarted):
            running[:] = [(event.tool, event.call_id, time.monotonic())]
        elif isinstance(event, ToolCallFinished):
            running.clear()
        stored = store.append_event(session_id, event)
        # One-stream contract: also hand the event to the app's stream hook, which
        # W3D installs as ``app.state.stream_publish``. Absent until then.
        publish = getattr(request.app.state, "stream_publish", None)
        if publish is not None:
            publish(stored.envelope(session_id))
        try:
            loop.call_soon_threadsafe(queue.put_nowait, stored)
        except RuntimeError:
            # The event loop closed (client gone). The event is in the log, so
            # a reconnect still sees it; the stream is what died, not the turn.
            pass

    def work() -> None:
        # The ported tools answer from the app's own services (quotes, chains,
        # news, portfolio, desk), so the graph is bound for this turn here.
        services = install_from_state(request.app.state)
        services.app, services.loop = request.app, loop
        try:
            run_turn(
                store=store,
                session_id=session_id,
                user_text=text,
                model=model,
                emit=emit,
                cancel=cancel_flag.is_set,
            )
        except Exception as exc:  # last resort: the stream must be terminated
            emit(TurnError(message=str(exc) or type(exc).__name__))
        finally:
            flags.pop(session_id, None)
            try:
                loop.call_soon_threadsafe(queue.put_nowait, None)
            except RuntimeError:
                pass

    async def event_stream() -> AsyncIterator[str]:
        # `run_turn` is synchronous (SQLite, the backtest engine and the SDKs
        # are all blocking), so it runs on a worker and hands events back to
        # this generator through the queue. Running it inline would freeze the
        # loop for every other request in the process.
        while True:
            try:
                item = await asyncio.wait_for(queue.get(), _KEEPALIVE_S)
            except TimeoutError:
                # A model round or a lake scan can be silent for minutes. These
                # frames are not stored: they say the turn is alive, using the
                # two names the chat page already keeps a turn open on.
                if running:
                    tool, call_id, since = running[0]
                    beat = {
                        "tool": tool,
                        "call_id": call_id,
                        "elapsed_s": int(time.monotonic() - since),
                    }
                    yield f"event: tool_heartbeat\ndata: {json.dumps(beat)}\n\n"
                else:
                    yield "event: llm_waiting\ndata: {}\n\n"
                continue
            if item is None:
                break
            yield item.to_sse()

    # Started here, not inside the generator: a client that drops before the
    # body is read would otherwise leave the session marked as running forever.
    loop.run_in_executor(None, work)

    return StreamingResponse(event_stream(), media_type="text/event-stream", headers=_SSE_HEADERS)


@router.get("/sessions/{session_id}/events")
def replay_events(
    session_id: str,
    request: Request,
    after: int | None = None,
    store: AgentStore = Depends(get_agent_store),
) -> StreamingResponse:
    """Replay stored events after ``after`` (or ``Last-Event-ID``).

    Replay only, deliberately: a reconnect gets the frames it missed and the
    stream closes. Resuming a *live* turn is the POST stream's job, and mixing
    the two here would mean two writers racing for the same session's log.
    """
    _require_session(store, session_id)
    if after is None:
        header = request.headers.get("last-event-id")
        if header is not None and header.strip().isdigit():
            after = int(header.strip())
    events = store.events_after(session_id, after_id=after)

    async def replay() -> AsyncIterator[str]:
        for event in events:
            yield event.to_sse()

    return StreamingResponse(replay(), media_type="text/event-stream", headers=_SSE_HEADERS)


@router.get("/sessions/{session_id}/runs")
def list_runs(
    session_id: str, store: AgentStore = Depends(get_agent_store)
) -> list[R.RunSummaryOut]:
    """Run summaries. The result (equity curve included) is fetched by id."""
    _require_session(store, session_id)
    return [
        {
            "run_id": run["run_id"],
            "call_id": run["call_id"],
            "args": run["args"],
            "created_at": run["created_at"],
        }
        for run in store.list_runs(session_id)
    ]


@router.get("/runs/{run_id}")
def get_run(run_id: str, store: AgentStore = Depends(get_agent_store)) -> R.RunOut:
    run = store.get_run(run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="unknown run")
    return R.RunOut.model_validate(run)


class ReportIn(BaseModel):
    session_id: str
    title: str = ""
    run_ids: list[str] = []


@router.post("/reports")
def create_report(
    body: ReportIn, store: AgentStore = Depends(get_agent_store)
) -> R.ReportCreatedOut:
    """Render a report from the stored run rows and persist it.

    Deliberately no model call: the markdown is a transcription of rows this
    same store holds, so a report cannot contradict the run it cites. An
    unknown run is refused rather than silently omitted — a report that drops
    a run it was asked about is a report about different runs.
    """
    _require_session(store, body.session_id)
    if not body.run_ids:
        raise HTTPException(status_code=422, detail="run_ids must not be empty")
    runs: list[dict[str, Any]] = []
    for run_id in body.run_ids:
        run = store.get_run(run_id)
        if run is None:
            raise HTTPException(status_code=404, detail=f"unknown run: {run_id}")
        runs.append(run)
    markdown = render_report(runs, title=body.title)
    report_id = store.save_report(body.session_id, body.title, list(body.run_ids), markdown)
    return R.ReportCreatedOut.model_validate({"report_id": report_id, "markdown": markdown})


@router.get("/reports")
def list_reports(
    session_id: str | None = None, store: AgentStore = Depends(get_agent_store)
) -> list[R.ReportOut]:
    """Stored reports, newest first; every session's when ``session_id`` is absent."""
    if session_id is not None:
        _require_session(store, session_id)
    return [R.ReportOut.model_validate(item) for item in store.list_reports(session_id)]
