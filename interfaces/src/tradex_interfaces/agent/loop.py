"""The bounded tool-calling loop: one turn, streamed as events.

The loop owns the two things a chat model cannot be trusted with: how many
steps a turn may take, and what a failed tool means. A model that keeps asking
for tools stops at :data:`MAX_STEPS` with a stated reason instead of running
until the process dies, and a tool that raises is fed back as
``{"error": ...}`` so the model can correct itself in the same turn — the
alternative, aborting the turn on the first bad argument, turns a recoverable
mistake into a dead conversation.

Tool messages are not persisted. The transcript holds what the *user* and the
assistant said; a tool result is working state for one turn (the run it
produced is persisted separately, via ``agent_runs``). That keeps a reloaded
session readable, and keeps a 5,000-bar tool result from being replayed into a
later turn's context.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from tradex_interfaces.agent.events import (
    Event,
    MessageDelta,
    RunSaved,
    ToolCallFinished,
    ToolCallStarted,
    TurnDone,
    TurnError,
    UiFrame,
    Usage,
)
from tradex_interfaces.agent.llm import ChatMessage, ChatModel, ToolCall
from tradex_interfaces.agent.prompt import SYSTEM_PROMPT
from tradex_interfaces.agent.schemas import TOOL_SPECS
from tradex_interfaces.agent.services import runtime_note
from tradex_interfaces.agent.store import AgentStore
from tradex_interfaces.agent.ui import frame_for, metrics_frame

#: Tool calls a single turn may make. Counted per call, not per model round, so
#: one round of parallel calls spends several: 6 was exhausted by a single
#: confused round of searches before any data tool ran.
MAX_STEPS = 12

#: Transcript messages replayed into a turn's context.
MAX_HISTORY_MESSAGES = 40

#: Characters of a tool result fed back to the model. The full result is kept
#: in the run record; the model only needs enough to answer.
MAX_TOOL_RESULT_CHARS = 12000

#: Sent when the step limit is reached, in place of another tool round.
_WRAP_UP = (
    "You have used every tool step allowed for this turn. Do not call another tool. "
    "Answer now from the results you already have, and say plainly what you could not check."
)

#: Auto-title length (the first user message, whitespace-collapsed).
MAX_TITLE_CHARS = 60


def _clip(result: Any) -> str:
    """The tool result as the model sees it: whole when it fits, else its head.

    An oversized result keeps every scalar field and as many leading items of
    its largest list as fit, so what the model reads is still valid JSON and
    says how much was left out. A cut-off string of JSON read as "the data".
    """
    raw = json.dumps(result, default=str)
    if len(raw) <= MAX_TOOL_RESULT_CHARS:
        return raw
    if isinstance(result, dict):
        sizes = {
            k: len(json.dumps(v, default=str)) for k, v in result.items() if isinstance(v, list)
        }
        key = max(sizes, key=lambda k: sizes[k], default=None)
        if key is not None:
            budget = MAX_TOOL_RESULT_CHARS - (len(raw) - sizes[key]) - 300
            kept: list[Any] = []
            for item in result[key]:
                budget -= len(json.dumps(item, default=str)) + 2
                if budget < 0:
                    break
                kept.append(item)
            if kept:
                note = {
                    "field": key,
                    "shown": len(kept),
                    "total": len(result[key]),
                    "hint": "only the first items fit; aggregate with query_datalake_sql "
                    "or ask for a narrower window instead of reading rows",
                }
                return json.dumps({**result, key: kept, "truncated": note}, default=str)
    return json.dumps(
        {"truncated": True, "chars": len(raw), "preview": raw[:MAX_TOOL_RESULT_CHARS]}
    )


def _dispatch_call(
    *,
    store: AgentStore,
    session_id: str,
    call: ToolCall,
    emit: Callable[[Event], None],
) -> str:
    """Run one tool call, emitting its lifecycle, and return its result text."""
    # Imported here, not at module scope: ``server`` pulls in the deterministic
    # core (analytics, replay, the datalake loader), and the API server imports
    # this module at startup. Deferred, that cost lands on the first turn
    # rather than on every process start.
    from tradex_interfaces.agent.server import _dispatch

    call_id = store.start_tool_call(session_id, call.name, call.arguments)
    emit(ToolCallStarted(call_id=call_id, tool=call.name, args=dict(call.arguments)))
    try:
        # `_dispatch` is the gate: it refuses an order-capable name before the
        # handler lookup, so the loop cannot reach past the read-only registry.
        result: Any = _dispatch(call.name, dict(call.arguments))
        status, error = "ok", None
        if isinstance(result, dict) and result.get("ok") is False:
            # A tool that answers {"ok": false} failed; "ok" here told the UI
            # and the run log that a timed-out query had succeeded.
            status = "error"
            error = ": ".join(
                str(result[k]) for k in ("error", "detail") if result.get(k)
            ) or "tool reported failure"
    except KeyError:
        result, status = None, "error"
        error = f"unknown tool: {call.name!r}"
    except Exception as exc:  # tool errors are reported, not raised out of the turn
        result, status, error = None, "error", str(exc) or type(exc).__name__

    row = store.finish_tool_call(call_id, status, result=result, error=error)
    emit(
        ToolCallFinished(
            call_id=call_id,
            tool=call.name,
            status=status,
            duration_ms=int((row or {}).get("duration_ms", 0) or 0),
            error=error,
        )
    )
    if status == "ok":
        # The pane is a rendering of this result, so it is emitted with the
        # result and composed from it — never from the model's description of
        # it. A tool with nothing to draw emits nothing.
        frame = frame_for(call.name, dict(call.arguments), result)
        if frame is not None:
            emit(UiFrame(lang=frame))
    if status == "ok" and call.name == "backtest":
        run_id = store.save_run(session_id, call_id, call.arguments, result)
        emit(RunSaved(run_id=run_id))
        emit(UiFrame(lang=metrics_frame(run_id)))
    if result is None:
        return _clip({"error": error})
    return _clip(result)


def _emit_usage(emit: Callable[[Event], None], input_tokens: int, output_tokens: int) -> None:
    """One usage event per turn, and only when the provider reported tokens.

    The echo model and the test doubles report none; a `usage` event of 0/0
    would be noise the UI has to filter.
    """
    if input_tokens or output_tokens:
        emit(Usage(input_tokens=input_tokens, output_tokens=output_tokens))


def _stop(
    *,
    store: AgentStore,
    session_id: str,
    emit: Callable[[Event], None],
    text: str,
    error: str,
    input_tokens: int = 0,
    output_tokens: int = 0,
) -> None:
    """Close a turn that could not produce an answer, keeping the transcript honest."""
    store.append_message(session_id, "assistant", text)
    emit(MessageDelta(text=text))
    _emit_usage(emit, input_tokens, output_tokens)
    emit(TurnError(message=error))


def run_turn(
    *,
    store: AgentStore,
    session_id: str,
    user_text: str,
    model: ChatModel,
    emit: Callable[[Event], None],
    max_steps: int = MAX_STEPS,
    system_prompt: str = SYSTEM_PROMPT,
    cancel: Callable[[], bool] = lambda: False,
) -> None:
    """Run one user turn to completion, emitting every event it produces.

    Returns normally whether the turn succeeded or was stopped; a client learns
    the outcome from the last event (``turn.done`` or ``turn.error``). Nothing
    here raises for a tool or provider failure, because the caller is already
    streaming and an exception would be an unstreamable 500.
    """
    store.append_message(session_id, "user", user_text)
    store.title_if_empty(session_id, " ".join(user_text.split())[:MAX_TITLE_CHARS])

    # The model has no clock: without this "yesterday" cannot be resolved to a date.
    today = datetime.now(ZoneInfo("Asia/Kolkata")).strftime("%A %Y-%m-%d")
    history: list[ChatMessage] = [
        ChatMessage(
            role="system",
            content=f"{system_prompt}\n\nToday is {today} (IST). {runtime_note()}".rstrip(),
        )
    ]
    history.extend(
        ChatMessage(role=str(m["role"]), content=str(m["content"]))
        for m in store.list_messages(session_id, limit=MAX_HISTORY_MESSAGES)
    )

    input_tokens = 0
    output_tokens = 0
    steps = 0
    said: list[str] = []

    def cancelled() -> bool:
        """Checked between model rounds and tool calls; a running tool is not interrupted."""
        if not cancel():
            return False
        _stop(
            store=store,
            session_id=session_id,
            emit=emit,
            text="Run cancelled.",
            error="cancelled",
            input_tokens=input_tokens,
            output_tokens=output_tokens,
        )
        return True

    while True:
        if cancelled():
            return
        try:
            response = model.complete(history, TOOL_SPECS)
        except Exception as exc:
            _stop(
                store=store,
                session_id=session_id,
                emit=emit,
                text=f"I could not complete that turn: {exc}",
                error=str(exc) or type(exc).__name__,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
            )
            return

        input_tokens += int(response.usage.input_tokens or 0)
        output_tokens += int(response.usage.output_tokens or 0)

        if response.content:
            said.append(response.content)
            emit(MessageDelta(text=response.content))

        if not response.tool_calls:
            text = "\n\n".join(part for part in said if part).strip()
            store.append_message(session_id, "assistant", text)
            _emit_usage(emit, input_tokens, output_tokens)
            emit(TurnDone(text=text))
            return

        calls = [
            ToolCall(
                name=call.name,
                arguments=dict(call.arguments or {}),
                # A provider id is required to send the result back; a scripted
                # or local model may omit it, so one is supplied here and used
                # consistently on the assistant and tool messages.
                id=call.id or f"call_{steps + offset + 1}",
            )
            for offset, call in enumerate(response.tool_calls)
        ]
        history.append(
            ChatMessage(role="assistant", content=response.content or "", tool_calls=calls)
        )

        for call in calls:
            if cancelled():
                return
            if steps >= max_steps:
                # Out of steps, but not out of evidence: ask once for the answer
                # the results so far support. Twelve good tool results used to
                # end in "narrow the question" with nothing shown for them.
                for unrun in calls[calls.index(call) :]:
                    history.append(
                        ChatMessage(
                            role="tool",
                            content='{"error": "not run: the step limit was reached"}',
                            tool_call_id=unrun.id,
                        )
                    )
                history.append(ChatMessage(role="user", content=_WRAP_UP))
                try:
                    final = model.complete(history, TOOL_SPECS)
                except Exception:
                    final = None
                if final is not None and final.content and not final.tool_calls:
                    input_tokens += int(final.usage.input_tokens or 0)
                    output_tokens += int(final.usage.output_tokens or 0)
                    emit(MessageDelta(text=final.content))
                    text = "\n\n".join(part for part in [*said, final.content] if part).strip()
                    store.append_message(session_id, "assistant", text)
                    _emit_usage(emit, input_tokens, output_tokens)
                    emit(TurnDone(text=text))
                    return
                _stop(
                    store=store,
                    session_id=session_id,
                    emit=emit,
                    text=(
                        f"Stopped after {max_steps} tool steps without a final answer. "
                        "Narrow the question and I will try again."
                    ),
                    error=f"step limit reached ({max_steps})",
                    input_tokens=input_tokens,
                    output_tokens=output_tokens,
                )
                return
            steps += 1
            content = _dispatch_call(store=store, session_id=session_id, call=call, emit=emit)
            history.append(ChatMessage(role="tool", content=content, tool_call_id=call.id))


__all__ = [
    "MAX_HISTORY_MESSAGES",
    "MAX_STEPS",
    "MAX_TOOL_RESULT_CHARS",
    "run_turn",
]
