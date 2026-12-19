"""Rule-set files: one validated, content-hashed JSON document per rule set.

A file binds a :class:`RuleSet` to the symbols and timeframe it runs on. Its
identity ``ruleset:<name>@<hash>`` hashes that content (not the name, note or
source), so editing a file by hand yields a new identity that has no validation
report. Capital, drawdown and risk limits are never read from a file.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

from tradex_domain.paths import default_runtime_dir
from tradex_domain.rule_set import RuleSet, RuleSetError
from tradex_domain.universe import load_universe

_NAME = re.compile(r"[a-z0-9][a-z0-9-]{2,39}")
TIMEFRAMES = ("1m", "5m", "15m")
MAX_SYMBOLS = 10
MAX_NOTE_CHARS = 2000
_KEYS = frozenset({"name", "rule_set", "symbols", "timeframe", "note", "source", "universe"})
_REQUIRED = ("name", "rule_set", "timeframe")
_UNIVERSES = frozenset({"nifty500"})


class RuleSetFileError(ValueError):
    """A rule-set file that is malformed, unsafe or unreadable."""


@dataclass(frozen=True)
class RuleSetFile:
    name: str
    rule_set: RuleSet
    symbols: tuple[str, ...]
    timeframe: str
    note: str = ""
    source: Mapping[str, Any] | None = None
    universe: str | None = None

    @property
    def identity(self) -> str:
        body: dict[str, Any] = {
            "rule_set": self.rule_set.to_dict(),
            "symbols": list(self.symbols),
            "timeframe": self.timeframe,
        }
        if self.universe is not None:
            body["universe"] = self.universe
        canonical = json.dumps(body, sort_keys=True, separators=(",", ":"))
        return f"ruleset:{self.name}@{hashlib.sha256(canonical.encode()).hexdigest()[:12]}"

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "name": self.name,
            "rule_set": self.rule_set.to_dict(),
            "symbols": list(self.symbols),
            "timeframe": self.timeframe,
            "note": self.note,
            "source": None if self.source is None else dict(self.source),
        }
        if self.universe is not None:
            out["universe"] = self.universe
        return out


def rule_sets_dir() -> Path:
    return default_runtime_dir() / "brain" / "rule_sets"


def brain_store_path() -> Path:
    return default_runtime_dir() / "brain" / "brain.sqlite"


@lru_cache(maxsize=1)
def _universe() -> frozenset[str]:
    return frozenset(e.symbol for e in load_universe("nifty500"))


def _check_name(name: Any) -> str:
    # fullmatch, not match: "$" would let "abc\n" through.
    if not isinstance(name, str) or _NAME.fullmatch(name) is None:
        raise RuleSetFileError(f"name: expected {_NAME.pattern}, got {name!r}")
    return name


def _check_symbols(raw: Any) -> tuple[str, ...]:
    if not isinstance(raw, (list, tuple)) or not all(isinstance(s, str) for s in raw):
        raise RuleSetFileError(f"symbols: expected a list of strings, got {raw!r}")
    symbols = tuple(dict.fromkeys(s.upper() for s in raw))
    if not 1 <= len(symbols) <= MAX_SYMBOLS:
        raise RuleSetFileError(f"symbols: need 1..{MAX_SYMBOLS} distinct, got {len(symbols)}")
    unknown = [s for s in symbols if s not in _universe()]
    if unknown:
        raise RuleSetFileError(f"symbols: not in the nifty500 universe: {unknown}")
    return symbols


def _check_source(source: Any) -> None:
    """Where a rule set came from: a brain run and, optionally, one of its versions."""
    if not isinstance(source, Mapping) or not set(source) <= {"run_id", "version"}:
        raise RuleSetFileError("source: expected null or an object with run_id and version only")
    if "run_id" in source and not isinstance(source["run_id"], str):
        raise RuleSetFileError("source.run_id: expected a string")
    version = source.get("version")
    if "version" in source and (type(version) is not int):
        raise RuleSetFileError("source.version: expected an integer")


def parse_rule_set_file(data: Mapping[str, Any]) -> RuleSetFile:
    if not isinstance(data, Mapping):
        raise RuleSetFileError(f"expected an object, got {type(data).__name__}")
    unknown = set(data) - _KEYS
    if unknown:
        raise RuleSetFileError(f"unknown key(s): {sorted(unknown)}")
    missing = [k for k in _REQUIRED if k not in data]
    if missing:
        raise RuleSetFileError(f"missing key(s): {missing}")
    name = _check_name(data["name"])
    if not isinstance(data["rule_set"], Mapping):
        raise RuleSetFileError("rule_set: expected an object")
    try:
        rule_set = RuleSet.from_dict(data["rule_set"])
    except (RuleSetError, TypeError) as exc:
        raise RuleSetFileError(f"rule_set: {exc}") from exc
    universe = data.get("universe")
    if universe is not None and (not isinstance(universe, str) or universe not in _UNIVERSES):
        raise RuleSetFileError(f"universe: expected null or one of {sorted(_UNIVERSES)}, got {universe!r}")
    if universe is None:
        if "symbols" not in data:
            raise RuleSetFileError("missing key(s): ['symbols']")
        symbols = _check_symbols(data["symbols"])
    else:
        if rule_set.selector is None:
            raise RuleSetFileError("universe requires rule_set.selector to be set")
        raw_symbols = data.get("symbols", ())
        if not isinstance(raw_symbols, (list, tuple)) or len(raw_symbols) > 0:
            raise RuleSetFileError("symbols must be empty or omitted when universe is set")
        symbols = ()
    if data["timeframe"] not in TIMEFRAMES:
        raise RuleSetFileError(f"timeframe: one of {TIMEFRAMES}, got {data['timeframe']!r}")
    note = data.get("note", "")
    if not isinstance(note, str) or len(note) > MAX_NOTE_CHARS:
        raise RuleSetFileError(f"note: expected a string of at most {MAX_NOTE_CHARS} characters")
    source = data.get("source")
    if source is not None:
        _check_source(source)
    return RuleSetFile(
        name,
        rule_set,
        symbols,
        data["timeframe"],
        note,
        None if source is None else dict(source),
        universe,
    )


def save_rule_set_file(file: RuleSetFile) -> Path:
    # Re-parse so a hand-built RuleSetFile cannot bypass validation.
    file = parse_rule_set_file(file.to_dict())
    folder = rule_sets_dir()
    path = folder / f"{file.name}.json"
    folder.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=folder, prefix=f".{file.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(file.to_dict(), fh, indent=2, sort_keys=True)
        try:
            # os.link is an atomic no-clobber create: two processes racing the
            # same name cannot both win, where exists()-then-replace could.
            os.link(tmp, path)
        except FileExistsError:
            raise RuleSetFileError(f"rule set {file.name!r} already exists") from None
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    Path(tmp).unlink(missing_ok=True)
    return path


def _load_path(path: Path, name: str) -> RuleSetFile:
    try:
        file = parse_rule_set_file(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError) as exc:  # RuleSetFileError and JSONDecodeError are ValueErrors
        raise RuleSetFileError(f"{path.name}: {exc}") from exc
    if file.name != name:
        raise RuleSetFileError(f"{path.name}: stored name {file.name!r} differs from the file name")
    return file


def load_rule_set_file(name: str) -> RuleSetFile:
    return _load_path(rule_sets_dir() / f"{_check_name(name)}.json", name)


def list_rule_set_files() -> list[RuleSetFile]:
    return [_load_path(p, p.stem) for p in sorted(rule_sets_dir().glob("*.json"))]


__all__ = [
    "RuleSetFile",
    "RuleSetFileError",
    "brain_store_path",
    "list_rule_set_files",
    "load_rule_set_file",
    "parse_rule_set_file",
    "rule_sets_dir",
    "save_rule_set_file",
]
