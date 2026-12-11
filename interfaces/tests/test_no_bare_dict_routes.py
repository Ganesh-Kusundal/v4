"""T1 guard — no route in a W4A-owned route file returns a bare dict.

Every HTTP route in the files below must declare a ``response_model`` (or be
registered imperatively with one, as ``orders.py`` does): a handler returning
an untyped ``dict`` is a wire shape nothing checks, so a key appearing or
disappearing is a silent contract change. The check is structural (AST over
the route modules) rather than a live-app walk because several routers need
a bound session to construct.

Scope, per the file-manifest (``owners_in_order`` contains ``W4A``):

* ``routes/agent.py`` is excluded — its response models are W4D's, added in
  W4D's own file (wave 4a R2-R4).
* ``routes/stream.py`` / ``stream_indicators.py`` are W3D/W4F-owned and carry
  WebSocket routes only; there is no HTTP response model to declare.
* ``routes/safety.py`` has no manifest row at all (it landed in wave 1), so
  it is outside the W4A-owned set until INT assigns it.
* A ``204`` route returns no body by definition (workspace DELETE) and is
  exempt; a bare ``response_model=list``/``dict`` is not a model and fails.
"""

from __future__ import annotations

import ast
from pathlib import Path

import tradex_interfaces

ROUTES_DIR = Path(tradex_interfaces.__file__).resolve().parent / "routes"

# W4A-owned route files (manifest owners include W4A). ``__init__``,
# ``_market_helpers`` and ``deps`` define no routes but are listed so a route
# added there later is guarded too.
ROUTE_FILES = [
    "__init__.py",
    "_market_helpers.py",
    "account.py",
    "artifacts.py",
    "chart.py",
    "deps.py",
    "desk.py",
    "extensions.py",
    "health.py",
    "lake_query.py",
    "lake_simulator.py",
    "market_data.py",
    "market_overview.py",
    "options.py",
    "orders.py",
    "portfolio.py",
    "research.py",
    "restrictions.py",
]

_HTTP_METHODS = {"get", "post", "put", "delete", "patch"}

#: Routes that legitimately return a non-JSON body (no wire model exists):
#: the portfolio CSV download (text/csv, Node export.csv port).
_MODEL_EXEMPT: set[tuple[str, str]] = {("portfolio.py", "export_portfolio_csv")}


def _route_path(decorator: ast.Call) -> str:
    if decorator.args and isinstance(decorator.args[0], ast.Constant):
        return str(decorator.args[0].value)
    return "?"


def _is_bare_model(node: ast.expr) -> bool:
    """``list``, ``dict`` or ``list[dict[...]]`` as the whole response model."""
    if isinstance(node, ast.Name):
        return node.id in {"list", "dict"}
    if isinstance(node, ast.Subscript) and isinstance(node.value, ast.Name):
        if node.value.id != "list":
            return False
        slice_node = node.slice
        if isinstance(slice_node, ast.Tuple):
            return all(
                isinstance(elt, ast.Name) and elt.id == "dict"
                or isinstance(elt, ast.Subscript)
                and isinstance(elt.value, ast.Name)
                and elt.value.id == "dict"
                for elt in slice_node.elts
            )
        return isinstance(slice_node, ast.Name) and slice_node.id == "dict"
    return False


def _violations(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    # Imperatively registered handlers (orders.py mutations): collect the
    # endpoint names whose add_api_route call carries a response_model.
    modelled_endpoints: set[str] = set()
    unmodelled_endpoints: set[str] = set()
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "add_api_route"
            and len(node.args) >= 2
            and isinstance(node.args[1], ast.Name)
        ):
            has_model = any(kw.arg == "response_model" for kw in node.keywords)
            target = modelled_endpoints if has_model else unmodelled_endpoints
            target.add(node.args[1].id)

    found: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        if (path.name, node.name) in _MODEL_EXEMPT:
            continue
        for decorator in node.decorator_list:
            if not (
                isinstance(decorator, ast.Call)
                and isinstance(decorator.func, ast.Attribute)
                and decorator.func.attr in _HTTP_METHODS
            ):
                continue
            keywords = {kw.arg: kw.value for kw in decorator.keywords if kw.arg}
            status = keywords.get("status_code")
            if isinstance(status, ast.Constant) and status.value == 204:
                continue  # no body by definition
            model = keywords.get("response_model")
            where = f"{path.name}:{node.lineno} {node.name} ({_route_path(decorator)})"
            if model is None:
                found.append(f"{where}: no response_model")
            elif _is_bare_model(model):
                found.append(f"{where}: bare response_model")
        if node.name in unmodelled_endpoints and node.name not in modelled_endpoints:
            found.append(
                f"{path.name}:{node.lineno} {node.name}: "
                "registered without a response_model"
            )
    return found


def test_no_bare_dict_returns_in_w4a_route_files() -> None:
    violations: list[str] = []
    for name in ROUTE_FILES:
        violations.extend(_violations(ROUTES_DIR / name))
    assert not violations, "bare-dict routes:\n" + "\n".join(violations)


def test_guard_actually_sees_routes() -> None:
    """A guard that scans nothing passes vacuously; pin a floor on coverage."""
    checked = 0
    for name in ROUTE_FILES:
        tree = ast.parse((ROUTES_DIR / name).read_text(encoding="utf-8"))
        checked += sum(
            1
            for node in ast.walk(tree)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr in _HTTP_METHODS | {"add_api_route"}
        )
    assert checked >= 40, f"guard only saw {checked} route registrations"
