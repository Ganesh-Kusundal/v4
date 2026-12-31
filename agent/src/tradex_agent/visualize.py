"""Choose how a turn's tables are drawn.

A second, tool-less model call reads the question, the answer and the shape of
each loaded table, and returns a layout: which table becomes ranked bars, tiles
or a plain table, and whether the prose stays open. The model names tables and
columns only. Every number on screen still comes from the tool result, so a
layout cannot carry a made-up figure, and a block naming a table or column that
does not exist is dropped. When the model fails, is slow or returns nothing
usable, fixed rules pick the layout instead.
"""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from tradex_agent.llm import ChatMessage, ChatModel

KINDS = ("bars", "tiles", "table")
MAX_BLOCKS = 6
#: Long on purpose: the page draws its own layout at once and swaps this one in,
#: and a free reasoning model needs well over 15s for it (measured 2026-12-31).
#: shortcut: a slow model is abandoned, not cancelled (its thread finishes
#: unseen); switch to a cancellable client call if these pile up.
MODEL_TIMEOUT_S = 45.0

_PROMPT = """You lay out the answer of a stock research chat. You are given the \
user's question, the written answer, and the tables the answer was built from \
(columns and a few sample rows). Decide how each table should be drawn.

Reply with one JSON object and nothing else:
{"text": "collapsed" | "shown",
 "blocks": [
   {"kind": "bars", "table": "<table id>", "label": "<column>", "value": "<numeric column>", "title": "<short title>"},
   {"kind": "tiles", "table": "<table id>", "label": "<column>", "value": "<numeric column>", "limit": 4},
   {"kind": "table", "table": "<table id>", "columns": ["<column>", ...], "title": "<short title>"}
 ]}

Rules:
- "bars": a ranking or comparison of rows by one number (top gainers, relative volume, returns).
- "tiles": the first few rows as headline figures; use sparingly, at most once.
- "table": the full rows, with the most useful columns first.
- Use only table ids and column names given to you. Never write a number yourself.
- Order blocks as the reader should see them. Use "collapsed" for text when the blocks already show what the answer says.
"""


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _numeric_columns(table: dict[str, Any]) -> list[str]:
    rows = table.get("rows") or []
    return [
        c for c in table["columns"] if rows and all(_is_number(r.get(c)) for r in rows)
    ]


def rule_plan(tables: list[dict[str, Any]]) -> dict[str, Any]:
    """The layout fixed rules pick: ranked bars for a label + percent table, else a table."""
    blocks: list[dict[str, Any]] = []
    for table in tables:
        numeric = _numeric_columns(table)
        rows = table.get("rows") or []
        labels = [
            c for c in table["columns"] if rows and all(isinstance(r.get(c), str) for r in rows)
        ]
        label = "symbol" if "symbol" in labels else (labels[0] if labels else None)
        value = next(
            (c for c in numeric if any(k in c.lower() for k in ("pct", "change", "return"))),
            None,
        )
        if label and value and 2 <= int(table.get("row_count") or 0) <= 30:
            blocks.append({"kind": "bars", "table": table["id"], "label": label, "value": value})
        blocks.append({"kind": "table", "table": table["id"]})
    text = "collapsed" if any(b["kind"] == "bars" for b in blocks) else "shown"
    return {"source": "rules", "text": text, "blocks": blocks[:MAX_BLOCKS]}


def _clean(raw: Any, tables: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Keep only blocks that name a real table and real columns; None if nothing survives."""
    if not isinstance(raw, dict) or not isinstance(raw.get("blocks"), list):
        return None
    by_id = {t["id"]: t for t in tables}
    blocks: list[dict[str, Any]] = []
    for item in raw["blocks"]:
        if not isinstance(item, dict) or item.get("kind") not in KINDS:
            continue
        table = by_id.get(item.get("table"))
        if table is None:
            continue
        block: dict[str, Any] = {"kind": item["kind"], "table": table["id"]}
        if item["kind"] == "table":
            wanted = item.get("columns")
            if isinstance(wanted, list):
                kept = [c for c in wanted if c in table["columns"]]
                if kept:
                    block["columns"] = kept
        else:
            if item.get("label") not in table["columns"]:
                continue
            if item.get("value") not in _numeric_columns(table):
                continue
            block["label"], block["value"] = item["label"], item["value"]
            if item["kind"] == "tiles":
                limit = item.get("limit")
                block["limit"] = min(max(limit, 1), 4) if _is_number(limit) else 4
        title = item.get("title")
        if isinstance(title, str) and title.strip():
            block["title"] = title.strip()[:80]
        blocks.append(block)
    if not blocks:
        return None
    text = raw.get("text") if raw.get("text") in ("collapsed", "shown") else "shown"
    return {"source": "model", "text": text, "blocks": blocks[:MAX_BLOCKS]}


def _ask(model: ChatModel, question: str, answer: str, tables: list[dict[str, Any]]) -> Any:
    payload = {"question": question, "answer": answer[:2000], "tables": tables}
    reply = model.complete(
        [
            ChatMessage(role="system", content=_PROMPT),
            ChatMessage(role="user", content=json.dumps(payload, default=str)),
        ],
        [],
    ).content
    start, end = reply.find("{"), reply.rfind("}")
    return json.loads(reply[start : end + 1]) if 0 <= start < end else None


def plan_visuals(
    model: ChatModel | None,
    question: str,
    answer: str,
    tables: list[dict[str, Any]],
    *,
    timeout: float = MODEL_TIMEOUT_S,
) -> dict[str, Any]:
    """The model's layout when it gives a usable one, else :func:`rule_plan`."""
    if model is None or not tables:
        return rule_plan(tables)
    pool = ThreadPoolExecutor(max_workers=1)
    try:
        raw = pool.submit(_ask, model, question, answer, tables).result(timeout=timeout)
    except Exception:  # noqa: BLE001 - any model failure means the rules decide
        raw = None
    finally:
        pool.shutdown(wait=False)
    return _clean(raw, tables) or rule_plan(tables)


__all__ = ["KINDS", "plan_visuals", "rule_plan"]
