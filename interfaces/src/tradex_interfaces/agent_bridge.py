"""Bind the interface-layer code the agent tools call, and run the MCP server.

``tradex_agent`` may not import this layer, so the edge points the other way:
importing this module registers the lake query functions, the overview route's
datalake loader and the readiness helper with ``tradex_agent.services``. The
package ``__init__`` imports it, and ``tradex-agent`` (the stdio server) starts
here, so the tools answer the same however the process began.
"""

from __future__ import annotations

from typing import Any

from tradex_agent import services


def _lake() -> Any:
    from tradex_interfaces.routes import lake_query

    return lake_query


def _overview_loader() -> Any:
    from tradex_interfaces.routes.market_overview import datalake_loader

    return datalake_loader


def _readiness() -> Any:
    from tradex_interfaces._helpers import readiness

    return readiness


services.bind(lake=_lake, overview_loader=_overview_loader, readiness=_readiness)


def main() -> None:
    from tradex_agent.server import main as serve_stdio

    serve_stdio()


if __name__ == "__main__":
    main()
