# Strategy / Scanner Pipeline Contract

## Purpose

Define the stable, read-only contract for strategy specs and scanner definitions/results. This contract is additive and validated at boundaries; it does not add execution side effects.

## Strategy Spec Contract (`StrategySpec`)

Validated by `tradex_strategy.core.spec_validator.validate_strategy_spec`.

Inputs / declarations:
- `id`, `version`, `scope`
- `timeframes`: tuple of supported `Timeframe` values; empty is valid for quote-driven strategies.
- `warmup_bars`: non-negative; must be positive when indicators are declared.
- `required_indicators`: must exist in analytics indicator registry.
- `required_features`: fail closed until a feature registry exists.
- `subscriptions`: event type names from `{Candle, Quote, Depth, Fill}`.

Invalid specs are rejected with explicit problems. Boot/startup validation treats bad declared specs as startup errors.

## Scanner Definition Contract (`ScannerDefinition`)

Validated by `tradex_strategy.core.spec_validator.validate_scanner_definition`.

Input fields:
- `universe: list[Instrument]` - instruments to evaluate.
- `conditions: list[Condition]` - condition predicates over indicator/price fields.
- `rank_by: str` - output ranking key; default `"score"`, must be non-empty.
- `limit: int` - max results requested by callers using `top()`; must be positive.
- `timeframe: Timeframe` - bar timeframe evaluated; default `Timeframe.D1`.
- `mode: str` - pipeline mode label carried through outputs; default `"scan"`.

Condition contract (`Condition`):
- `name`: non-empty indicator/field name (e.g. `close`, `rsi`).
- `params`: indicator params dict.
- `operator`: one of `>`, `>=`, `<`, `<=`, `==`, `!=`.
- `threshold`: numeric (`int|float`, not bool), required for comparisons.

Invalid scanner definitions are rejected by `ScannerEngine.run()` with `ValueError`.

## Scanner Result Contract (`ScannerResult`)

`ScannerEngine.run()` returns `list[ScannerResult]` sorted by descending score then instrument symbol, with `rank` assigned 1-based.

Stable fields:
- `instrument: Instrument`
- `score: float` - fraction of matched conditions, or `1.0` for no-condition scans.
- `matched_conditions: list[str]`
- `indicator_values: dict[str, float]` - only warmed/known values; unwarmed indicators are omitted.
- `rank: int`
- `metadata: dict[str, Any]`

Required metadata keys on every result:
- `as_of`: deterministic ISO-8601 timestamp derived from evaluated data window (`last candle timestamp`), or `null` when no candles were available. **Never wall-clock.**
- `source`: `"scanner_engine"`.
- `correlation_id`: request correlation id passed to `run(..., correlation_id=...)`, or `null`.
- `mode`: scanner definition mode label.

Existing portfolio annotations are preserved in metadata when portfolio context is set:
- `held_quantity`
- `in_portfolio`

## Execution / Side-Effect Guarantee

Scanner evaluation is read-only. It may read market history/buffers and compute indicators, but it must not submit orders, mutate portfolio state, or trigger execution commands. Tests enforce absence of execution surfaces and portfolio immutability.

## Determinism / Traceability

- `as_of` is data-derived for deterministic replay/audit.
- `correlation_id` is request-scoped trace metadata; cache hits return the same data with the caller's correlation id stamped.
- Cache invalidation is driven by scan inputs/data version/portfolio content as implemented in `ScannerEngine`; request correlation id is not part of the data cache key.

## Validation Entry Points

```python
from tradex_strategy.core.spec_validator import (
    validate_strategy_spec,
    validate_scanner_definition,
)

problems = validate_strategy_spec(spec)
problems = validate_scanner_definition(definition)
```

`ScannerEngine.run(definition, correlation_id=...)` validates definitions before evaluation.
