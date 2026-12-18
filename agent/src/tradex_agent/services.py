"""The application services a ported agent tool may call (W4D T2).

A tool is a thin adapter: it validates its arguments, calls the same service the
REST route calls, and returns JSON. It never builds an engine, opens a store or
talks to a broker itself — that is why the service graph lives here and not in
``agent/tools.py``.

The graph is the running app's own state (``app.state.directory``,
``app.state.quotes``, the bound ``Desk`` …), so it is installed per turn from
the app. The standalone MCP stdio server has no app, so a tool that needs a
service raises a stated ``RuntimeError`` instead of building a second,
half-wired copy of the app; the datalake and backtest tools need no graph and
still answer there.
"""

from __future__ import annotations

from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any


@dataclass(slots=True)
class AgentServices:
    """The services the ported tools answer from. Unbound fields stay ``None``."""

    directory: Any = None
    quotes: Any = None
    depth: Any = None
    chains: Any = None
    news: Any = None
    portfolio: Any = None
    fundamentals: Any = None
    desk: Any = None
    session: Any = None
    #: The running ASGI app and its event loop, for tools that call the app's own routes.
    app: Any = None
    loop: Any = None

    def service(self, name: str) -> Any:
        """Return one bound service, or refuse with the reason it is missing."""
        value = getattr(self, name, None)
        if value is None:
            raise RuntimeError(
                f"the '{name}' service is not available in this process: this tool "
                "reads the trading app's services and does not run standalone"
            )
        return value


#: The graph installed by the app for the current context (see :func:`install`).
_installed: ContextVar[AgentServices | None] = ContextVar("tradex_agent_services", default=None)


def install(services: AgentServices | None) -> None:
    """Bind the service graph the tools read; ``None`` unbinds it."""
    _installed.set(services)


def install_from_state(state: Any) -> AgentServices:
    """Build the graph from ``app.state`` and bind it. Missing services stay unbound."""
    services = AgentServices(
        directory=getattr(state, "directory", None),
        quotes=getattr(state, "quotes", None),
        depth=getattr(state, "depth", None),
        chains=getattr(state, "chains", None),
        news=getattr(state, "news", None),
        portfolio=getattr(state, "portfolio", None),
        fundamentals=getattr(state, "fundamentals", None),
        desk=getattr(state, "desk", None),
        session=getattr(state, "session", None),
    )
    install(services)
    return services


def runtime_note() -> str:
    """What the live tools are reading from, for the system prompt.

    On the paper broker a quote is a simulated price and the instrument master,
    chains and portfolio are empty; without this the model reports them as market data.
    """
    broker = getattr(current().session, "broker_id", None)
    name = str(getattr(broker, "value", broker) or "").upper()
    session = current().session
    data = getattr(session, "__dict__", {}).get("_data_broker")
    if name == "PAPER" and data is not None:
        return (
            "Orders are simulated on the PAPER broker; quotes, chains and history come "
            "from a real data broker. `get_portfolio` is the simulated book."
        )
    if name == "PAPER":
        return (
            "The app is running on the PAPER broker. `get_quote` prices are simulated, "
            "and `get_portfolio`, `get_options_chain` and `get_futures_contracts` are "
            "empty or unavailable: never present them as market data. Use the datalake "
            "tools for every real price, and say the last stored day is the latest you have."
        )
    return f"Live market tools read the {name} broker." if name else ""


#: Interface-layer code a few tools call (the lake query functions, the overview
#: loader, the readiness helper). This package may not import that layer, so the
#: layer registers a loader per name once per process; each is resolved on first
#: use because the lake one pulls in DuckDB.
_providers: dict[str, Any] = {}
_resolved: dict[str, Any] = {}


def bind(**providers: Any) -> None:
    """Register ``name=loader``; ``loader()`` returns the thing the tool calls."""
    _providers.update(providers)
    for name in providers:
        _resolved.pop(name, None)


def bound(name: str) -> Any:
    """The registered provider, or a stated refusal when nothing bound it."""
    if name not in _resolved:
        loader = _providers.get(name)
        if loader is None:
            raise RuntimeError(
                f"'{name}' is not bound in this process: start the agent through "
                "the trading app or the `tradex-agent` command"
            )
        _resolved[name] = loader()
    return _resolved[name]


def current() -> AgentServices:
    """The installed graph, or an empty one (every service access then refuses)."""
    return _installed.get() or AgentServices()


def require(name: str) -> Any:
    """Shorthand for a tool: ``require('quotes').quote(...)``."""
    return current().service(name)
