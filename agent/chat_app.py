"""Chat with the TradeX research agent and see what its tools returned.

Run:   .venv/bin/streamlit run agent/chat_app.py
Needs: the backend on port 8000 (TRADEX_API overrides) with an AI provider set.

The page draws only tool results (bars, indicator points, tables), never numbers
from the model's text. Results are read from the agent's own store because the
chat stream carries tool names and arguments but not their results.
"""

from __future__ import annotations

import json
import os
import sqlite3
from typing import Any

import pandas as pd
import plotly.graph_objects as go
import requests
import streamlit as st
from plotly.subplots import make_subplots

from tradex_agent.store import default_db_path

API = os.environ.get("TRADEX_API", "http://127.0.0.1:8000")
TIME_KEYS = ("timestamp", "time", "date", "ts")
OHLC = ["open", "high", "low", "close"]
# shortcut: sent with every question because the backend prompt does not know this
# page exists; move it into tradex_agent.prompt once that reaches the running backend.
PAGE_NOTE = (
    "(Page note: this page draws charts and tables itself from your tool results. "
    "To show a chart, load the bars with market_history and any indicator with "
    "compute_indicator. Never type out bars or prices you did not load, and never "
    "say you cannot plot.)"
)
NO_DATA = (
    "No data was loaded for this answer. Any number in it did not come from the "
    "system and may be made up. Ask again, or pick another model in the sidebar."
)


def tables(result: Any) -> list[tuple[str, pd.DataFrame]]:
    """Every list of row-dicts inside a tool result, as (label, frame)."""
    out: list[tuple[str, pd.DataFrame]] = []

    def walk(label: str, node: Any) -> None:
        if isinstance(node, list) and node and all(isinstance(r, dict) for r in node):
            out.append((label, pd.DataFrame(node)))
        elif isinstance(node, dict):
            for key, value in node.items():
                walk(str(key), value)

    walk("result", result)
    return out


def time_col(df: pd.DataFrame) -> str | None:
    return next((c for c in TIME_KEYS if c in df.columns), None)


def tool_calls(session_id: str) -> list[dict[str, Any]]:
    """This chat's finished tool calls. Read-only: the same file holds provider keys."""
    conn = sqlite3.connect(f"file:{default_db_path()}?mode=ro", uri=True)
    try:
        rows = conn.execute(
            "SELECT tool_name, args_json, result_json FROM agent_tool_calls "
            "WHERE session_id = ? ORDER BY started_at, rowid",
            (session_id,),
        ).fetchall()
    finally:
        conn.close()
    return [
        {"tool": name, "args": json.loads(args or "{}"), "result": json.loads(result or "null")}
        for name, args, result in rows
    ]


def price_chart(symbol: str, bars: pd.DataFrame, studies: list[tuple[str, pd.DataFrame]]) -> go.Figure:
    """Candles, with each indicator on the price pane if it sits in the price range."""
    t = time_col(bars)
    lo, hi = bars["low"].min(), bars["high"].max()
    over, under = [], []
    for name, df in studies:
        values = df.drop(columns=[time_col(df)]).select_dtypes("number")
        (over if lo <= values.stack().median() <= hi else under).append((name, df, values))
    fig = make_subplots(
        rows=2 if under else 1, cols=1, shared_xaxes=True,
        row_heights=[0.7, 0.3] if under else [1.0], vertical_spacing=0.04,
    )
    fig.add_trace(
        go.Candlestick(x=bars[t], open=bars["open"], high=bars["high"], low=bars["low"],
                       close=bars["close"], name=symbol),
        row=1, col=1,
    )
    for row, group in ((1, over), (2, under)):
        for name, df, values in group:
            for col in values.columns:
                fig.add_trace(go.Scatter(x=df[time_col(df)], y=values[col], name=f"{name} {col}"),
                              row=row, col=1)
    # Hide weekends so daily candles sit side by side.
    fig.update_xaxes(rangebreaks=[dict(bounds=["sat", "mon"])], rangeslider_visible=False)
    fig.update_layout(height=520 if under else 420, margin=dict(l=10, r=10, t=30, b=10), title=symbol)
    return fig


def draw(calls: list[dict[str, Any]], key: str) -> None:
    """Charts for bars and indicator points, a table for everything."""
    if not calls:
        st.warning(NO_DATA)
        return
    bars: dict[str, pd.DataFrame] = {}
    studies: dict[str, list[tuple[str, pd.DataFrame]]] = {}
    plain: list[tuple[str, pd.DataFrame]] = []
    for call in calls:
        symbol = str(call["args"].get("symbol", "")).upper()
        for label, df in tables(call["result"]):
            t = time_col(df)
            title = f"{call['tool']} · {symbol or label}"
            plain.append((title, df))
            if not t:
                continue
            df = df.assign(**{t: pd.to_datetime(df[t], errors="coerce")})
            if set(OHLC) <= set(df.columns):
                bars[symbol or label] = df
            elif not df.select_dtypes("number").empty:
                name = str(call["args"].get("indicator", label))
                studies.setdefault(symbol or label, []).append((name, df))
    for i, (symbol, df) in enumerate(bars.items()):
        st.plotly_chart(price_chart(symbol, df, studies.pop(symbol, [])), key=f"{key}-p{i}")
    for i, (symbol, group) in enumerate(studies.items()):  # indicators with no bars loaded
        for j, (name, df) in enumerate(group):
            st.caption(f"{symbol} · {name}")
            values = df.select_dtypes("number")
            fig = go.Figure([go.Scatter(x=df[time_col(df)], y=values[c], name=c) for c in values])
            fig.update_layout(height=300, margin=dict(l=10, r=10, t=10, b=10))
            st.plotly_chart(fig, key=f"{key}-s{i}-{j}")
    for i, (title, df) in enumerate(plain):
        with st.expander(f"Table: {title} ({len(df)} rows)", expanded=not bars and not studies and i == 0):
            st.dataframe(df, key=f"{key}-t{i}")


@st.cache_data(ttl=3600)
def free_models() -> tuple[list[str], str]:
    """OpenRouter's free models and the backend's current default, from the backend."""
    try:
        default = requests.get(f"{API}/api/agent/models", timeout=5).json().get("default", "")
        listed = requests.get(
            f"{API}/api/agent/settings/llm/models", params={"provider": "openrouter"}, timeout=30
        ).json()["models"]
    except (requests.RequestException, ValueError, KeyError):
        return [], ""
    return [m["id"] for m in listed if m["id"].endswith(":free")], default


def ask(session_id: str, text: str, status: Any, model: str | None = None) -> str:
    """Send one message, show tool activity as it happens, return the answer text."""
    parts: list[str] = []
    kind = ""
    with requests.post(
        f"{API}/api/agent/sessions/{session_id}/messages",
        json={"text": f"{text}\n\n{PAGE_NOTE}", "model": model}, stream=True, timeout=(5, 600),
    ) as reply:
        if reply.status_code != 200:
            return f"**The backend answered {reply.status_code}:** {reply.text[:300]}"
        for line in reply.iter_lines(decode_unicode=True):
            if line.startswith("event:"):
                kind = line[6:].strip()
            elif line.startswith("data:"):
                data = json.loads(line[5:])
                if kind == "message.delta":
                    parts.append(data["text"])
                elif kind == "tool.started":
                    status.write(f"`{data['tool']}` {data['args']}")
                elif kind == "turn.error":
                    parts.append(f"**Error:** {data['message']}")
    return "\n\n".join(parts) or "(no answer)"


def main() -> None:
    st.set_page_config(page_title="TradeX chat", layout="wide")
    st.title("TradeX chat")
    st.caption("Read-only research. Times are IST. Charts and tables show tool results only.")
    state = st.session_state
    state.setdefault("turns", [])
    if st.sidebar.button("New chat"):
        state.pop("session_id", None)
        state.turns = []
    models, default = free_models()
    model = st.sidebar.selectbox(
        "Model (OpenRouter, free)", models,
        index=models.index(default) if default in models else 0,
    ) if models else None
    st.sidebar.markdown(
        "Try:\n- Show RELIANCE daily candles for the last 3 months with SMA 20 and RSI\n"
        "- Top gainers today\n- Which Nifty 500 stocks have the strongest 1-month momentum?"
    )

    for n, turn in enumerate(state.turns):
        st.chat_message("user").write(turn["question"])
        with st.chat_message("assistant"):
            st.markdown(turn["answer"])
            draw(turn["calls"], key=f"turn{n}")

    question = st.chat_input("Ask about a stock, an indicator, a screen or a backtest")
    if not question:
        return
    st.chat_message("user").write(question)
    with st.chat_message("assistant"):
        try:
            if "session_id" not in state:
                made = requests.post(f"{API}/api/agent/sessions", json={}, timeout=5)
                made.raise_for_status()
                state.session_id = made.json()["session_id"]
            seen = len(tool_calls(state.session_id))
            with st.status("Working…") as status:
                answer = ask(state.session_id, question, status, model)
                status.update(label="Done", state="complete")
            calls = [c for c in tool_calls(state.session_id)[seen:] if c["result"] is not None]
        except (requests.RequestException, sqlite3.Error) as exc:
            st.error(f"Could not reach the backend at {API} or its chat store: {exc}")
            return
        st.markdown(answer)
        draw(calls, key=f"turn{len(state.turns)}")
    state.turns.append({"question": question, "answer": answer, "calls": calls})


if __name__ == "__main__":
    main()
