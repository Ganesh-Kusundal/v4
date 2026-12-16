"""TradeX v4 interface package.

Provides CLI and HTTP API.

The HTTP API lives in ``tradex_interfaces.fastapi_app`` (FastAPI +
uvicorn) and is intentionally *not* imported here so the base package stays
importable without the optional ``api`` extra.  It is reached lazily by the
``tradex serve`` CLI command.
"""

# Binds what the agent tools need from this layer; cheap, and done here so the
# tools answer however this package was reached (app, CLI, a test).
from tradex_interfaces import agent_bridge as _agent_bridge  # noqa: F401
from tradex_interfaces.cli import main as cli_main

__all__ = [
    "cli_main",
]
