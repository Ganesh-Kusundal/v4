"""Helpers shared by the gateway route modules."""

from __future__ import annotations

import asyncio
import time
from datetime import datetime
from functools import partial
from typing import Any

from tradex_gateway.errors import BadRequest, BrokerUnavailable


async def _run_in_executor(state: Any, executor: Any, fn: Any, *args: Any, **kwargs: Any) -> Any:
    loop = asyncio.get_running_loop()
    # shortcut: the worker thread keeps running after the caller times out; only
    # the wait is bounded. Upgrade when adapters expose cancellable calls.
    try:
        return await asyncio.wait_for(
            loop.run_in_executor(executor, partial(fn, *args, **kwargs)),
            state.config.request_timeout,
        )
    except TimeoutError as exc:
        raise BrokerUnavailable("request timed out") from exc


async def _run(state: Any, fn: Any, *args: Any, **kwargs: Any) -> Any:
    return await _run_in_executor(state, state.executor, fn, *args, **kwargs)


async def _run_history(state: Any, fn: Any, *args: Any, **kwargs: Any) -> Any:
    """History runs on its own pool so live-feed rotation storms (which
    saturate the shared broker pool with subscribe/reconnect work) cannot
    starve /v1/history into timeouts and cooldown cascades."""
    executor = getattr(state, "history_executor", None) or state.executor
    return await _run_in_executor(state, executor, fn, *args, **kwargs)


def _query_moment(value: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError as exc:
        raise BadRequest(f"invalid timestamp: {value!r}") from exc
    if parsed.tzinfo is None:
        raise BadRequest("timestamp must include a UTC offset")
    return parsed


def _now_ms() -> int:
    return int(time.time() * 1000)
