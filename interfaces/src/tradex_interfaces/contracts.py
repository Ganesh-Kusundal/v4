"""Typed wire DTOs for the TradeX v4 HTTP API (spec 0003 tranche 1).

Pure data shapes — Pydantic models with ``extra="forbid"`` so unknown keys
are rejected at the boundary. No business logic; route handlers map these
onto the domain/application layer.

The chart data plane's bodies are the deliberate exception on the ``extra``
axis: those endpoints predate this module and read their bodies with
``.get``, so they have always *tolerated* unknown keys. Tightening them would
silently break the openalgo-charts frontend, so they opt into
``extra="ignore"`` individually and say so in their docstrings — a documented
wire-compat choice, not a default.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Annotated, Any, Literal, Self

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, model_validator
from tradex_domain.constants import API_SCHEMA_VERSION


def _to_decimal(value: Any) -> Any:
    """Coerce a wire money value to ``Decimal``, or raise ``ValueError``.

    ``Decimal(str(value))`` raises ``decimal.InvalidOperation`` for anything
    that is not decimal-shaped (a mapping, a list, ``True``, ``"abc"``), and
    ``InvalidOperation`` is an ``ArithmeticError``, *not* a ``ValueError`` —
    so the route's ``except ValueError`` never saw it and the request
    answered 500 instead of 422. Raising ``ValueError`` here converts the
    failure at the boundary, where Pydantic turns it into a 422
    ``validation_error`` envelope before any handler runs.
    """
    if value is None:
        return None
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"expected a decimal number, got {value!r}") from exc


#: Required money field (quantity, price, ...). ``None`` is rejected by the
#: ``Decimal`` type even though the validator lets it through.
_Money = Annotated[Decimal, BeforeValidator(_to_decimal)]

#: Optional money field (``price``, ``trigger_price``, protective legs).
_MoneyOpt = Annotated[Decimal | None, BeforeValidator(_to_decimal)]

#: Task 13 input bounds. The bars cap mirrors the chart history endpoint's
#: own ``limit le=20000`` and the indicator-compute read cap, so a client
#: can post back any window the history endpoint could have served it —
#: and nothing larger. The subscribe caps bound per-connection state a
#: single message can demand (aggregators, wanted sets); 500 instruments
#: matches the gateway's existing ``QuotesRequest`` precedent.
MAX_SERIES_BARS = 20_000
MAX_SUBSCRIBE_INSTRUMENTS = 500
MAX_SUBSCRIBE_BARS = 64


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")






class ApiErrorDetail(BaseModel):
    """One error object inside the ``{error: {...}}`` envelope (W4A T4 prep).

    Prepared here so the schema snapshot describes the target shape
    ``{error: {code, message, correlation_id}}``; INT applies it in
    ``fastapi_app``'s handlers at the 4a merge (W4A does not edit that file).
    ``code`` stays free-form here — the closed machine-readable set is
    ``tradex_interfaces.models.ErrorCode``. ``correlation_id`` is optional so
    handlers predating its minting still validate.
    """

    code: str
    message: str
    correlation_id: str | None = None


class ApiErrorResponse(BaseModel):
    """The one error envelope every route answers with (INT T4 at merge)."""

    error: ApiErrorDetail


class VersionedResponse(BaseModel):
    """Base for every top-level response: carries the wire-contract version.

    A client reads ``schema_version`` to detect a breaking shape change rather
    than discovering it as a missing key at runtime. Bump ``API_SCHEMA_VERSION``
    (major) on a breaking change; additive fields stay on the same major.
    """

    schema_version: str = API_SCHEMA_VERSION


class PlaceOrderRequest(_Strict):
    instrument_id: str | None = None
    exchange: str | None = None
    symbol: str | None = None
    side: str
    order_type: str = "MARKET"
    quantity: _Money
    price: _MoneyOpt = None
    trigger_price: _MoneyOpt = None
    time_in_force: str | None = None
    product: str | None = None


class BracketOrderRequestDto(PlaceOrderRequest):
    stop_loss_price: _MoneyOpt = None
    target_price: _MoneyOpt = None
    trailing_jump: _MoneyOpt = None


class OrderUpdateRequest(_Strict):
    instrument_id: str | None = None
    exchange: str | None = None
    symbol: str | None = None
    side: str | None = None
    order_type: str | None = None
    quantity: _MoneyOpt = None
    price: _MoneyOpt = None
    trigger_price: _MoneyOpt = None
    time_in_force: str | None = None
    product: str | None = None
    stop_loss_price: _MoneyOpt = None
    target_price: _MoneyOpt = None
    trailing_jump: _MoneyOpt = None


class BacktestRequest(_Strict):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    exchange: str = "NSE"
    symbol: str
    interval: str = "D"
    from_utc: int | None = Field(default=None, alias="from")
    to_utc: int | None = Field(default=None, alias="to")
    strategy: str = "sma_cross"
    params: dict[str, Any] | None = None
    initial_capital: _MoneyOpt = None
    fees: Any = None  # accepted for backward compat, ignored (costs are always on)


class ScannerRunRequest(_Strict):
    id: str
    window_days: int = 30
    #: The instant the scan is made at — the decision clock (T07).  An
    #: ISO 8601 string, aware (``2026-09-30T15:30:00+05:30``) or naive
    #: (``2026-09-30T15:30:00``, read as IST wall clock, the platform's
    #: own timestamp convention).  It is optional here so a malformed
    #: value is a route-level 422 with a readable message rather than a
    #: pydantic type error, and required in practice: a scan with no
    #: clock has no "as of" to report.
    as_of: str | None = None


# Defined beside the engine builder that reads it (the agent package cannot
# import this layer); this name stays the one the routes use.
from tradex_agent.schemas import BacktestConfig as BacktestConfig  # noqa: E402


class BacktestResponse(VersionedResponse):
    model_config = ConfigDict(extra="forbid")

    metrics: Any = None
    equity_curve: list[Any] = []
    trades: list[Any] = []


# ---------------------------------------------------------------------------
# Chart data plane request bodies (spec 0003 tranche 1)
#
# ``extra="ignore"``: these three handlers have always read their bodies with
# ``.get`` and ignored anything they did not name, so unknown keys were — and
# must remain — tolerated. Every field below is one the old code actually
# read, with the same default it used.
# ---------------------------------------------------------------------------


class IndicatorComputeRequest(BaseModel):
    """POST /api/charts/indicators/compute — ``{exchange, symbol, interval,
    from?, to?, id, params?}``.

    ``id`` stays required because the old handler answered 422 without it;
    ``interval`` defaults to ``"5m"`` and ``exchange`` to ``"NSE"`` exactly as
    the ``.get(key, default)`` reads did.
    """

    model_config = ConfigDict(extra="ignore")

    id: str
    exchange: str = "NSE"
    symbol: str = ""
    interval: str = "5m"
    from_utc: int | None = Field(default=None, alias="from")
    to_utc: int | None = Field(default=None, alias="to")
    params: dict[str, Any] | None = None


class SeriesComputeRequest(BaseModel):
    """POST /api/charts/transforms/{id} and /profiles/{id} —
    ``{id?, params?, bars: [{time, open, high, low, close, volume}]}``.

    ``bars`` is required (the old ``body.get("bars") or []`` rejected a
    missing one with 422 too); the handler keeps its own non-empty check so
    the endpoint-specific message survives. An ``id`` key in the body is
    ignored — the path parameter is the one that dispatches, as before.
    """

    model_config = ConfigDict(extra="ignore")

    bars: list[dict[str, Any]] = Field(max_length=MAX_SERIES_BARS)
    params: dict[str, Any] | None = None


class SeasonalityRequest(BaseModel):
    """POST /api/charts/seasonality — ``{exchange, symbol, interval, from?,
    to?, params?}``; the query-string ``startYear``/``cutoffPercent``/...
    overrides ride the route's own Query parameters."""

    model_config = ConfigDict(extra="ignore")

    exchange: str = "NSE"
    symbol: str = ""
    interval: str = "D"
    from_utc: int | None = Field(default=None, alias="from")
    to_utc: int | None = Field(default=None, alias="to")
    params: dict[str, Any] | None = None


# ---------------------------------------------------------------------------
# Chart data plane response envelopes
#
# The envelope (top-level keys) is the contract; row/leaf payloads are
# carried as ``dict[str, Any]`` because they are shaped by the frontend and
# by the domain objects the route maps, not by this module. Each model is
# ``extra="forbid"`` so a key appearing or disappearing in a handler is a
# failure here rather than a silent wire change.
# ---------------------------------------------------------------------------




class HistoryResponse(VersionedResponse):
    model_config = ConfigDict(extra="forbid")

    symbol: str
    exchange: str
    interval: str
    source: str
    timeframe_resampled: str
    last_closed_time: int | None
    bars: list[dict[str, Any]]


class IndicatorCatalogueResponse(VersionedResponse):
    model_config = ConfigDict(extra="forbid")

    indicators: list[dict[str, Any]]


class IndicatorComputeResponse(VersionedResponse):
    model_config = ConfigDict(extra="forbid")

    id: str
    points: list[dict[str, Any]]
    meta: dict[str, Any]


class SeriesTransformResponse(VersionedResponse):
    model_config = ConfigDict(extra="forbid")

    id: str
    bars: list[dict[str, Any]]


class ProfileResponse(VersionedResponse):
    model_config = ConfigDict(extra="forbid")

    id: str
    result: Any


class SeasonalityResponse(VersionedResponse):
    model_config = ConfigDict(extra="forbid")

    table: dict[str, Any]
    meta: dict[str, Any]






class StrategiesResponse(VersionedResponse):
    model_config = ConfigDict(extra="forbid")

    strategies: list[dict[str, Any]]
    scanners: list[dict[str, Any]]
    backtestable: list[dict[str, Any]]


class SafetyWireResponse(VersionedResponse):
    """``/api/charts/safety`` — the six keys ``SafetyReport.to_wire`` emits."""

    model_config = ConfigDict(extra="forbid")

    feed: dict[str, Any]
    unknown_orders: list[dict[str, Any]]
    reconciliation: dict[str, Any]
    strategies: list[dict[str, Any]]
    boot_refused: bool
    reconciliation_checked: bool


class ScannerRunResponse(VersionedResponse):
    model_config = ConfigDict(extra="forbid")

    scanner: str
    window_days: int
    #: Per-instrument read outcome of the scan that produced ``results``:
    #: ``instruments``/``with_data``/``without_data``/``reads_failed`` counts
    #: plus ``symbols_without_data``/``symbols_read_failed`` previews.  It is
    #: what separates "nothing matched" (an answer about the market) from
    #: "most of the universe could not be read" (an answer about this
    #: process's dependency); see ``ScannerEngine.scan_coverage``.
    coverage: dict[str, Any] = Field(default_factory=dict)
    results: list[dict[str, Any]]


class WorkspaceSummary(VersionedResponse):
    model_config = ConfigDict(extra="forbid")

    layout_id: str
    revision: int
    updated_at: str


class WorkspaceDetail(WorkspaceSummary):
    data: Any = None


class WorkspacePutResponse(VersionedResponse):
    model_config = ConfigDict(extra="forbid")

    layout_id: str
    revision: int
    #: ``None`` only if the row vanished between the put and its re-read; the
    #: route has always been able to answer that, so the model admits it.
    updated_at: str | None = None






class RestrictionsResponse(VersionedResponse):
    """``GET /api/intraday/restrictions/{exchange}:{symbol}`` — restriction
    facts for one instrument. Unknown fields are ``null``, never invented:
    the BFF gate treats circuit/trade-to-trade unknowns as fail-closed."""

    model_config = ConfigDict(extra="forbid")

    symbol: str
    exchange: str
    series: str | None = None
    isT2T: str
    freeFloatPct: float | None = None
    circuitBandPct: float | None = None
    exDates: list[str] = Field(default_factory=list)
    tickSize: float | None = None
    lotSize: float | None = None
    source: str


# ---------------------------------------------------------------------------
# Lake data-plane response envelopes (/api/lake/*)
#
# The envelope is the contract; the per-endpoint payload (``rows``, ``bars``,
# ``metrics`` ...) is shaped by the SQL/services behind ``lake_query`` and
# carried as ``Any``/``list[dict[str, Any]]``. ``extra="allow"`` because the
# simulator spreads a large result dict over its envelope. Failure payloads
# (``{"ok": false, ...}``) never validate through these models — the routes
# answer them with a ``JSONResponse`` carrying the failure status — so every
# field declared here is present on every success payload, which keeps the
# golden-parity bodies byte-identical.
# ---------------------------------------------------------------------------


class _LakeEnvelope(BaseModel):
    # ``error``/``detail`` are deliberately NOT declared: they appear only on
    # failure payloads, which the routes answer with a JSONResponse that
    # bypasses this model — declaring them would serialize ``null`` onto
    # every success body and break the golden-parity payloads.
    model_config = ConfigDict(extra="allow")

    ok: bool | None = None
    source: str | None = None


class LakeQueryResponse(_LakeEnvelope):
    """``POST /api/lake/query`` success envelope."""

    ok: bool
    source: str
    columns: list[str]
    rows: Any
    row_count: int
    truncated: bool
    point_in_time_safe: bool


class LakeSchemaResponse(_LakeEnvelope):
    """``GET /api/lake/schema`` success envelope."""

    view: str
    columns: list[dict[str, str]]
    timestamp_timezone: str = ""


class LakeSymbolsResponse(_LakeEnvelope):
    """``GET /api/lake/symbols`` success envelope."""

    symbols: list[str]
    count: int


class LakeDateRangeResponse(_LakeEnvelope):
    """``GET /api/lake/date-range/{symbol}`` success envelope."""

    symbol: str
    start: str
    end: str


class LakeBreadthResponse(_LakeEnvelope):
    """``POST /api/lake/breadth`` success envelope."""

    ok: bool
    source: str
    dma: int
    universe_count: int
    data_max_date: Any
    latest_breadth_date: Any
    expected_last_closed_date: str | None
    has_gap: bool
    rows: list[dict[str, Any]]


class LakeMomentumResponse(_LakeEnvelope):
    """``POST /api/lake/momentum`` success envelope."""

    ok: bool
    source: str
    direction: str
    lookback_days: int
    universe_count: int
    evaluated_symbols: int
    stale_symbols_count: int
    min_symbol_last_date: str | None
    data_max_date: str | None
    expected_last_closed_date: str | None
    has_gap: bool
    rows: list[dict[str, Any]]


class LakeIntradayScreenerRow(BaseModel):
    """One screened stock."""

    model_config = ConfigDict(extra="allow")

    symbol: str
    last_date: str | None = None
    last_open: float | None = None
    last_close: float | None = None
    prev_close: float | None = None
    day_change_pct: float | None = None
    gap_pct: float | None = None
    change_basis: Literal["official", "last_bar"] | None = None
    avg_daily_volume: int | None = None
    latest_volume: int | None = None
    volume_ratio: float | None = None
    atr14: float | None = None
    atr_pct: float | None = None
    pace_ratio: float | None = None
    pace_method: Literal["same-minutes-avg"] | None = None
    high_52w: float | None = None
    low_52w: float | None = None
    near_52w_extreme: bool | None = None


class LakeIntradayScreenerResponse(_LakeEnvelope):
    """``POST /api/lake/intraday-screener`` success envelope."""

    ok: bool
    source: str
    universe_count: int
    evaluated_symbols: int
    advances: int
    declines: int
    above_sma20_count: int
    pct_above_sma20: float
    lagging_symbols_count: int
    data_max_date: Any
    expected_last_closed_date: str | None
    has_gap: bool
    rows: list[LakeIntradayScreenerRow]


class LakeRunIntradayScreenerResponse(_LakeEnvelope):
    """``POST /api/lake/intraday-screener/run`` success envelope."""

    ok: bool
    source: str
    as_of_date: str | None
    scan_time: str
    direction: str
    universe_count: int
    data_max_date: Any
    expected_last_closed_date: str | None
    has_gap: bool
    coverage: dict[str, Any]
    rows: list[dict[str, Any]]


class LakeBacktestIntradayScreenerResponse(_LakeEnvelope):
    """``POST /api/lake/intraday-screener/backtest`` success envelope."""

    ok: bool
    source: str
    universe_count: int
    period: dict[str, Any]
    rules: dict[str, Any]
    metrics: dict[str, Any]
    best_trade: dict[str, Any] | None
    worst_trade: dict[str, Any] | None
    equity_curve: list[dict[str, Any]]
    sample_trades: list[dict[str, Any]]
    data_max_date: Any
    expected_last_closed_date: str | None
    has_gap: bool




class LakeGapSyncResponse(_LakeEnvelope):
    """``POST /api/lake/gap-sync`` — two success shapes share one route: the
    synchronous converge report (dry-run/wait) and the job-start receipt.
    Both shapes' fields are optional here and the route answers with
    ``response_model_exclude_none=True``, so absent fields stay absent."""

    started: bool | None = None
    already_running: bool | None = None
    gap_sync_status: dict[str, Any] | None = None
    dry_run: bool | None = None
    broker: str | None = None
    existing_symbols_checked: int | None = None
    gapped_symbols_count: int | None = None
    gapped_symbols_sample: list[str] | None = None
    window_start: str | None = None
    window_end: str | None = None
    resolved_symbols: int | None = None
    renamed_count: int | None = None
    quarantined_count: int | None = None
    requested: int | None = None
    fetched: int | None = None
    written: int | None = None
    converged: bool | None = None
    skipped_count: int | None = None
    failed_count: int | None = None
    elapsed_s: float | None = None
    synced_symbols: int | None = None


class LakeGapSyncStatusResponse(BaseModel):
    """``GET /api/lake/gap-sync/status`` — the in-process job snapshot."""

    gap_sync_status: dict[str, Any]


class LakeSimulateResponse(_LakeEnvelope):
    """``POST /api/lake/simulate`` success envelope; ``simulate()`` spreads
    its metric/trade payload over these keys (``extra="allow"``)."""

    params: dict[str, Any]
    source: str
    via: str


class LakeSimulatePortfolioResponse(_LakeEnvelope):
    """``POST /api/lake/simulate-portfolio`` success envelope."""

    codes: list[str]
    days: int
    fast_ma: int
    slow_ma: int
    source_by_symbol: dict[str, Any]
    via: str


class LakeCorrelationResponse(_LakeEnvelope):
    """``POST /api/lake/correlation`` success envelope."""

    correlation: dict[str, Any]
    regime: Any
    errors: dict[str, Any]
    coverage: dict[str, Any]
    via: str


# ---------------------------------------------------------------------------
# Market data request/response DTOs
#
# These models type the wire contract for /quotes, /search, /history,
# /option-chain, and /future-chain endpoints. They follow the same pattern
# as the rest of this module: strict validation with ``extra="forbid"``.
# ---------------------------------------------------------------------------


class QuoteResponse(VersionedResponse):
    """Real-time quote envelope."""

    model_config = ConfigDict(extra="ignore")

    instrument_id: str | None = None
    symbol: str | None = None
    exchange: str | None = None
    last_price: float | None = None
    bid: float | None = None
    ask: float | None = None
    volume: float | None = None
    timestamp: str | None = None


class SearchResultItem(BaseModel):
    """Single search result row."""

    model_config = ConfigDict(extra="forbid")

    instrument_id: str
    symbol: str
    exchange: str
    asset_class: str


SearchResponse = list[SearchResultItem]


class HistoryBar(BaseModel):
    """Single OHLCV bar."""

    model_config = ConfigDict(extra="forbid")

    timestamp: str
    open: float
    high: float
    low: float
    close: float
    volume: float


class OptionChainResponse(VersionedResponse):
    """Option chain envelope — payload shape varies by broker/exchange."""

    model_config = ConfigDict(extra="ignore")

    underlying: str | None = None
    live: bool = False
    expiry: str | None = None
    expiries: list[dict[str, Any]] | None = None
    strikes: list[dict[str, Any]] | None = None
    enriched: bool = False


class FutureContract(BaseModel):
    """Single future contract row."""

    model_config = ConfigDict(extra="forbid")

    instrument: str
    symbol: str
    expiry: str | None = None


class FutureChainResponse(VersionedResponse):
    """Future chain envelope."""

    model_config = ConfigDict(extra="forbid")

    underlying: str
    futures: list[FutureContract]


# ---------------------------------------------------------------------------
# Desk routes (W4A T7): thin delegations to tradex_application.desk (W4B).
# Candidate/MarketEvidence bodies mirror the desk() dataclasses field-for-field.
# ---------------------------------------------------------------------------


class DeskProposeRequest(_Strict):
    candidate_id: str


class DeskCancelRequest(_Strict):
    idempotency_key: str


class CandidateBody(_Strict):
    symbol: str
    planned_entry: float
    planned_stop_loss: float
    planned_quantity: int
    total_capital: float = 0.0
    max_risk_pct: float = 1.0
    planned_target: float | None = None
    side: str = "LONG"
    product_mode: str = "MIS"
    tick_size: float = 0.05
    key_levels_note: str = ""
    chasing_confirmed: bool = False
    is_circuit_prone: bool | None = None
    is_t2t: bool | None = None
    is_low_free_float: bool | None = None
    corporate_action_verified: bool = False
    catalyst_type: str = "None"
    is_fresh_news: bool = False
    vwap_status: str = ""
    orb_breakout_with_volume: bool = False
    relative_strength_vs_nifty: str = ""


class MarketViewBody(_Strict):
    price: float
    day_change_pct: float
    avg_daily_volume: float
    bid_price: float
    ask_price: float
    atr14: float
    atr_timeframe: str = "Daily"
    beta: float | None = None
    book_observed: bool | None = None
    bid_depth_qty: float | None = None


class DeskEvaluateRequest(_Strict):
    candidate: CandidateBody
    market: MarketViewBody


class GateResultResponse(VersionedResponse):
    model_config = ConfigDict(extra="forbid")

    liquidity_passed: bool
    volatility_passed: bool
    restrictions_passed: bool
    catalyst_passed: bool
    technical_passed: bool
    spread: float
    atr_pct_of_price: float
    passed_count: int
    auto_rejected: bool
    auto_reject_reasons: list[str]
    warnings: list[str]
    all_passed: bool
    fee_schedule: str = "unverified"


class ProposalResponse(VersionedResponse):
    model_config = ConfigDict(extra="forbid")

    proposal_id: str
    candidate_id: str | None = None
    state: str
    expires_at: str
    order_id: str | None = None
    fee_schedule: str = "unverified"


class DeskConfirmResponse(VersionedResponse):
    model_config = ConfigDict(extra="forbid")

    order_id: str
    status: str


class DeskCancelResponse(VersionedResponse):
    model_config = ConfigDict(extra="forbid")

    order_id: str
    status: str


class DeskWorkspaceResponse(VersionedResponse):
    """Hydrated desk workspace (state + re-evaluated candidates)."""

    model_config = ConfigDict(extra="allow")

    passing_count: int | None = None
    watchlist_count: int | None = None
    is_no_trade_day: bool | None = None
    sectors: list[dict[str, Any]] = Field(default_factory=list)
    candidates: list[dict[str, Any]] = Field(default_factory=list)
    revision: int = 0
    no_trade_banner: bool = False
    trading_day: dict[str, Any] | None = None
    news_events: list[Any] = Field(default_factory=list)
    journal_entries: list[dict[str, Any]] = Field(default_factory=list)
    archived_days: list[dict[str, Any]] = Field(default_factory=list)
    revenge_cooldown_active: bool = False
    last_loss_symbol: str | None = None
    guardrails: list[dict[str, Any]] = Field(default_factory=list)
    journal_analytics: dict[str, Any] | None = None
    import_errors: dict[str, list[str]] = Field(default_factory=dict)


class DeskImportRequest(_Strict):
    symbols: list[str] = Field(min_length=1, max_length=30)
    source: str = Field(
        min_length=1
    )  # "Top Gainers" | "Top Losers" | "Volume Shockers" | "Manual" | ...
    sector: str | None = None
    catalyst_type: str | None = None  # one of CATALYST_TYPES
    catalyst_description: str | None = None
    orb_minutes: Literal[15, 30] = 15


class DeskRefreshRequest(_Strict):
    ids: list[str] | None = None  # None = every stored candidate


class DeskStatePutRequest(_Strict):
    revision: int
    state: dict[str, Any]


class HeatmapSyncRequest(_Strict):
    sectors: list[dict[str, Any]] = Field(default_factory=list)
    as_of: str | None = None


class SelectionLogEntry(BaseModel):
    model_config = ConfigDict(extra="forbid")

    at: str
    symbol: str
    was: str | None = None
    now: str | None = None


class SelectionLogResponse(VersionedResponse):
    """One trading day's changes to the desk's selection, oldest first."""

    model_config = ConfigDict(extra="forbid")

    day: str
    entries: list[SelectionLogEntry] = Field(default_factory=list)


class HeatmapSyncResponse(VersionedResponse):
    model_config = ConfigDict(extra="forbid")

    as_of: str | None = None
    sectors: list[dict[str, Any]] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Options routes (W4A T7): thin delegations to tradex_analytics.options (W4C).
# Response envelopes declare the maths functions' top-level keys and allow
# extras so additive analytics fields never break the wire.
# ---------------------------------------------------------------------------


class _OptionsParams(_Strict):
    entry_spot: float
    expiry_days: float
    risk_free_rate: float
    volatility: float
    multiplier: float
    commission_rate: float
    dividend_yield: float = 0.0
    underlying_qty: float = 0.0
    spot_min: float | None = None
    spot_max: float | None = None
    spot_points: int = 121
    scenario_iv_values: list[float] | None = None
    expiry_spot_values: list[float] | None = None
    alternatives: list[dict[str, Any]] | None = None


class OptionsPayoffRequest(_OptionsParams):
    legs: list[dict[str, Any]]
    #: The UI's name for the primary strategy; display only, not computed on.
    label: str | None = None


class OptionsCompareRequest(_OptionsParams):
    strategies: list[dict[str, Any]]
    baseline_index: int = 0


class OptionsPayoffResponse(VersionedResponse):
    model_config = ConfigDict(extra="allow")

    status: str | None = None
    inputs: dict[str, Any] | None = None
    summary: dict[str, Any] | None = None
    greeks: dict[str, Any] | None = None
    expiry_scenarios: Any = None
    expiry_curve: dict[str, Any] | None = None
    scenario_grid: dict[str, Any] | None = None
    alternatives: Any = None
    comparisons: Any = None
    limitations: list[str] | None = None


class OptionsCompareResponse(VersionedResponse):
    model_config = ConfigDict(extra="allow")

    status: str | None = None
    comparison: dict[str, Any] | None = None
    strategies: list[dict[str, Any]] | None = None
    expiry_curve: dict[str, Any] | None = None
    scenario_grid: dict[str, Any] | None = None
    limitations: list[str] | None = None


class VolSurfaceRequest(_Strict):
    observations: list[dict[str, float]]
    spot: float
    strikes: list[float] | None = None
    expiries: list[float] | None = None


class VolSurfaceResponse(VersionedResponse):
    model_config = ConfigDict(extra="allow")

    strikes: list[float] | None = None
    expiries: list[float] | None = None
    interpolation: dict[str, Any] | None = None
    points: list[dict[str, Any]] | None = None


class VolSurfaceDiagnosticsRequest(_Strict):
    observations: list[dict[str, float]]
    spot: float
    risk_free_rate: float
    dividend_yield: float


class VolSurfaceDiagnosticsResponse(VersionedResponse):
    model_config = ConfigDict(extra="allow")

    basis: str | None = None
    scope: str | None = None
    parameters: dict[str, Any] | None = None
    checked: dict[str, Any] | None = None
    slices: list[dict[str, Any]] | None = None
    total_findings: int | None = None
    limit: int | None = None
    findings: list[dict[str, Any]] | None = None


# ---------------------------------------------------------------------------
# Market overview / heatmap (W4A T8): service in tradex_application.
# ---------------------------------------------------------------------------


class MarketOverviewResponse(VersionedResponse):
    model_config = ConfigDict(extra="allow")

    as_of: str
    range: str
    market: str
    currency: str
    indices: list[dict[str, Any]]
    performance_series: dict[str, Any]
    sectors: list[dict[str, Any]]
    volatility_series: dict[str, Any]
    breadth: dict[str, Any]


class IndianHeatmapResponse(VersionedResponse):
    model_config = ConfigDict(extra="allow")

    as_of: str
    market: str
    currency: str
    benchmarks: dict[str, Any]
    sectors: list[dict[str, Any]]


NseView = Literal[
    "summary", "opening", "closing", "indices", "valuation", "corporate-actions", "quote"
]


class NseOpeningGap(BaseModel):
    """Read from one NSE quote: whether it shows today's open yet, and the gap to the last close."""

    phase: Literal["pre-open", "open", "none"]
    pct: float | None


class NseMarketResponse(VersionedResponse):
    """One answer from NSE's MCP servers; ``data`` is NSE's own, passed on unchanged."""

    source: Literal["NSE"]
    view: NseView
    fetched_at: str
    data: dict[str, Any]
    gap: NseOpeningGap | None = None  # the quote view only


# ---------------------------------------------------------------------------
# Research artifacts (W4A T8): revisions over the agent entity store.
# ---------------------------------------------------------------------------


class ResearchArtifactCreate(_Strict):
    artifact_id: str | None = None
    content: str = ""
    subject: str | None = None
    universe: str | None = None
    data_as_of: str | None = None
    evidence: list[Any] = Field(default_factory=list)
    verification_status: str | None = None
    completeness: str | None = None
    hypothesis_id: Any = None
    goal_id: Any = None
    session_id: Any = None
    run_id: Any = None


class ResearchArtifactRevision(VersionedResponse):
    """One saved revision of a research artifact (Node shape, unchanged)."""

    model_config = ConfigDict(extra="allow")

    revision_id: str
    artifact_id: str
    revision_number: int
    previous_revision_id: str | None = None
    subject: str
    universe: str
    content: str
    content_hash: str
    provenance_hash: str
    identity_hash: str
    data_as_of: str
    created_at: str
    evidence: list[Any] = Field(default_factory=list)
    evidence_missing: bool = True
    verification_status: str = "unverified"
    completeness: str = "unknown"
    hypothesis_id: Any = None
    goal_id: Any = None
    session_id: Any = None
    run_id: Any = None


class ResearchArtifactListResponse(VersionedResponse):
    model_config = ConfigDict(extra="forbid")

    count: int
    artifacts: list[ResearchArtifactRevision]


class ResearchArtifactCreateResponse(VersionedResponse):
    model_config = ConfigDict(extra="forbid")

    revision: ResearchArtifactRevision
    created: bool = True


class ResearchArtifactOneResponse(VersionedResponse):
    model_config = ConfigDict(extra="forbid")

    artifact: ResearchArtifactRevision
    revisions: list[ResearchArtifactRevision]


class ArtifactComparisonResponse(VersionedResponse):
    model_config = ConfigDict(extra="allow", populate_by_name=True)

    artifact_id: str
    from_ref: dict[str, Any] = Field(alias="from")
    to_ref: dict[str, Any] = Field(alias="to")
    content: dict[str, Any]
    evidence: dict[str, Any]
    metadata: dict[str, Any]


class ArtifactCompareEnvelope(VersionedResponse):
    model_config = ConfigDict(extra="forbid")

    comparison: ArtifactComparisonResponse


class ArtifactExportResponse(VersionedResponse):
    model_config = ConfigDict(extra="forbid")

    filename: str
    media_type: str
    content: str
    sha256: str


# ---------------------------------------------------------------------------
# Research runs (W4A T5): POST /api/runs takes a PlanSpec-shaped body and
# answers 202 + run id; results are read back by run. ``mode`` says which
# driver path ran: "screened" (fast ScannerEngine screen/scan) or
# "backtested" (exact BacktestEngine replay); ``fill_model`` echoes the
# plan's fill model so a result never travels without its cost basis.
# ---------------------------------------------------------------------------


class PlanStrategyBody(_Strict):
    """The strategy leg of a research plan: a registered strategy id + params."""

    id: str
    params: dict[str, Any] = Field(default_factory=dict)


class ResearchPlanRequest(_Strict):
    """POST /api/runs body — the wire shape of ``tradex_domain.PlanSpec``.

    ``screen``/``scan`` are the domain objects' ``to_dict`` shapes (the route
    rebuilds them with ``from_dict``); ``scan`` may instead be ``{"id": ...}``
    naming a registered scanner definition. ``risk`` likewise is a
    ``RiskLimits`` dict; absent means the explicit ``UNBOUNDED`` limits.
    """

    universe: list[str] = Field(default_factory=list)
    screen: dict[str, Any] | None = None
    scan: dict[str, Any] | None = None
    strategy: PlanStrategyBody
    risk: dict[str, Any] | None = None
    sizing: dict[str, Any] = Field(default_factory=dict)
    fill_model: str = "simulated"
    initial_capital: float | None = None
    window_days: int = 30
    as_of: str | None = None
    interval: str = "D"
    from_utc: int | None = Field(default=None, alias="from")
    to_utc: int | None = Field(default=None, alias="to")


class ResearchRunSubmitResponse(VersionedResponse):
    """202 receipt for POST /api/runs."""

    model_config = ConfigDict(extra="forbid")

    run_id: str
    status: str
    mode: str
    fill_model: str
    spec_hash: str


class ResearchRunResponse(VersionedResponse):
    """One research run, read back by id (results-by-run)."""

    model_config = ConfigDict(extra="forbid")

    run_id: str
    status: str
    mode: str
    fill_model: str
    spec_hash: str
    created_at: str
    finished_at: str | None = None
    result: dict[str, Any] | None = None
    error: dict[str, Any] | None = None
    report_worthy: bool = False


class ResearchRunPreviewResponse(VersionedResponse):
    """Node ``/runs/:id/preview`` equivalent: metrics + curve + honest gating."""

    model_config = ConfigDict(extra="forbid")

    run_id: str
    mode: str
    fill_model: str
    metrics: dict[str, Any] | None = None
    equity_curve: list[dict[str, Any]] = Field(default_factory=list)
    report_worthy: bool = False


class ResearchRunListItem(VersionedResponse):
    model_config = ConfigDict(extra="forbid")

    run_id: str
    status: str
    mode: str
    fill_model: str
    created_at: str
    total_return: float | None = None
    sharpe: float | None = None


# ---------------------------------------------------------------------------
# Wave-4c guardrail closeout: compat / safety / run-query / lake simulator
#
# These models deliberately do NOT inherit ``VersionedResponse``: the legacy
# handlers never carried ``schema_version``, and adding it would change the
# wire shape. Fields match the keys the handlers actually return.
# ---------------------------------------------------------------------------


class CompatBrokerHealthRow(BaseModel):
    """One broker row inside ``GET /v1/health`` (authorised shape)."""

    model_config = ConfigDict(extra="allow")

    name: str
    available: bool
    error: Any = None
    health: dict[str, Any]
    budget: Any = None


class CompatBrokerRow(CompatBrokerHealthRow):
    """One broker row inside ``GET /v1/brokers`` (adds ``capabilities``)."""

    capabilities: Any = None






class CompatNewsResponse(BaseModel):
    """``GET /v1/news`` — the news service dict returned whole.

    ``extra="allow"`` because ``NewsService.news`` is the passthrough
    service payload: the envelope (``items``/``broker``) is modelled here,
    but each item is a broker article row (deduped, ``instruments`` added
    by the service) whose keys are provider-shaped, so rows stay
    ``dict[str, Any]`` rather than inventing a closed article schema.
    """

    model_config = ConfigDict(extra="allow")

    items: list[dict[str, Any]]
    broker: str


class DayStateResponse(BaseModel):
    """``GET /day-state`` — trading-day machine state (or 503 when unbound)."""

    model_config = ConfigDict(extra="forbid")

    state: str
    session_date: str | None = None
    running_tasks: list[Any] = Field(default_factory=list)


class RunStatusResponse(BaseModel):
    """``GET /runs/{run_id}/status`` — replay-run job status."""

    model_config = ConfigDict(extra="forbid")

    run_id: str
    status: str


class SafetyStatusResponse(BaseModel):
    """``GET /safety`` — the five keys ``_status_payload`` always emits
    (``None`` means unknown/unbound, and must stay present as ``null``)."""

    model_config = ConfigDict(extra="forbid")

    kill_switch_active: bool | None = None
    kill_switch_reason: str | None = None
    live_orders_armed: bool | None = None
    orders_allowed: bool | None = None
    orders_allowed_reason: str | None = None


class SafetyKillSwitchResponse(SafetyStatusResponse):
    """``POST /safety/kill-switch`` — status payload plus ``action``.

    ``extra="allow"``: on a trip the handler adds ``cancel_failures``
    (the engine's returned list) only when it is a list; declaring it as
    an optional field would serialise ``null`` on every other response
    and change the wire shape. As an extra it stays absent when absent.
    """

    model_config = ConfigDict(extra="allow")

    action: str


class SafetyLiveOrdersResponse(SafetyStatusResponse):
    """``POST /safety/live-orders`` — status payload plus ``action``."""

    model_config = ConfigDict(extra="allow")

    action: str


# ---------------------------------------------------------------------------
# WebSocket stream message DTOs (spec 0003 tranche 1)
#
# These model the JSON messages exchanged over /ws/stream. Each handler in
# stream.py validates incoming messages against these shapes before acting on
# them, so malformed payloads are rejected with a structured error rather than
# causing an unhandled exception mid-handler.
# ---------------------------------------------------------------------------


_CLOCK = r"^([01]\d|2[0-3]):[0-5]\d$"
# The pick rule needs 20 one-minute bars before the scan, and the selector stops at 11:30.
_SCAN_CLOCK = r"^(09:(3[5-9]|[45]\d)|10:[0-5]\d|11:([0-2]\d|30))$"


def _not_required(schema: dict[str, Any]) -> None:
    """Drop the default: the type generator makes a field that has one required."""
    schema.pop("default", None)


class TickLabPaperStartRequest(_Strict):
    """``POST /api/ticklab/paper/start`` body; stocks are always picked at 09:45."""

    top_k: int = Field(default=3, ge=1, le=15)
    capital: int = Field(default=1_000_000, ge=1_000, le=1_000_000_000)
    entry_start: str | None = Field(default=None, pattern=_CLOCK)
    max_trades: int | None = Field(default=None, ge=1, le=50)
    flip: bool = False
    slippage_bps: float = Field(default=5.0, ge=0, le=100)
    stop_pct: float | None = Field(default=None, ge=0.1, le=20)
    target_pct: float | None = Field(default=None, ge=0.1, le=50)
    tick_exits: bool = Field(default=False, json_schema_extra=_not_required)
    # sweep_poc and momentum_flag set their own stop and target and ignore stop_pct,
    # target_pct and flip. momentum_flag also picks its stocks by its own rule.
    strategy: Literal["halftrend", "sweep_poc", "momentum_flag", "mtf_zone"] = Field(
        default="halftrend", json_schema_extra=_not_required
    )

    @model_validator(mode="after")
    def _stop_and_target_together(self) -> Self:
        if (self.stop_pct is None) != (self.target_pct is None):
            raise ValueError("stop_pct and target_pct must be given together")
        return self


class TickLabRunRequest(TickLabPaperStartRequest):
    """``POST /api/ticklab/run`` body: one stored day of picks and trades."""

    day: date
    scan_time: str = Field(default="09:45", pattern=_SCAN_CLOCK)
    # Run as if it were this IST minute: later bars of the day stay unseen.
    until: str | None = Field(default=None, pattern=_CLOCK)
    # ``momentum_flag`` and ``mtf_zone`` only: pick at every rolling scan of the morning, not once.
    rolling: bool = False


class TickLabFill(_Strict):
    """One fill; ``time`` is the chart's epoch seconds of the bar it filled on.

    With ``tick_exits`` it is the tick inside that bar. ``reason`` is the
    strategy's, or ``stop`` / ``target`` for a protective exit. On a pick's last
    fill, ``eod_exit`` closes the position at the end of the day and ``open`` only
    marks one still held when the bars stop before 15:14.
    """

    time: int
    side: Literal["BUY", "SELL"]
    price: float
    qty: float
    fee: float
    reason: str | None


class TickLabRejectedOrder(_Strict):
    time: int
    side: Literal["BUY", "SELL"]
    qty: float
    reason: str | None


class TickLabMinute(_Strict):
    """Net P&L at the close of the minute that starts at ``time``."""

    time: int
    pnl: float


class TickLabPickMinute(TickLabMinute):
    """``pnl`` prices an open ``position`` (signed quantity) as if closed there."""

    position: float


class TickLabPick(_Strict):
    """One picked stock: why it was picked and what it did."""

    rank: int
    symbol: str
    instrument: str
    score: float
    pre_ret_pct: float
    or_width_pct: float
    gap_pct: float
    scan_price: float
    # momentum_flag only: the share of the free float traded by the scan, and a
    # headline published since the last close. None when not known.
    float_traded_pct: float | None = None
    news: str | None = None
    #: ``HH:MM`` of the rolling scan that picked it; ``None`` on a single scan.
    picked_at: str | None = None
    fills: list[TickLabFill]
    rejected: list[TickLabRejectedOrder]
    trades: int
    fees: float
    pnl: float
    timeline: list[TickLabPickMinute]


class TickLabRunResponse(_Strict):
    """``POST /api/ticklab/run`` body; P&L is net of fees and slippage."""

    day: date
    scan_time: str
    entry_start: str
    capital: int
    capital_per_stock: float
    slippage_bps: float
    candidates: int
    picks: list[TickLabPick]
    trades: int
    fees: float
    pnl: float
    pnl_pct: float
    timeline: list[TickLabMinute]


class TickLabPaperHealth(_Strict):
    """What the feed did not deliver since live trading began, over all picks.

    A minute without a trade counts as missed too. ``last_quote_age_s`` is the
    longest silence of any pick, null before the first quote; ``stale`` means it is
    over 120 s. ``dropped_quotes`` arrived but were discarded: trading fell behind.
    """

    missed_minutes: int
    missed_by_symbol: dict[str, int]
    last_quote_age_s: float | None
    stale: bool
    dropped_quotes: int


class TickLabPaperState(_Strict):
    """The paper session on live quotes, kept in memory: a server restart loses it.

    ``run`` appears once the stocks are picked and warmed up, and grows with the
    day; a position still held is its pick's last fill, marked ``open``. A session
    started late begins flat from the current minute. ``started_at`` is in the
    chart's epoch seconds, as in ``run``. ``health`` appears with trading.
    """

    status: Literal[
        "idle", "waiting_for_scan", "waiting_for_bars", "running", "finished", "stopped", "error"
    ]
    message: str
    started_at: int | None
    params: TickLabPaperStartRequest | None
    health: TickLabPaperHealth | None = Field(default=None, json_schema_extra=_not_required)
    run: TickLabRunResponse | None


class TickLabDaysResponse(_Strict):
    """``GET /api/ticklab/days`` body, oldest day first."""

    days: list[date]


class OrderFlowUnwatchRequest(_Strict):
    """``POST /api/orderflow/unwatch`` body, e.g. ``{"instrument": "NSE:RELIANCE"}``."""

    instrument: str = Field(max_length=64)


class OrderFlowWatchRequest(OrderFlowUnwatchRequest):
    """``POST /api/orderflow/watch`` body; ``demo`` is a made-up market, at any hour."""

    demo: bool = Field(default=False, json_schema_extra=_not_required)


class OrderFlowWatched(_Strict):
    instrument: str
    demo: bool


class OrderFlowWatchResponse(_Strict):
    """Everything watched after a watch or unwatch; at most three at once."""

    watching: list[OrderFlowWatched]


class OrderFlowColumn(_Strict):
    """One second; ``bids`` and ``asks`` are ``[price, size]`` rows, best first.

    The book is the one at the end of that second. Prices are null before the first
    quote. ``vwap`` and ``cvd`` count from the start of the watch.
    """

    t: int
    last: float | None
    best_bid: float | None
    best_ask: float | None
    vwap: float | None
    cvd: float
    vol: float
    bids: list[list[float]]
    asks: list[list[float]]


class OrderFlowTrade(_Strict):
    """A trade inferred from the growth of the day's volume between two quotes."""

    seq: int
    t: float
    price: float
    size: float
    side: Literal["buy", "sell"]


class OrderFlowLadder(_Strict):
    """The book now, as ``[price, size]`` rows, best first."""

    bids: list[list[float]]
    asks: list[list[float]]


class OrderFlowWall(_Strict):
    """A resting level far larger than the others, ``age_s`` seconds old."""

    price: float
    side: Literal["bid", "ask"]
    size: float
    age_s: float


class OrderFlowStats(_Strict):
    """Over the last 60 seconds."""

    trades_per_s: float
    avg_trade: float
    buy_60s: float
    sell_60s: float
    delta_60s: float


class OrderFlowSnapshot(_Strict):
    """``GET /api/orderflow/{instrument}`` body; every ``t`` is in epoch seconds.

    ``columns`` start at ``since_t``, so the second still forming is sent again;
    ``trades`` are those after ``since_trade``. ``profile`` rows are
    ``[price, buy size, sell size]`` since the start of the watch, lowest price
    first, and ``poc`` is the price that traded most. A new watch starts ``seq`` at 1.
    """

    instrument: str
    demo: bool
    status: Literal["waiting", "live", "stale"]
    message: str
    tick_size: float
    depth_levels: int
    last_quote_age_s: float | None
    columns: list[OrderFlowColumn]
    trades: list[OrderFlowTrade]
    ladder: OrderFlowLadder
    profile: list[list[float]]
    poc: float | None
    walls: list[OrderFlowWall]
    stats: OrderFlowStats


class WSSubscribeRequest(_Strict):
    """``{type: "subscribe", instruments: [...], depth: str, snapshot?: bool}``"""

    type: str = "subscribe"
    instruments: list[str] = Field(max_length=MAX_SUBSCRIBE_INSTRUMENTS)
    depth: str = "off"
    snapshot: bool = False


class WSUnsubscribeRequest(_Strict):
    """``{type: "unsubscribe", instruments: [...]}``"""

    type: str = "unsubscribe"
    instruments: list[str] = Field(max_length=MAX_SUBSCRIBE_INSTRUMENTS)


class WSSubscribeBarsRequest(_Strict):
    """``{type: "subscribe_bars", bars: [{instrument, interval, ...}]}``"""

    type: str = "subscribe_bars"
    bars: list[dict[str, Any]] | None = Field(default=None, max_length=MAX_SUBSCRIBE_BARS)
    instruments: list[dict[str, Any]] | None = Field(
        default=None, max_length=MAX_SUBSCRIBE_BARS
    )


class WSUnsubscribeBarsRequest(_Strict):
    """``{type: "unsubscribe_bars", bars: [...]}``"""

    type: str = "unsubscribe_bars"
    bars: list[dict[str, Any] | str] = Field(max_length=MAX_SUBSCRIBE_BARS)


class WSIndicatorSubRequest(_Strict):
    """``{type: "indicator-sub", indicators: [{instrument, interval, ids, mode?}]}``"""

    type: str = "indicator-sub"
    # Same per-connection bound as subscribe_bars (MAX_SUBSCRIBE_BARS):
    # each entry is one subscription's worth of registry + compute state.
    indicators: list[dict[str, Any]] = Field(max_length=MAX_SUBSCRIBE_BARS)


class WSIndicatorUnsubRequest(_Strict):
    """``{type: "indicator-unsub", indicators: [{instrument, interval, ids?}]}``"""

    type: str = "indicator-unsub"
    indicators: list[dict[str, Any]] = Field(max_length=MAX_SUBSCRIBE_BARS)


class WSReplayStartRequest(_Strict):
    """``{type: "replay-start", instrument, interval?, minutes?,
    start_time?, speed?, ticks_per_bar?}``."""

    type: str = "replay-start"
    instrument: str
    interval: str | None = None
    minutes: int | None = None
    start_time: int | None = None
    speed: float | None = None
    ticks_per_bar: int | None = None
    method: str | None = None
    seed: int | None = None
    paused: bool | None = None


class WSReplaySeekRequest(_Strict):
    """``{type: "replay-seek", start_time?, index?}``"""

    type: str = "replay-seek"
    start_time: int | None = None
    index: int | None = None
    target_index: int | None = None


class WSReplaySpeedRequest(_Strict):
    """``{type: "replay-speed", speed}``"""

    type: str = "replay-speed"
    speed: float


__all__ = [
    "ApiErrorDetail",
    "ApiErrorResponse",
    "MAX_SERIES_BARS",
    "MAX_SUBSCRIBE_BARS",
    "MAX_SUBSCRIBE_INSTRUMENTS",
    "BacktestRequest",
    "BacktestResponse",
    "BracketOrderRequestDto",
    "FutureChainResponse",
    "FutureContract",
    "HistoryBar",
    "HistoryResponse",
    "IndicatorCatalogueResponse",
    "IndicatorComputeRequest",
    "IndicatorComputeResponse",
    "OptionChainResponse",
    "OrderUpdateRequest",
    "PlaceOrderRequest",
    "ProfileResponse",
    "QuoteResponse",
    "SafetyWireResponse",
    "ScannerRunRequest",
    "ScannerRunResponse",
    "SearchResponse",
    "SearchResultItem",
    "SeasonalityRequest",
    "SeasonalityResponse",
    "SeriesComputeRequest",
    "SeriesTransformResponse",
    "StrategiesResponse",
    "WSIndicatorSubRequest",
    "WSIndicatorUnsubRequest",
    "WSReplaySeekRequest",
    "WSReplaySpeedRequest",
    "WSReplayStartRequest",
    "WSSubscribeBarsRequest",
    "WSSubscribeRequest",
    "WSUnsubscribeBarsRequest",
    "WSUnsubscribeRequest",
    "WorkspaceDetail",
    "WorkspacePutResponse",
    "WorkspaceSummary",
    "MarketOverviewResponse",
    "IndianHeatmapResponse",
    "NseMarketResponse",
    "NseOpeningGap",
    "ResearchArtifactCreate",
    "ResearchArtifactRevision",
    "ResearchArtifactListResponse",
    "ResearchArtifactCreateResponse",
    "ResearchArtifactOneResponse",
    "ArtifactComparisonResponse",
    "ArtifactCompareEnvelope",
    "ArtifactExportResponse",
    "CandidateBody",
    "DeskCancelRequest",
    "DeskCancelResponse",
    "DeskConfirmResponse",
    "DeskEvaluateRequest",
    "DeskProposeRequest",
    "DeskStatePutRequest",
    "DeskWorkspaceResponse",
    "GateResultResponse",
    "HeatmapSyncRequest",
    "HeatmapSyncResponse",
    "SelectionLogEntry",
    "SelectionLogResponse",
    "MarketViewBody",
    "OptionsCompareRequest",
    "OptionsCompareResponse",
    "OptionsPayoffRequest",
    "OptionsPayoffResponse",
    "ProposalResponse",
    "VolSurfaceDiagnosticsRequest",
    "VolSurfaceDiagnosticsResponse",
    "VolSurfaceRequest",
    "VolSurfaceResponse",
    "PlanStrategyBody",
    "ResearchPlanRequest",
    "ResearchRunListItem",
    "ResearchRunPreviewResponse",
    "ResearchRunResponse",
    "ResearchRunSubmitResponse",
    "LakeBacktestIntradayScreenerResponse",
    "LakeBreadthResponse",
    "LakeCorrelationResponse",
    "LakeGapSyncResponse",
    "LakeGapSyncStatusResponse",
    "LakeIntradayScreenerResponse",
    "LakeIntradayScreenerRow",
    "LakeMomentumResponse",
    "LakeQueryResponse",
    "LakeRunIntradayScreenerResponse",
    "LakeSimulatePortfolioResponse",
    "LakeSimulateResponse",
    "RestrictionsResponse",
    "CompatBrokerHealthRow",
    "CompatBrokerRow",
    "CompatNewsResponse",
    "DayStateResponse",
    "RunStatusResponse",
    "SafetyKillSwitchResponse",
    "SafetyLiveOrdersResponse",
    "SafetyStatusResponse",
]
