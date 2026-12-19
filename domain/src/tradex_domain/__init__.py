"""v4 canonical domain package.

Owns entities, value objects, enums, errors, protocols, capabilities,
wire mapping, and domain events. Never imports broker or infrastructure code.
"""

from tradex_domain.bar_source import BarSource
from tradex_domain.capabilities import (
    BrokerCapabilities,
    require_capability,
)
from tradex_domain.clocks import LiveClock, ReplayClock, SimClock
from tradex_domain.enums import (
    AssetClass,
    BrokerId,
    ExchangeId,
    Mode,
    OrderSide,
    OrderStatus,
    OrderType,
    PositionSide,
    ProductType,
    Timeframe,
    TimeInForce,
)
from tradex_domain.errors import (
    AuthenticationError,
    BrokerUnavailableError,
    BudgetExhaustedError,
    CapabilityNotSupportedError,
    ConnectionTimeoutError,
    InstrumentNotFoundError,
    OrderRejectedError,
    OrderSubmissionUnknownError,
    RateLimitError,
    SDKError,
    SessionStateError,
)
from tradex_domain.events import (
    BarRevised,
    DomainEvent,
    ErrorOccurred,
    OrderCancelled,
    OrderFilled,
    OrderModified,
    OrderPlaced,
    OrderRejected,
    PlaceOrderCommand,
    PositionUpdated,
)
from tradex_domain.execution import (
    Account,
    BracketOrderRequest,
    Fill,
    Order,
    OrderReceipt,
    OrderRequest,
    PortfolioSnapshot,
    Position,
)
from tradex_domain.instruments import (
    Commodity,
    Currency,
    Equity,
    Future,
    Index,
    Instrument,
    InstrumentMeta,
    Option,
    instrument_from_id,
)
from tradex_domain.market import OHLC, Candle, Depth, HistoricalSeries, Quote
from tradex_domain.market_builder import build_depth, candles_from_dataframe, make_candle
from tradex_domain.options import Expiry, OptionChain, OptionPair
from tradex_domain.order_factory import create_order
from tradex_domain.protocols import (
    BrokerAdapter,
    Clock,
    IndicatorComputer,
    SessionFacade,
    SystemClock,
    TradingClock,
)
from tradex_domain.rate_limiting import (
    MultiBucketRateLimiter,
    RateLimitConfig,
    RollingWindowCounter,
    TokenBucketRateLimiter,
    as_decimal,
    as_price,
    bucket_for_path,
    limiter_from_table,
)
from tradex_domain.risk_budget import (
    REQUIRED_RISK_LIMITS,
    UNBOUNDED,
    RiskBudget,
    is_unbounded,
    resolve_strategy_id,
)
from tradex_domain.serialization import Serializable, from_dict, to_dict
from tradex_domain.strategy import (
    Condition,
    ScannerDefinition,
    ScannerResult,
    Signal,
    StrategyContext,
)
from tradex_domain.value_objects import (
    AccountId,
    CorrelationId,
    InstrumentId,
    Money,
    OrderId,
    Price,
    Quantity,
    validate_path_symbol,
)
from tradex_domain.wire import (
    InstrumentRegistry,
    WireAdapter,
    normalize_symbol,
)

__all__ = [
    "BarSource",
    "REQUIRED_RISK_LIMITS",
    "UNBOUNDED",
    # enums
    "AssetClass",
    "BrokerId",
    "ExchangeId",
    "Mode",
    "OrderSide",
    "OrderStatus",
    "OrderType",
    "PositionSide",
    "ProductType",
    "TimeInForce",
    "Timeframe",
    # errors
    "AuthenticationError",
    "BrokerUnavailableError",
    "BudgetExhaustedError",
    "CapabilityNotSupportedError",
    "ConnectionTimeoutError",
    "InstrumentNotFoundError",
    "OrderRejectedError",
    "OrderSubmissionUnknownError",
    "RateLimitError",
    "SDKError",
    "SessionStateError",
    # instruments
    "Commodity",
    "Currency",
    "Equity",
    "Future",
    "Index",
    "Instrument",
    "instrument_from_id",
    "InstrumentMeta",
    "Option",
    # market
    "Candle",
    "Depth",
    "HistoricalSeries",
    "OHLC",
    "Quote",
    # market builders
    "build_depth",
    "candles_from_dataframe",
    "make_candle",
    # order factory
    "create_order",
    # options
    "Expiry",
    "OptionChain",
    "OptionPair",
    # execution
    "Account",
    "BracketOrderRequest",
    "Fill",
    "Order",
    "OrderReceipt",
    "OrderRequest",
    "PortfolioSnapshot",
    "Position",
    # risk
    "RiskBudget",
    "is_unbounded",
    "resolve_strategy_id",
    # strategy
    "Condition",
    "ScannerDefinition",
    "ScannerResult",
    "Signal",
    "StrategyContext",
    # value objects
    "AccountId",
    "CorrelationId",
    "InstrumentId",
    "Money",
    "OrderId",
    "Price",
    "Quantity",
    "validate_path_symbol",
    # capabilities + protocols
    "BrokerAdapter",
    "BrokerCapabilities",
    "Clock",
    "SystemClock",
    "TradingClock",
    "LiveClock",
    "ReplayClock",
    "SimClock",
    "IndicatorComputer",
    "InstrumentRegistry",
    "SessionFacade",
    "WireAdapter",
    "normalize_symbol",
    "require_capability",
    # rate limiting
    "MultiBucketRateLimiter",
    "RateLimitConfig",
    "RollingWindowCounter",
    "TokenBucketRateLimiter",
    "as_decimal",
    "as_price",
    "bucket_for_path",
    "limiter_from_table",
    # serialization
    "Serializable",
    "from_dict",
    "to_dict",
    # events
    "BarRevised",
    "DomainEvent",
    "ErrorOccurred",
    "OrderCancelled",
    "OrderFilled",
    "OrderModified",
    "OrderPlaced",
    "OrderRejected",
    "PlaceOrderCommand",
    "PositionUpdated",
]
