"""Loopback-only HTTP MCP JSON-RPC 2.0 endpoint (``POST /api/mcp``)."""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from tradex_agent.server import handle_request
from tradex_agent.services import install, install_from_state

_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost", "testclient"})

router = APIRouter(prefix="/api", tags=["mcp"])


@router.post("/mcp")
async def mcp_rpc(request: Request) -> Response:
    """Handle one JSON-RPC 2.0 MCP request or notification over loopback HTTP."""
    client = request.client
    host = client.host if client else None
    if host not in _LOOPBACK_HOSTS:
        raise HTTPException(status_code=403, detail="mcp endpoint restricted to loopback")

    # A cross-site form/text POST cannot set this type without a CORS preflight.
    content_type = request.headers.get("content-type", "").split(";")[0].strip().lower()
    if content_type != "application/json":
        return JSONResponse(
            status_code=415,
            content={
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32600, "message": "content type must be application/json"},
            },
        )

    try:
        payload = await request.json()
    except (ValueError, TypeError):
        payload = None

    if not isinstance(payload, dict):
        return JSONResponse(
            status_code=400,
            content={
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32600, "message": "invalid request"},
            },
        )

    if payload.get("id") is None:
        return Response(status_code=202)

    loop = asyncio.get_running_loop()

    def _run() -> dict[str, Any]:
        svc = install_from_state(request.app.state)
        svc.app, svc.loop = request.app, loop
        try:
            return handle_request(payload)  # never allow_mcp_only: write tools are stdio-only
        finally:
            install(None)

    body = await asyncio.to_thread(_run)
    return JSONResponse(
        content={"jsonrpc": "2.0", "id": payload.get("id"), **body}
    )
