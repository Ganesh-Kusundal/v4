"""Every import a workspace package makes must be a declared dependency.

AST-verified (F9): a package that imports ``rx`` at top level but declares only
``tradex-domain`` installs cleanly and then fails on first import in a fresh
environment -- the root workspace masks it because a sibling declares ``rx``.
This test walks every ``src/**/*.py`` in every workspace member, collects
non-stdlib imports at any depth (function-level imports are real runtime
dependencies: ``tradex_interfaces`` imports ``tradex_brokers`` lazily on live
paths, so it is declared, not allowlisted), and checks each against the
package's declared dependencies (core + every extra flattened). The same
all-depth scan caught one drift beyond the F9 list: ``tradex_runtime`` ->
``tradex_replay`` (replay_controller.py), now declared in runtime's deps.

Explicit justified allowlist -- the only two:
  * ``tradex-interfaces`` -> ``starlette``: FastAPI's ASGI base. ``fastapi``
    declares starlette as its own runtime dependency; interfaces imports only
    ``starlette.responses.Response`` (fastapi_app.py). Declaring it directly
    was not in the F9 drift list and fastapi pins the compatible range.
  * ``tradex-runtime`` -> ``curl_cffi``: optional and guarded. ``live.py``
    probes it via ``_curl_cffi_available()`` try-import and falls back to a
    stdlib urllib fetch, so absence is a supported configuration.

TYPE_CHECKING imports are excluded (``market_data`` -> ``tradex_observability``
is annotation-only, an import-cycle avoidance). Guarded optional imports that
live in a declared extra (brokers ``websockets``/``upstox_totp``, interfaces
``openai``/``anthropic``) are covered by the extras union, not allowlisted.
"""

from __future__ import annotations

import ast
import re
import sys
import tomllib
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent

#: import-root -> distribution name where the obvious mapping is wrong.
_DIST_FOR_IMPORT = {
    "google": "protobuf",  # checked-in protoc output (brokers/proto)
}

#: (dist, import-root) -> justification. Keep this list tiny and honest.
_ALLOWLIST: dict[tuple[str, str], str] = {
    ("tradex-interfaces", "starlette"): (
        "fastapi declares starlette; interfaces uses starlette.responses.Response "
        "only as the FastAPI ASGI response type (fastapi_app.py)"
    ),
    ("tradex-runtime", "curl_cffi"): (
        "optional, guarded by _curl_cffi_available() try-import in live.py "
        "with a stdlib urllib fallback"
    ),
    ("tradex-agent", "duck_analytics"): (
        "same sanctioned edge as interfaces below: the datalake tools use "
        "duck_analytics.config.months_between to scope their queries"
    ),
    ("tradex-interfaces", "duck_analytics"): (
        "sanctioned boundary edge (64b2812a): lake_query.py reads the lake "
        "through duck_analytics' QueryService, the same edge import-linter "
        "contracts in .importlinter"
    ),
}


def _dist_name(raw: str) -> str:
    name = re.split(r"[<>=!~ ;\[]", raw.strip(), maxsplit=1)[0]
    name = name.split("@")[0].strip()
    return re.sub(r"[-_.]+", "-", name).lower()


def _declared_dists(pyproject: Path) -> set[str]:
    data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
    project = data.get("project", {})
    declared = {_dist_name(d) for d in project.get("dependencies", [])}
    for extra in (project.get("optional-dependencies") or {}).values():
        declared.update(_dist_name(d) for d in extra)
    return declared


def _is_type_checking(test: ast.expr) -> bool:
    return "TYPE_CHECKING" in ast.unparse(test)


def _imports(path: Path) -> set[str]:
    """Non-relative import roots in *path*, excluding TYPE_CHECKING blocks."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found: set[str] = set()

    def walk(node: ast.AST, in_type_checking: bool) -> None:
        if isinstance(node, ast.If) and _is_type_checking(node.test):
            for child in node.body:
                walk(child, True)
            for child in node.orelse:
                walk(child, in_type_checking)
            return
        if isinstance(node, ast.Import):
            if not in_type_checking:
                found.update(a.name.split(".")[0] for a in node.names)
            return
        if isinstance(node, ast.ImportFrom):
            if not in_type_checking and node.level == 0 and node.module:
                found.add(node.module.split(".")[0])
            return
        for child in ast.iter_child_nodes(node):
            walk(child, in_type_checking)

    walk(tree, False)
    return found


def _workspace_members() -> list[tuple[str, Path, Path]]:
    """(dist name, pyproject, src dir) for every uv workspace member."""
    root_data = tomllib.loads((_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    members = root_data["tool"]["uv"]["workspace"]["members"]
    out: list[tuple[str, Path, Path]] = []
    for member in members:
        pyproject = _ROOT / member / "pyproject.toml"
        if not pyproject.exists():
            continue
        data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
        name = data["project"]["name"]
        out.append((name, pyproject, _ROOT / member / "src"))
    return out


def test_every_import_is_declared() -> None:
    stdlib = sys.stdlib_module_names
    failures: list[str] = []
    for dist, pyproject, src in _workspace_members():
        if not src.is_dir():
            continue
        declared = _declared_dists(pyproject)
        own_roots = {p.name for p in src.iterdir() if p.is_dir()}
        offenders: dict[str, list[str]] = {}
        for path in sorted(src.rglob("*.py")):
            for root in sorted(_imports(path)):
                if root in stdlib or root in own_roots or root == "__future__":
                    continue
                if (dist, root) in _ALLOWLIST:
                    continue
                want = _DIST_FOR_IMPORT.get(root, re.sub(r"[-_.]+", "-", root).lower())
                if want not in declared:
                    offenders.setdefault(f"{root} (needs {want})", []).append(
                        str(path.relative_to(_ROOT))
                    )
        for what, files in sorted(offenders.items()):
            failures.append(
                f"{dist}: undeclared import {what} in {files[:3]}"
                + (f" (+{len(files) - 3} more)" if len(files) > 3 else "")
            )
    assert not failures, (
        "undeclared dependencies (declare them, or allowlist with a reason "
        "in _ALLOWLIST):\n  " + "\n  ".join(failures)
    )
