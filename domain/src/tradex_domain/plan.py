"""PlanSpec: everything that defines a plan run, as one hashable value (W2A T6).

Composes existing stage types (``ScreenSpec``, ``ScannerDefinition``,
``StrategySpec``, ``RiskLimits``) rather than inventing new ones. ``spec_hash``
is the plan's identity: same plan -> same hash, whatever order the universe was
listed in or the sizing keys were written.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any

from tradex_domain.research import ScreenSpec
from tradex_domain.risk_budget import RiskLimits
from tradex_domain.serialization import Serializable, to_dict
from tradex_domain.strategy import ScannerDefinition, StrategySpec


@dataclass(frozen=True, slots=True)
class PlanSpec(Serializable):
    #: Instrument ids (``"NSE:TCS"``); canonicalised to sorted order, since a
    #: universe is a set.
    universe: tuple[str, ...]
    screen: ScreenSpec | None
    scan: ScannerDefinition | None
    strategy: StrategySpec
    risk: RiskLimits
    #: Sizer parameters by name; key order never matters to the hash.
    sizing: dict[str, Any]
    fill_model: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "universe", tuple(sorted(set(self.universe))))

    def spec_hash(self) -> str:
        canonical = json.dumps(
            to_dict(self), sort_keys=True, separators=(",", ":"), ensure_ascii=True
        )
        return hashlib.sha256(canonical.encode()).hexdigest()


__all__ = ["PlanSpec"]
