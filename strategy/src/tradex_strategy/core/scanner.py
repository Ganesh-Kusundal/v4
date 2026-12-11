"""Scanner engine — condition evaluation + ranking over a market provider."""

from __future__ import annotations

from collections import defaultdict, deque
from collections.abc import Callable, Iterable, Mapping
from datetime import datetime, timedelta
from typing import Any, cast

from tradex_domain import IndicatorComputer, ScannerDefinition, ScannerResult
from tradex_domain.enums import Timeframe
from tradex_domain.errors import SDKError
from tradex_domain.execution import PortfolioSnapshot
from tradex_domain.market import Candle, HistoricalSeries
from tradex_domain.market_calendar import to_ist_naive
from tradex_domain.research import PredicateOperator, RankDirection, ScreenExpression, ScreenSpec
from tradex_domain.strategy import Condition

from tradex_strategy.core.scanner_limits import (
    ScanRateLimiter,
    ScanResultCache,
    _fingerprint,
)

_OPS = {
    ">": lambda v, t: v > t,
    ">=": lambda v, t: v >= t,
    "<": lambda v, t: v < t,
    "<=": lambda v, t: v <= t,
    "==": lambda v, t: v == t,
    "!=": lambda v, t: v != t,
}

# Storage bound for the per-instrument streaming buffer until a definition is
# known, and the size an explicit ``max_bars`` starts from.  It is deliberately
# NOT the warmup window: the first definition run resizes the buffer to
# ``warmup_bars(conditions)``, so a period longer than 30 bars is no longer
# truncated.  30 keeps memory bounded at ~30 candles x N instruments until then.
_DEFAULT_MAX_BARS = 30

# Bars held beyond the longest declared indicator period.  A declared period
# of P needs P + 1 bars before the indicator emits its first value (every
# period-based indicator needs one bar to compute a change from), so a buffer
# of exactly P bars holds nothing but warmup.  Chained smoothing stages need
# more than the longest single period (stochastic %K(14) smoothed by %D(3)
# first emits at bar 16), so the margin covers one smoothing stage on top of
# the first-value bar.  This is the same quantity the walk-forward warmup
# carry uses (lane 1d), deliberately: "warm" means the same thing in both
# places.
_WARMUP_MARGIN_BARS = 3

# Longest a finished scan may be reused.  Short enough that the UI's "scan
# again" is really a rescan, long enough that a double-click or a client
# retry inside one session does not re-read the whole universe.  The bar
# version in the key, not this number, is what makes a stale read impossible
# — see ``ScannerEngine.consume``.
_DEFAULT_CACHE_TTL_SECONDS = 30.0

# Cache entries retained.  One entry per distinct scan, and a session runs a
# handful of scanners, so this is a bound against a caller that varies a
# condition on every request rather than a real working set.
_DEFAULT_CACHE_MAX_ENTRIES = 64

#: Instrument names a coverage report lists before it truncates.  The counts
#: stay exact; the lists exist so a caller can name what went missing, and an
#: unbounded one would put 500 strings in every reply the moment a membership
#: list degraded.
_COVERAGE_PREVIEW = 25

# Seconds between two consecutive provider reads by one scanner, used when
# the provider is shared with the venue.  This is the scanner's own budget
# and deliberately slow: a scan is not latency-critical, and its whole point
# is to stop drawing on the quota the live feed is using.  It is NOT a
# reproduction of the venue's published table — ``TokenBucketRateLimiter``
# already does that inside the HTTP layer, per request — so it is
# deliberately not read from config, because a half-configured value here
# would silently become a second, competing quota.
DEFAULT_SCANNER_CALL_INTERVAL = 0.25


#: Provider classes whose reads are local and must not be paced.  Keyed by
#: class name so an import cycle (market_data -> brokers -> ...) cannot be
#: introduced here, and so a test fake is paced like the real thing it stands
#: in for unless it is one of these.
_LOCAL_MARKET_PROVIDERS = frozenset(
    {"MarketWindowLoader", "ParquetMarketProvider", "BulkPrefetchMarketProvider"}
)


def scanner_call_interval(market: Any) -> float:
    """Provider call interval for *market*: paced when shared, free when local.

    ``ScannerEngine`` is constructed with three different things across the
    repository, and only one of them is a venue:

    * ``runtime/startup.py`` — ``scanner_market = broker`` in paper/live.
      A 500-symbol scan is 500 calls into the same quota the live feed is
      drawing from, so this is the case the limit exists for.
    * ``runtime/startup.py`` — ``MarketWindowLoader`` wrapping ``ParquetMarketProvider``
      in backtest/replay. Local disk. Imposing a crawl on a local read would
      only add minutes to a scan and gain nothing, so the gate is off.
    * ``interfaces/routes/chart.py`` — ``BulkPrefetchMarketProvider``. One
      bulk read, then in-memory slices. Nothing is paced.

    The discriminator is the class name rather than an ``isinstance`` chain:
    the scanner deliberately duck-types its provider (``_market`` is typed
    ``Any`` and every test supplies a fake), and a duck-typed object that is
    neither of the two local classes is *not* presumed to be a venue.

    The composition root overrides this explicitly
    (``ScannerEngine(min_call_interval=...)``), so this is the default for
    a directly-constructed engine, not the authority.
    """
    if type(market).__name__ in _LOCAL_MARKET_PROVIDERS:
        return 0.0
    return DEFAULT_SCANNER_CALL_INTERVAL


#: The name this had when it was first added.  Kept because it reads well
#: at the call site; the behaviour is identical.
default_call_interval = scanner_call_interval


class ScannerClockUnavailableError(RuntimeError):
    """The scanner cannot name the instant its decision is made at.

    A scan decides *something* — "does this instrument match at this
    instant?" — and an answer without an instant is not an answer: the
    same question asked at a different clock can have a different
    answer.  Raised instead of fetching nothing and reporting zero
    matches, which is indistinguishable from "nothing matched".

    Not an ``SDKError``: nothing failed at a provider here, the caller
    did not give the scan a clock to work with, and no provider-side
    error handler should swallow it.
    """


class ScannerDataUnavailableError(RuntimeError):
    """The scan could not read a single market bar for the window it was given.

    Distinct from an honest empty result: data was asked for and none
    arrived, so the scan has nothing to decide on.  Reporting that as
    "no instrument matched" would be a false statement about the market.

    Not an ``SDKError`` for the same reason as
    :class:`ScannerClockUnavailableError` — and it is raised outside the
    provider call, so the snapshot path's per-symbol degradation cannot
    absorb it.

    Kept for a window that was *answered*: the read succeeded and returned
    nothing.  A read that itself failed raises
    :class:`ScannerProviderUnavailableError` instead, because "this window
    has no data in it" is a claim about the market that a failed read does
    not license.
    """


class ScannerProviderUnavailableError(RuntimeError):
    """Nothing arrived for a strict scan and at least one provider read raised.

    The snapshot path absorbs a failing read per symbol (see the comment at
    :meth:`ScannerEngine._history`) — that is deliberate and unchanged.  What
    must not be absorbed is the *statement made afterwards*: when every symbol
    came back empty and some of those empties were exceptions rather than
    results, the scan cannot say "the window holds no bars", because for the
    failed symbols it does not know what the window holds.

    A sibling of :class:`ScannerDataUnavailableError` rather than a subclass:
    the two answer to different HTTP statuses, and a subclass would be
    swallowed by a caller that already maps the data-unavailable case to a
    client error.
    """


class ScannerUniverseUnavailableError(RuntimeError):
    """A strict scan was handed no instruments to examine.

    ``"no instrument matched"`` is a claim about a market that was looked at.
    An empty universe means nothing was looked at, so a strict scan that
    answered ``[]`` would be reporting a degraded membership list as a market
    with no setups in it.

    Raised at the engine rather than only at the definition validator:
    ``validate_scanner_definition`` rejects a non-list universe today, and a
    blanket rejection of an *empty* one is not available to it without
    changing what a non-strict caller (replay, backtest) is allowed to do —
    ``trading/tests/strategy/test_strategy_scanner.py`` pins an empty
    non-strict universe to an empty result.  Strictness is the property that
    distinguishes "ask a question about the market" from "replay the bars I
    fed you", so the refusal lives with it.
    """


class ScannerRankUnavailableError(RuntimeError):
    """The screen declares a ranking the evaluator does not implement.

    ``ScannerDefinition.rank_by`` is a configured field, and a configured field
    this evaluator does not read is not an ignored preference — it is a silent
    substitution: the screen asked for one ordering and the reply carries
    another, with nothing saying so.  A configured field must change the result
    or be refused, which is the C03 rule this class exists to enforce.

    Raised from :meth:`ScannerEngine._ranked` before any market read, so both
    served paths that go through it -- :meth:`ScannerEngine.run` and
    :meth:`ScannerEngine.top` -- refuse, and a screen this evaluator cannot
    serve costs no provider quota.  Not an ``SDKError``:
    nothing failed at a dependency, the definition asked for an ordering this
    implementation does not have.
    """


def wall_time(stamp: datetime | None) -> datetime | None:
    """*stamp* as a naive IST wall clock, or ``None``.

    The platform's timestamp convention is naive IST wall clock (the
    datalake stores it that way, and
    :func:`tradex_domain.market_calendar.to_ist_naive` is the one
    conversion).  A bar is compared against a decision instant in that
    space and nowhere else, so an aware bar and a naive bar can be
    compared with each other without either of them raising.
    """
    if stamp is None:
        return None
    return to_ist_naive(stamp)


def bar_wall_time(candle: Candle) -> datetime | None:
    """*candle*'s timestamp as a naive IST wall clock, or ``None``."""
    return wall_time(getattr(candle, "timestamp", None))


def within_decision_clock(candle: Candle, clock: datetime) -> bool:
    """True when *candle* is stamped at or before the decision instant.

    A bar with no timestamp cannot be placed in time, so it cannot be
    shown to be within the decision: it is not.
    """
    wall = bar_wall_time(candle)
    return wall is not None and wall <= clock


def warmup_bars(conditions: Iterable[Condition]) -> int:
    """Bars an instrument must hold before every condition in *conditions* can match.

    Derived from the longest indicator period the conditions declare, plus
    ``_WARMUP_MARGIN_BARS``.  It was a flat 30 before, which silently
    truncated any longer period into a permanently empty history.

    Deliberately conservative.  It takes the largest ``int`` the indicator's
    registry spec declares (or the condition supplies), which over-reads the
    few params that are not periods (a table width) and under-reads chained
    ones (a smoothing stage is a sum, not a max).  Over-reading costs a few
    bars of buffer; under-reading is covered by the other half of this lane —
    an indicator that is still not warm returns no match rather than a number.
    """
    longest = max((_declared_period(c.name, c.params) for c in conditions), default=0)
    # Raw price fields declare no period: one bar (the current bar itself) is
    # their whole warmup — the smoothing margin applies only to indicators.
    return longest + _WARMUP_MARGIN_BARS if longest else 1


def _declared_period(name: str, params: Mapping[str, Any]) -> int:
    """Longest int period the indicator *name* declares, given ``params``."""
    from tradex_analytics.indicators import get_indicator_spec

    spec = get_indicator_spec(name.lower())
    if spec is None:
        # A raw price field (``close``), not an indicator: it declares no
        # period at all, and the margin alone is its whole warmup.
        return 0
    declared = [
        default
        for _param, kind, default in spec.params
        if kind == "int" and isinstance(default, int) and not isinstance(default, bool)
    ]
    supplied = [v for v in params.values() if isinstance(v, int) and not isinstance(v, bool)]
    return max(declared + supplied, default=0)


class ScannerEngine:
    """Evaluates ``Condition`` values over the definition's declared
    timeframe (D1 by default) per instrument.

    Supports two data paths:

    * **Snapshot** (legacy): ``_history()`` fetches from the market provider
      on every scan.  Still used as fallback when no bars have been streamed.
    * **Streaming** (G7): call ``consume(candle)`` to append bars into a
      per-instrument, per-timeframe rolling buffer.  Once the buffer for the
      definition's timeframe holds enough bars to warm its conditions,
      ``_history()`` returns it directly — no market round-trip.  A shorter
      buffer is topped up from the provider (see :meth:`_history`).

    The streaming buffer is sized from the definition it is asked to evaluate
    (:func:`warmup_bars`), not from a constant: a buffer shorter than an
    indicator's warmup is what turns "unknown" into a value that passes a
    threshold, and no caller-supplied ``max_bars`` can be small enough to
    reintroduce that.

    **Rate limit.** Every provider read goes through :class:`ScanRateLimiter`
    before it is issued, so a scan over a large universe cannot fire one call
    per symbol back to back at a provider that is shared with the live feed.
    See :func:`default_call_interval` for when that applies.

    **Result cache.** :meth:`run` memoizes on a key derived from the scan
    itself and the state it was computed against; see :meth:`_cache_key` for
    exactly what is in it and why.

    **Portfolio context.** :meth:`set_portfolio` lets a caller tell the
    scanner what is already held, and :meth:`_annotate` carries that on
    every result.  A scan returns the same twenty symbols whether you are
    flat or maxed out, which is the defect this answers.

    **Decision clock.** Every scan is made *at an instant*: the explicit
    ``as_of`` the caller stated, or the latest streamed bar.  The anchor
    is normalized to naive IST wall clock once
    (:meth:`_decision_clock`), so an aware ``as_of`` and its naive IST
    equivalent mean the same thing, and every bar — provider history and
    the streamed warm buffer alike — is bounded by it.  A bar stamped
    after the decision instant is not in the past of that decision.

    **Honest empties.** With ``require_decision_clock=True`` a scan that
    cannot name a decision instant, that was given no instruments, or that
    reads no market bar at all, raises
    (:class:`ScannerClockUnavailableError` /
    :class:`ScannerUniverseUnavailableError` /
    :class:`ScannerDataUnavailableError`) instead of reporting a successful
    scan with an empty result.  When bars did arrive and nothing matched,
    the scan returns an empty list: that is the truth.

    **Coverage.** Every executed scan records its result *per instrument* —
    how many held bars, how many held none, and among those how many were
    empty because the read raised rather than because the window was empty
    (:attr:`scan_coverage`).  A total bar count cannot make that
    distinction: in a 500-name universe one live symbol hides four hundred
    and ninety-nine that were never readable, and the response says nothing
    about the difference.
    """

    def __init__(
        self,
        market: Any,
        analytics: IndicatorComputer | None = None,
        window_days: int = 30,
        max_bars: int | None = _DEFAULT_MAX_BARS,
        *,
        min_call_interval: float | None = None,
        cache_ttl_seconds: float = _DEFAULT_CACHE_TTL_SECONDS,
        cache_max_entries: int = _DEFAULT_CACHE_MAX_ENTRIES,
        limiter: ScanRateLimiter | None = None,
        as_of: datetime | Callable[[], datetime] | None = None,
        require_decision_clock: bool = False,
    ) -> None:
        self._market = market
        if analytics is None:
            from tradex_analytics.engine import AnalyticsEngine
            analytics = AnalyticsEngine()  # type: ignore[assignment]
        self._analytics: IndicatorComputer = analytics  # type: ignore[assignment]
        self._window_days = window_days
        # Buffer size until the first definition run sizes it from the warmup.
        self._buffer_cap = _DEFAULT_MAX_BARS if max_bars is None else max_bars
        self._sized = False
        # Per-(instrument, timeframe) rolling buffers, keyed by symbol AND
        # bar timeframe.  Keying by instrument alone let any nonempty buffer
        # be relabelled with the requested timeframe (Finding 8): one stray
        # M1 candle satisfied a D1 scan.  Histories are a function of
        # (instrument, timeframe, bar time) — never of arrival luck.
        self._buffers: dict[tuple[str, Timeframe], deque[Candle]] = defaultdict(
            self._new_buffer
        )
        # AC-13 rate limit.  ``None`` means "decide from the provider",
        # which is the wiring-aware answer; an explicit 0.0 opts out.
        self._limiter = limiter if limiter is not None else ScanRateLimiter(
            min_interval=(
                scanner_call_interval(market)
                if min_call_interval is None
                else max(0.0, float(min_call_interval))
            )
        )
        self._cache: ScanResultCache[ScannerResult] = ScanResultCache(
            max_entries=cache_max_entries,
            ttl_seconds=cache_ttl_seconds,
        )
        # Bumped by every ``consume`` — one streamed bar can change what a
        # scan returns, and the buffers are rolling deques whose dropped
        # bars are not cheaply re-derivable into a key.  It is in the cache
        # key so a new bar makes every prior entry unreachable rather than
        # relying on a TTL to eventually notice.
        #
        # ``set_portfolio`` does NOT bump it.  The portfolio is not a stream
        # of deltas, it is a value: the caller re-reads the whole book each
        # request and hands over an equal snapshot most of the time, and a
        # counter bumped per call would turn every scan into a miss and the
        # cache into dead code.  The portfolio's *content* is in the key
        # instead, which is the honest signal: a changed book changes the
        # digest, an unchanged one does not.
        self._bar_version = 0
        #: Explicit snapshot anchor.  ``None`` (the default, and every
        #: replay/backtest wiring) means provider windows anchor to the
        #: latest streamed bar.  A live composition root that deliberately
        #: wants wall-clock snapshot scans passes ``as_of`` (a value or a
        #: zero-arg callable returning one) — the anchor is then the
        #: caller's stated decision, never a hidden ``datetime.now``
        #: inside the engine (X7).
        self._as_of = as_of
        #: Strict decision semantics.  When on, a scan that cannot name a
        #: decision instant, that was given no instruments, or that reads no
        #: market bar at all, is an error
        #: (:class:`ScannerClockUnavailableError` /
        #: :class:`ScannerUniverseUnavailableError` /
        #: :class:`ScannerDataUnavailableError` /
        #: :class:`ScannerProviderUnavailableError`) rather than a successful
        #: scan with an empty result — "nothing matched" and "there was
        #: nothing to match" are different statements and only one of
        #: them is true at a time.
        #:
        #: Off by default because the replay path is a *function of the
        #: bars fed*: an unanchored engine there must degrade to an empty
        #: result (never a wall-clock fetch) rather than refuse.  A caller
        #: that is asking a question about the market — a chart scan, a
        #: decision at a stated instant — turns it on.
        self._require_decision_clock = require_decision_clock
        #: Bars served to the last scan.  How the strict mode tells "the
        #: market did not match anything" from "there was no market data
        #: to match".
        self._bars_read = 0
        #: Provider reads that raised during the last scan, one entry per read
        #: (a universe may name one symbol twice, so this is not a key set).
        #: :meth:`_history` absorbs a failing read into that symbol's buffered
        #: bars, which is the documented contract; this is how :meth:`_scan`
        #: still tells a symbol it could not read apart from one that
        #: genuinely had no bars in the window.
        self._failed_reads: list[str] = []
        #: Per-instrument outcome of the last *executed* scan.  Written
        #: wholesale by :meth:`_scan` so it cannot describe a different scan
        #: than the results it is read beside; see :attr:`scan_coverage`.
        self._scan_coverage: dict[str, Any] = _blank_coverage()
        #: Latest streamed bar timestamp across all buffers — the replay/bar
        #: clock every provider window anchors to (X7).  ``None`` until the
        #: first bar streams; while it is ``None`` there is no bar time to
        #: anchor to, so the snapshot path fetches nothing rather than
        #: falling back to the wall clock.
        self._latest_bar_at: datetime | None = None
        self._portfolio: PortfolioSnapshot | None = None

    def _anchor(self) -> datetime | None:
        """Timestamp provider windows end at: explicit ``as_of`` if given,
        else the latest streamed bar, else ``None`` (no bar time exists,
        so no wall-clock fetch is made — replay determinism, X7)."""
        if self._as_of is not None:
            return self._as_of() if callable(self._as_of) else self._as_of
        return self._latest_bar_at

    def _decision_clock(self) -> datetime | None:
        """The anchor as a naive IST wall clock: the instant every bar is
        compared against.

        One normalization, one place (F5).  A naive anchor is read as IST
        wall clock — the platform's own convention, the one the datalake
        stores — and an aware anchor is converted to IST wall clock, so
        the two spellings of the same instant mean the same thing and
        can be compared with a naive bar timestamp without raising.

        ``None`` when there is no anchor at all (no ``as_of`` and nothing
        streamed): there is no instant to decide at, and no wall clock is
        invented for one.
        """
        anchor = self._anchor()
        if anchor is None:
            return None
        return to_ist_naive(anchor)

    def _new_buffer(self) -> deque[Candle]:
        return deque(maxlen=self._buffer_cap)

    def _size_buffers(self, bars: int) -> None:
        """Size every buffer to a *bars* bar warmup, from the first run on.

        The first definition run replaces the pre-scan storage bound: from
        then on the definition decides how many bars matter, so the derived
        number is the buffer size rather than a floor under a constant.  Later
        runs only grow it — a bar the deque has already dropped is not
        recoverable, and a shorter requirement must not shrink a buffer another
        definition has already sized.
        """
        if self._sized and bars <= self._buffer_cap:
            return
        for key in list(self._buffers):
            self._buffers[key] = deque(self._buffers[key], maxlen=bars)
        self._buffer_cap = bars
        self._sized = True

    # -- streaming entry point ---------------------------------------------------

    def consume(self, candle: Candle) -> None:
        """Append *candle* to its (instrument, timeframe) rolling buffer.

        This is the public entry point for the bar stream (bus subscription,
        aggregator callback, etc.).  The buffer is bounded by ``max_bars``
        until the first definition run resizes it to that definition's warmup
        (and grows for a later, longer one); oldest bars are dropped
        automatically by the underlying ``deque``.  A candle lands only in
        its own timeframe's buffer — a D1 scan can never be served M1 bars
        relabelled as D1.

        Also invalidates the result cache.  A streamed bar can change what a
        scan returns — a new D1 close, or a buffer that has just become long
        enough for an indicator to warm — and a cache that kept serving the
        pre-bar answer would report a setup the book has already moved past.
        """
        self._buffers[_buffer_key(candle.instrument, candle.timeframe)].append(candle)
        latest = self._latest_bar_at
        if latest is None:
            if candle.timestamp is not None:
                self._latest_bar_at = candle.timestamp
        else:
            # Compared in IST wall clock so a stream that mixes naive and
            # aware stamps does not raise; the stored value keeps the
            # stamp's own spelling, because the provider window is built
            # from it and the provider owns that representation.
            stamp = wall_time(candle.timestamp)
            current = wall_time(latest)
            if stamp is not None and (current is None or stamp > current):
                self._latest_bar_at = candle.timestamp
        self._bar_version += 1

    def set_portfolio(self, portfolio: PortfolioSnapshot | None) -> None:
        """Tell the scanner what the book currently holds.

        Without this, a scan is a vacuum: it cannot tell a fresh entry from
        one that doubles a position the account is already maxed into.  The
        portfolio is not used to *filter* results — the caller decides what
        to do with a candidate, and hiding one is not this engine's call —
        but every result comes back annotated with what is already held, so
        the decision has the context it needs.

        The stored object is copied, so a snapshot the caller keeps mutating
        cannot change what a cached result was annotated with.  A closed
        position is dropped: it is not a holding, and leaving flat symbols in
        would report the book as holding something it has exited.

        Setting the same book twice is a no-op for the cache: the snapshot's
        content is in the key, so an identical rebuild produces an identical
        key and still hits.
        """
        self._portfolio = _copy_portfolio(portfolio)

    @property
    def portfolio(self) -> PortfolioSnapshot | None:
        """The portfolio context results are annotated against."""
        return self._portfolio

    @property
    def bar_version(self) -> int:
        """Counter bumped by :meth:`consume` on every streamed bar."""
        return self._bar_version

    @property
    def scan_coverage(self) -> dict[str, Any]:
        """How much of the universe the last *executed* scan could read.

        Keys: ``instruments`` (the size of the universe it walked),
        ``with_data`` (entries whose series held at least one bar),
        ``without_data`` (the rest), ``reads_failed`` (entries whose provider
        read raised — a subset of ``without_data`` counted per entry, the same
        way the others are, unless the stream carried bars for them), and
        ``symbols_without_data`` / ``symbols_read_failed`` naming up to
        ``_COVERAGE_PREVIEW`` of each, with ``symbols_truncated`` saying whether
        a list was cut.  Counts are always exact and always per entry; the lists
        are a preview of distinct symbols.  ``matched`` is how many instruments
        cleared the conditions, which can exceed what the caller was served:
        :meth:`run` returns at most ``definition.limit`` of them.
        ``decision_clock`` is the instant the scan read its bars at, as an ISO
        string; ``None`` means there was no anchor at all — neither an explicit
        ``as_of`` nor a streamed bar — which a strict scan refuses before it
        reaches a caller.

        A scan served from the result cache does not recompute it, so on a hit
        this describes the run that filled the entry.  That is the same scan
        (the cache key carries the universe, the anchor and the bar version)
        unless another definition was scanned in between, which is why the
        route that reports coverage builds one engine per request.
        """
        return dict(self._scan_coverage)

    def invalidate_cache(self) -> int:
        """Drop every cached scan. Returns how many entries were removed."""
        return self._cache.invalidate()

    @property
    def cache_hits(self) -> int:
        return self._cache.hits

    @property
    def cache_misses(self) -> int:
        return self._cache.misses

    @property
    def throttled_calls(self) -> int:
        """Provider reads the rate limit actually delayed."""
        return self._limiter.throttled_calls

    def run(
        self,
        definition: ScannerDefinition,
        *,
        correlation_id: str | None = None,
    ) -> list[ScannerResult]:
        """Evaluate all conditions and return the ranked matches.

        An instrument that matched nothing is not returned: a scan whose
        result set is the whole universe is indistinguishable from a scan that
        found candidates everywhere, which is how an unwarmed indicator used
        to report success.  A definition with no conditions has nothing to
        match, so every instrument is returned.

        A repeat of the same scan against unchanged state is served from the
        result cache; see :meth:`_cache_key` for what makes a repeat
        legitimate.  Request-specific metadata (``correlation_id``) is stamped
        on every returned result, including cache hits.

        The reply is bounded by ``definition.limit`` — the number the screen
        declares and the number the route shows the operator.  A declared
        ``rank_by`` this evaluator does not implement is refused rather than
        answered with the score ordering (see :class:`ScannerRankUnavailableError`).
        """
        ranked = self._ranked(definition, correlation_id=correlation_id)
        return ranked[: definition.limit]

    def _ranked(
        self,
        definition: ScannerDefinition,
        *,
        correlation_id: str | None = None,
    ) -> list[ScannerResult]:
        """The whole ranked scan, un-sliced: what ``run`` bounds and ``top`` slices."""
        from tradex_strategy.core.spec_validator import validate_scanner_definition

        problems = validate_scanner_definition(definition)
        if problems:
            raise ValueError(
                "invalid scanner definition: " + "; ".join(problems)
            )
        if definition.rank_by != "score":
            raise ScannerRankUnavailableError(
                "this evaluator implements the score ranking only: the screen "
                f"declared rank_by={definition.rank_by!r}, and answering that "
                "with the score ordering would be a substitution the reply "
                "cannot show"
            )

        key = self._cache_key(definition, definition.timeframe)
        cached = self._cache.get(key)
        if cached is not None:
            return [self._with_correlation_id(r, correlation_id) for r in cached]
        results = self._scan(definition, correlation_id=correlation_id)
        self._cache.set(key, results)
        return [self._with_correlation_id(r, correlation_id) for r in results]

    def _scan(
        self,
        definition: ScannerDefinition,
        *,
        correlation_id: str | None = None,
    ) -> list[ScannerResult]:
        conditions = definition.conditions
        needed_bars = warmup_bars(conditions)
        self._size_buffers(needed_bars)
        clock = self._decision_clock()
        if self._require_decision_clock and clock is None:
            raise ScannerClockUnavailableError(
                "the scan has no decision clock: it was given neither an "
                "explicit as_of nor a streamed bar to anchor its window to, "
                "so no bar could be read at all"
            )
        self._bars_read = 0
        self._failed_reads = []
        universe = list(definition.universe)
        if self._require_decision_clock and not universe:
            self._scan_coverage = _coverage(
                instruments=0, with_data=0, without_data=[], reads_failed=[], matched=0, clock=clock
            )
            raise ScannerUniverseUnavailableError(
                "the scan has no universe to examine: the definition names 0 "
                "instruments, so nothing was read and an empty result would be "
                "the statement 'no instrument matched' about a screen that "
                "looked at nothing (decision clock "
                f"{clock.isoformat() if clock else 'unavailable'})"
            )
        with_data = 0
        without_data: list[str] = []
        results: list[tuple[ScannerResult, str | None]] = []
        for instrument in universe:
            series = self._history(instrument, definition.timeframe, required_bars=needed_bars)
            self._bars_read += len(series.candles)
            if series.candles:
                with_data += 1
            else:
                without_data.append(_instrument_key(instrument))
            result = self._evaluate(instrument, series, conditions)
            if conditions and not result.matched_conditions:
                continue
            as_of = _series_as_of(series)
            results.append((result, as_of))
        # ``_failed_reads`` is one entry per read, not a key set: a universe may
        # name one symbol twice (the C03 note below documents two records
        # sharing a symbol), and a distinct-key count sitting beside entry
        # counts makes ``without_data - reads_failed`` a claim about the market
        # that no scan established.  The name preview stays de-duplicated, so
        # only the number changes what it counts.
        failed_entries = len(self._failed_reads)
        reads_failed = sorted(set(self._failed_reads))
        self._scan_coverage = _coverage(
            instruments=len(universe),
            with_data=with_data,
            without_data=without_data,
            reads_failed=reads_failed,
            reads_failed_count=failed_entries,
            matched=len(results),
            clock=clock,
        )
        if self._require_decision_clock and self._bars_read == 0:
            # Per instrument, not in total: a scan that read no bars anywhere
            # is either a window the market has nothing in, or a set of reads
            # that failed.  Those are different statements about different
            # things (the window vs. this process's dependency), and the
            # caller's status code depends on which one it is being told.
            at_or_before = (
                clock.isoformat() if clock else "the decision instant"
            )
            if reads_failed:
                silent = [s for s in without_data if s not in set(reads_failed)]
                raise ScannerProviderUnavailableError(
                    "the scan could not read its market data: the provider "
                    f"history read failed for {failed_entries} of "
                    f"{len(universe)} instrument(s) and no bar arrived for any "
                    f"instrument at or before {at_or_before} "
                    f"(read failed: {_name_preview(reads_failed)}"
                    + (
                        f"; empty without a failing read: {_name_preview(silent)}"
                        if silent
                        else ""
                    )
                    + ")"
                )
            raise ScannerDataUnavailableError(
                "no market data for the requested window: the scan read no "
                f"bars for {len(universe)} instrument(s) at or before "
                f"{at_or_before} (empty: {_name_preview(without_data)})"
            )
        # C03: the score is the primary key and the immutable instrument id is
        # the final tie-break.  ``instrument.symbol`` is the display field, and
        # two records can share one (a provider spelling and its canonical
        # form); sorting on it left those tied and their order was whatever
        # order the caller listed the universe in.
        results.sort(
            key=lambda item: (
                -item[0].score,
                str(item[0].instrument.instrument_id),
            )
        )
        ranked = [
            ScannerResult(
                instrument=r.instrument,
                score=r.score,
                matched_conditions=r.matched_conditions,
                indicator_values=r.indicator_values,
                rank=i + 1,
                metadata=self._pipeline_metadata(
                    r,
                    definition=definition,
                    as_of=as_of,
                    correlation_id=correlation_id,
                ),
            )
            for i, (r, as_of) in enumerate(results)
        ]
        return ranked

    @staticmethod
    def _with_correlation_id(
        result: ScannerResult, correlation_id: str | None
    ) -> ScannerResult:
        if correlation_id is None and "correlation_id" in result.metadata:
            return result
        if result.metadata.get("correlation_id") == correlation_id:
            return result
        return ScannerResult(
            instrument=result.instrument,
            score=result.score,
            matched_conditions=list(result.matched_conditions),
            indicator_values=dict(result.indicator_values),
            rank=result.rank,
            metadata={**result.metadata, "correlation_id": correlation_id},
        )

    def _pipeline_metadata(
        self,
        result: ScannerResult,
        *,
        definition: ScannerDefinition,
        as_of: str | None,
        correlation_id: str | None,
    ) -> dict[str, Any]:
        metadata = self._annotate(result)
        mode = getattr(definition, "mode", "scan")
        if not isinstance(mode, str) or not mode.strip():
            mode = "scan"
        metadata["as_of"] = as_of
        metadata["source"] = "scanner_engine"
        metadata["correlation_id"] = correlation_id
        metadata["mode"] = mode
        return metadata

    def _cache_key(
        self,
        definition: ScannerDefinition,
        # Kept for backward-compatible single-arg callers; run() passes definition.timeframe.
        timeframe: Timeframe = Timeframe.D1,
    ) -> str:
        """Digest of everything that can change what this scan returns.

        Enumerated, with the reason each is in:

        ``universe``  the set of instruments evaluated
        ``conditions``  name/params/operator/threshold per condition — the
            whole of what is being tested
        ``window_days``  the span the snapshot path asks the provider for, so
            a 5-day scan cannot be served a 30-day scan's answer
        ``timeframe``   the bars are read at — the definition's
            declared timeframe, named rather than assumed so
            changing it cannot silently widen the key
        ``bar_version``  bumped by ``consume``.  This is the invalidation
            rule for streamed data: it makes a pre-bar entry unreachable, so
            a new D1 bar never serves a pre-close answer.
        ``anchor``  the snapshot window's end (explicit ``as_of`` or latest
            bar time), so two snapshots anchored at different bar times
            can never share an entry.  It is the anchor normalized to IST
            wall clock, so the two spellings of one instant — an aware
            value and its naive IST equivalent — are one anchor and share
            one entry.
        ``portfolio``  the book's *content*.  This is the invalidation rule
            for holdings: a different book is a different digest and must
            miss; an identical one is the same digest and must hit, which is
            what makes the cache survive a caller that re-reads the book on
            every request.  Only what the annotations actually read is
            hashed — instrument key and quantity — not the whole snapshot,
            so an account-equity tick that changes nothing a result reports
            does not invalidate the scan.

        Deliberately **not** in the key: the analytics engine instance, the
        market provider instance, the limiter, and the buffer contents.  The
        first three are construction detail that does not change an answer,
        and the fourth is already represented by ``data_version``, which
        ``consume`` bumps on every append — putting the bars in the key as
        well would just hash every bar of a 500-symbol universe on every
        request to learn something the counter already says.

        The TTL is the backstop for the one case a key cannot express: the
        snapshot path's window is anchored to the latest streamed bar, so
        with no new bar streamed the key is identical while the data
        underneath moves on.
        """
        return _fingerprint(
            {
                "universe": [_instrument_key(i) for i in definition.universe],
                "conditions": [
                    [c.name, c.params, c.operator, c.threshold] for c in definition.conditions
                ],
                "window_days": self._window_days,
                "timeframe": str(timeframe),
                "bar_version": self._bar_version,
                "anchor": str(self._decision_clock()),
                "portfolio": _portfolio_key(self._portfolio),
            }
        )

    def top(self, definition: ScannerDefinition, limit: int = 20) -> list[ScannerResult]:
        """Return the top-*limit* results from the ranked scan.

        *limit* is the caller's number and overrides ``definition.limit``, which
        is what bounds :meth:`run`.  Both read the same ranked scan, so the two
        cannot disagree about what Top N means or about the order it comes in.
        """
        return self._ranked(definition)[:limit]

    def screen(
        self,
        spec: ScreenSpec,
        universe: Iterable[Any],
        timeframe: Timeframe = Timeframe.D1,
    ) -> list[ScannerResult]:
        """Evaluate a declarative ``ScreenSpec``: filter, rank, keep Top ``spec.top_n``.

        Features are read as ``calculation_id`` (an indicator name, ``close``
        included) with ``parameters``; an unwarmed feature is unknown and fails
        any predicate that reads it. Order is the lexicographic ``rank_terms``
        (unknown last), then the immutable instrument id, so Top N is by score
        and never by name. ``ScannerResult.score`` is the first rank term's value.

        shortcut: one *timeframe* for every feature (``FeatureDefinition.timeframe``
        and ``input_field`` are not consulted); upgrade when a screen mixes timeframes.
        """
        feats = {f.feature_id: f for f in spec.feature_definitions}
        needed = max(f.lookback for f in feats.values())
        self._size_buffers(needed)
        rows: list[tuple[Any, dict[str, float | None]]] = []
        for instrument in universe:
            series = self._history(instrument, timeframe, required_bars=needed)
            values = {
                fid: self._value(series, f.calculation_id, dict(f.parameters))
                for fid, f in feats.items()
            }
            if _screen_passes(spec.expression, values):
                rows.append((instrument, values))

        def key(row: tuple[Any, dict[str, float | None]]) -> tuple[Any, ...]:
            parts: list[Any] = []
            for term in spec.rank_terms:
                v = row[1].get(term.feature_id)
                sign = -1.0 if term.direction is RankDirection.DESCENDING else 1.0
                parts.append((v is None, 0.0 if v is None else sign * v))
            return (*parts, str(row[0].instrument_id))

        rows.sort(key=key)
        first = spec.rank_terms[0].feature_id
        return [
            ScannerResult(
                instrument=inst,
                score=float(vals[first]) if vals.get(first) is not None else 0.0,  # type: ignore[arg-type]
                matched_conditions=[spec.id],
                indicator_values={k: float(v) for k, v in vals.items() if v is not None},
                rank=i + 1,
            )
            for i, (inst, vals) in enumerate(rows[: spec.top_n])
        ]

    # -- internals ---------------------------------------------------------------

    def _history(
        self,
        instrument: Any,
        timeframe: Timeframe = Timeframe.D1,
        *,
        required_bars: int = 0,
    ) -> HistoricalSeries:
        """History for (instrument, timeframe), from buffer or provider.

        Streaming first: the (instrument, timeframe) buffer serves the scan
        directly when it alone meets *required_bars* — the warmup the
        definition's conditions need — so a warm scan makes no provider
        call.  Below warmup the provider is asked for *matching-timeframe*
        history ending at bar time, and the two are merged (provider bars
        before the buffer's tail, de-duplicated by timestamp); history
        replaces nothing the stream already said.

        The provider window ends at the latest streamed bar timestamp,
        never at the wall clock (X7): in replay a wall-clock window serves
        bars from the future relative to the bar being scanned.  While no
        bar has streamed there is no bar time to anchor to, so the snapshot
        path fetches nothing and returns an empty series — the same scan
        in replay is then a pure function of the bars fed.

        **Every** source of bars is bounded by the decision instant, the
        warm buffer included (F19).  A bar stamped after the decision
        instant is not in the past of that decision, wherever it came
        from: serving it from the buffer while the provider path filters
        it out would make the same question have two answers depending on
        which path happened to serve it.
        """
        buf = self._buffers.get(_buffer_key(instrument, timeframe))
        buffered = list(buf) if buf else []
        clock = self._decision_clock()
        if clock is not None:
            # The warm buffer is a source of bars like any other: a bar
            # stamped after the decision instant must not reach the
            # decision, however it arrived.
            buffered = [c for c in buffered if within_decision_clock(c, clock)]
        if buffered and len(buffered) >= required_bars:
            return HistoricalSeries(
                instrument=instrument,
                timeframe=timeframe,
                candles=buffered,
                start=buffered[0].timestamp,
                end=buffered[-1].timestamp,
            )
        anchor = self._anchor()
        if anchor is None:
            return HistoricalSeries(
                instrument=instrument,
                timeframe=timeframe,
                candles=buffered,
                start=buffered[0].timestamp if buffered else datetime.min,
                end=buffered[-1].timestamp if buffered else datetime.min,
            )
        # Snapshot fallback — short or empty buffer; hit the market provider.
        # This is the scanner's only outbound path, so this is the only place
        # the rate limit has to sit.  Paced *before* the call, not after, so
        # the throttled read is the one that waits.
        end = anchor
        start = end - timedelta(days=self._window_days)
        if self._limiter.min_interval > 0.0:
            # ``acquire`` blocks until the slot is free; it cannot fail.  If
            # a future limiter could refuse, refusing here raises inside the
            # ``SDKError`` handler below and degrades that one symbol to an
            # empty series, which is the contract the snapshot path already
            # has for a provider read that raises.
            self._limiter.acquire()
        try:
            # Class-level lookup only: a plain ``getattr`` on the instance
            # auto-creates the attribute on duck-typed test doubles
            # (MagicMock brokers), which would take this branch and read an
            # empty mock result instead of ``history()``.
            causal = getattr(type(self._market), "history_causal", None)
            if callable(causal) and timeframe is not Timeframe.W1:
                # Served scan read: the C01 door, so the bar forming at the
                # decision instant is not admitted (R16).
                fetched = self._market.history_causal(instrument, timeframe, start, end)
            else:
                fetched = self._market.history(instrument, timeframe, start, end)
        except (SDKError, NotImplementedError, OSError):
            # ``NotImplementedError`` is not an ``SDKError``: the paper broker
            # raises ``PaperHistoryNotImplemented`` (C5d) rather than fabricate
            # an empty series, which is right for a caller that would
            # otherwise read "no data" as "the market was shut". A screener is
            # a different kind of caller — it asks "does anything score here?"
            # and an empty answer is a legitimate one, not a wrong window. So
            # the refusal is absorbed here and degrades that one symbol to the
            # bars already buffered, which is the same contract the SDKError
            # branch already had. Raw ``OSError`` transport failures (a
            # ``TimeoutError``/``ConnectionError`` from a POST history read)
            # degrade the same way instead of crashing the whole scan.
            #
            # Absorbed, not forgotten: the read is recorded as a *failed read*
            # so the scan that asked for it can say so.  Degrading one symbol is
            # right; describing the whole window as empty because a third of it
            # raised is not.  One entry per read, because the scan's other
            # counters are per entry (see :meth:`_scan`).
            self._failed_reads.append(_instrument_key(instrument))
            return HistoricalSeries(
                instrument=instrument,
                timeframe=timeframe,
                candles=buffered,
                start=buffered[0].timestamp if buffered else start,
                end=buffered[-1].timestamp if buffered else end,
            )
        fetched_candles = [
            c
            for c in (fetched.candles or [])
            if c.timeframe is timeframe
            and clock is not None
            and within_decision_clock(c, clock)
        ]
        # Merged on the IST wall clock, so a provider bar and a streamed bar
        # are ordered by the instant they describe, not by the spelling of
        # their timestamps.
        tail_start = bar_wall_time(buffered[0]) if buffered else None
        merged = [
            c
            for c in fetched_candles
            if tail_start is None
            or (
                bar_wall_time(c) is not None
                and bar_wall_time(c) < tail_start  # type: ignore[operator]
            )
        ] + buffered
        merged.sort(key=lambda c: bar_wall_time(c) or datetime.min)
        # Same bar count as the streamed path, which a full buffer holds at
        # exactly ``_buffer_cap`` bars: recursive indicators (RSI, EMA) depend on
        # how much history they were given, so the two paths must be given the
        # same amount (R16). shortcut: this equalizes, it does not converge;
        # a per-indicator warmup declaration (analytics lane) is the real fix.
        merged = merged[-self._buffer_cap :]
        return HistoricalSeries(
            instrument=instrument,
            timeframe=timeframe,
            candles=merged,
            start=merged[0].timestamp if merged else start,
            end=merged[-1].timestamp if merged else end,
        )

    def _annotate(self, result: ScannerResult) -> dict[str, Any]:
        """Attach portfolio context to one result.

        ``held_quantity`` is the signed quantity the book already carries in
        this instrument (0 when flat, negative when short) and
        ``in_portfolio`` says whether that is a real position.  Both are
        reported per result rather than as one book-level total because the
        question a screener is actually asked is "do I already own this?".

        With no portfolio supplied this returns the empty dict the result
        already had, so an engine that is never told about the book behaves
        exactly as it did before.
        """
        portfolio = self._portfolio
        if portfolio is None:
            return result.metadata
        held = _held_quantity(portfolio, result.instrument)
        return {
            **result.metadata,
            "held_quantity": held,
            "in_portfolio": held != 0,
        }

    def _evaluate(
        self,
        instrument: Any,
        series: HistoricalSeries,
        conditions: list[Condition],
    ) -> ScannerResult:
        # Identity is normalized name + parameters (Finding 9): two
        # conditions on the same indicator with different params — SMA(20)
        # and SMA(50) — are distinct computations and must never collapse
        # onto one shared value.  Keys are disambiguated only where a name
        # repeats with different params, so a single-parameterization scan
        # keeps its legacy output keys (``sma``, not ``sma_period_20``).
        keys = _condition_keys(conditions)
        values: dict[str, float | None] = {}
        for cond, key in zip(conditions, keys, strict=True):
            if key not in values:
                values[key] = self._value(series, cond.name, cond.params)
        # Score counts each condition once: exact-duplicate conditions are
        # rejected by the validator before this runs, and same-identity
        # conditions with different thresholds are separate tests of one
        # value.  ``matched_conditions`` lists each identity once, so a
        # repeated name can never inflate either the list or the score
        # (Report 2 X8).
        matched: list[str] = []
        matched_count = 0
        for cond, key in zip(conditions, keys, strict=True):
            if self._matches(cond, values.get(key)):
                matched_count += 1
                if key not in matched:
                    matched.append(key)
        score = matched_count / len(conditions) if conditions else 1.0
        return ScannerResult(
            instrument=instrument,
            score=score,
            matched_conditions=matched,
            # An unwarmed indicator is unknown, not 0.0.  It is left out of
            # the values rather than reported as a number, because 0.0 is a
            # value that passes a "below" threshold: an unwarmed ``rsi`` read
            # as 0.0 matched every instrument in the universe.
            indicator_values={k: float(v) for k, v in values.items() if v is not None},
            rank=0,  # assigned in _scan, after the sort
        )

    def _value(self, series: HistoricalSeries, name: str, params: dict[str, Any]) -> float | None:
        """Tail value of *name*, or ``None`` when it has not warmed up.

        ``None`` means unknown, and unknown must never be handed to a
        threshold comparison — ``_matches`` treats it as no match.
        """
        if not series.candles:
            return None
        if name == "close":
            return float(series.candles[-1].ohlc.close.value)
        # Raw-values surface: signed indicators (roc, macd) are legitimate
        # condition inputs but cannot ride the Price-typed close of a
        # HistoricalSeries. Prefer indicator_values when the engine provides
        # it; fall back to close-wrapping for engines that only implement the
        # base protocol (their price-ranged indicators still work).
        get_values = getattr(self._analytics, "indicator_values", None)
        if callable(get_values):
            values = cast(
                "list[float | None]",
                get_values(series, name, **params),
            )
            tail = next((v for v in reversed(values) if v is not None), None)
            return None if tail is None else float(tail)
        indicator = cast(HistoricalSeries, self._analytics.indicator(series, name, **params))
        if not indicator.candles:
            return None
        return float(indicator.candles[-1].ohlc.close.value)

    @staticmethod
    def _matches(cond: Condition, value: float | None) -> bool:
        if value is None or cond.threshold is None:
            return False
        op = _OPS.get(cond.operator)
        if op is None:
            return False
        return bool(op(value, cond.threshold))


def _screen_passes(node: ScreenExpression, values: Mapping[str, float | None]) -> bool:
    if node.kind == "all":
        return all(_screen_passes(c, values) for c in node.children)
    if node.kind == "any":
        return any(_screen_passes(c, values) for c in node.children)
    v = values.get(node.feature_id or "")
    if v is None:
        return False
    lo = float(node.bounds[0])
    op = node.operator
    if op is PredicateOperator.BETWEEN:
        return lo <= v <= float(node.bounds[1])
    return {
        PredicateOperator.GT: v > lo, PredicateOperator.GTE: v >= lo,
        PredicateOperator.LT: v < lo, PredicateOperator.LTE: v <= lo,
        PredicateOperator.EQ: v == lo,
    }[op]  # type: ignore[index]


def _series_as_of(series: HistoricalSeries) -> str | None:
    """Deterministic as-of marker derived from data, not wall clock."""
    if series.candles:
        return series.candles[-1].timestamp.isoformat()
    return None


def _instrument_key(instrument: Any) -> str:
    """Stable hashable key for per-instrument buffer lookup."""
    return getattr(instrument, "symbol", None) or str(instrument)


def _coverage(
    *,
    instruments: int,
    with_data: int,
    without_data: list[str],
    reads_failed: list[str],
    reads_failed_count: int | None = None,
    matched: int,
    clock: datetime | None,
) -> dict[str, Any]:
    """One scan's per-instrument read outcome, as :attr:`...scan_coverage` reports it.

    Every count here is per universe *entry*, which is the only way they can be
    compared: ``without_data`` counts every entry that ended the scan holding no
    bar, whatever the reason, and ``reads_failed`` is the subset of those entries
    whose provider read raised (a symbol whose read failed but whose stream
    carried bars lands in ``with_data`` and still shows here).  A universe that
    lists one symbol twice contributes two entries, so a universe of two copies
    of a dead name says ``without_data: 2, reads_failed: 2``, not ``1``.  A
    caller that needs "the scan was fully answerable" asks for
    ``without_data == 0``; one that needs "the scan was not the market's fault"
    asks for ``reads_failed == 0``; ``without_data - reads_failed`` is then the
    entries that came back empty for market reasons, which is the subtraction the
    property docstring points a caller at.

    ``reads_failed_count`` is that per-entry number; it defaults to the
    de-duplicated ``len(reads_failed)`` for a caller that has no entry count to
    give.  The ``symbols_read_failed`` preview and ``symbols_truncated`` always
    describe distinct keys, so they stay de-duplicated whatever the count says.

    ``matched`` is how many instruments cleared the conditions *in the scan*,
    which is not how many rows the caller was served: :meth:`ScannerEngine.run`
    returns at most ``definition.limit`` of them.  A reply of 20 rows whose
    coverage says ``matched: 489`` is a truncated answer; ``matched == 20`` is
    the whole answer.  Without that difference on the wire a client cannot tell
    a screen that found 20 from one that found 489 and showed the top 20.
    """
    return {
        "instruments": instruments,
        "with_data": with_data,
        "without_data": len(without_data),
        "reads_failed": len(reads_failed) if reads_failed_count is None else reads_failed_count,
        "symbols_without_data": list(without_data[:_COVERAGE_PREVIEW]),
        "symbols_read_failed": list(reads_failed[:_COVERAGE_PREVIEW]),
        "matched": matched,
        "symbols_truncated": (
            len(without_data) > _COVERAGE_PREVIEW or len(reads_failed) > _COVERAGE_PREVIEW
        ),
        "decision_clock": clock.isoformat() if clock is not None else None,
    }


def _blank_coverage() -> dict[str, Any]:
    """Coverage before any scan has run: nothing was asked and nothing was read."""
    return _coverage(
        instruments=0, with_data=0, without_data=[], reads_failed=[], matched=0, clock=None
    )


def _name_preview(symbols: list[str]) -> str:
    """Up to ``_COVERAGE_PREVIEW`` names, then a count of what was cut."""
    shown = ", ".join(symbols[:_COVERAGE_PREVIEW])
    hidden = len(symbols) - len(symbols[:_COVERAGE_PREVIEW])
    return shown if not hidden else f"{shown}, ... (+{hidden} more)"


def _buffer_key(instrument: Any, timeframe: Timeframe) -> tuple[str, Timeframe]:
    """Buffer identity: instrument *and* timeframe (Finding 8)."""
    return (_instrument_key(instrument), timeframe)


def _condition_identity(cond: Condition) -> tuple[str, tuple[tuple[str, Any], ...]]:
    """Normalized (name, params) identity of one condition's computation.

    Params are sorted by key so dict order can never split one identity
    into two (or merge two into one).  Values are compared by equality
    upstream; only hashability is needed here, via the frozenset in
    :func:`_condition_keys`.
    """
    return (cond.name, tuple(sorted((cond.params or {}).items())))


def _condition_keys(conditions: list[Condition]) -> list[str]:
    """Output key per condition: the bare name, disambiguated on collision.

    A name used with a single parameterization keeps its legacy key
    (``sma``) — that is what every existing consumer reads.  A name used
    with several keeps each distinct: ``sma_period_20``, ``sma_period_50``,
    so SMA(20) and SMA(50) can never overwrite one another whatever order
    the conditions arrive in (Finding 9).  Same name + same params share
    one key (one computation, possibly several threshold tests).
    """
    by_identity: dict[tuple[str, tuple[tuple[str, Any], ...]], str] = {}
    names_with_params: set[str] = set()
    seen_params_by_name: dict[str, list[tuple[tuple[str, Any], ...]]] = {}
    for cond in conditions:
        params_key = tuple(sorted((cond.params or {}).items()))
        seen_params_by_name.setdefault(cond.name, [])
        if params_key not in seen_params_by_name[cond.name]:
            seen_params_by_name[cond.name].append(params_key)
    for name, param_sets in seen_params_by_name.items():
        if len(param_sets) > 1:
            names_with_params.add(name)
    keys: list[str] = []
    taken: set[str] = set()
    for cond in conditions:
        identity = _condition_identity(cond)
        if identity in by_identity:
            keys.append(by_identity[identity])
            continue
        if cond.name not in names_with_params:
            key = cond.name
        else:
            parts = [str(cond.name)]
            for param_name, param_value in sorted((cond.params or {}).items()):
                parts.append(f"{param_name}_{param_value}")
            key = "_".join(parts)
        if key in taken:
            # Distinct identities rendering to one key (e.g. a literal
            # ``sma_period_20`` condition besides SMA(20)): suffix until
            # unique rather than silently merging two computations.
            suffix = 2
            base = key
            while key in taken:
                key = f"{base}_{suffix}"
                suffix += 1
        taken.add(key)
        by_identity[identity] = key
        keys.append(key)
    return keys


def _portfolio_key(portfolio: PortfolioSnapshot | None) -> Any:
    """The part of *portfolio* that can change a result.

    Deliberately narrower than the snapshot: the annotations read only the
    per-instrument held quantity, so that is all that is keyed.  Hashing
    the whole ``PortfolioSnapshot`` would fold in account equity and
    unrealized P&L, which move on every mark and would invalidate the scan
    on every request for a field no result reports — the too-wide key.

    Sorted so the order positions arrive in (broker order is not stable)
    cannot itself cause a miss.
    """
    if portfolio is None:
        return None
    return sorted(
        (
            _instrument_key(p.instrument),
            str(getattr(p.instrument, "exchange", "")),
            str(p.quantity.value),
        )
        for p in portfolio.positions
    )


def _held_quantity(portfolio: PortfolioSnapshot, instrument: Any) -> float:
    """Signed quantity the book holds in *instrument*; 0 when flat.

    Matched on ``(exchange, symbol)``, not on object identity: the scan's
    universe and the OMS cache each build their own ``Equity``, so an
    identity match would report every position as "not held" — the same
    class of bug the instrument key above already avoids for buffers.
    """
    key = _instrument_key(instrument)
    exchange = getattr(instrument, "exchange", None)
    for position in portfolio.positions:
        if _instrument_key(position.instrument) != key:
            continue
        held_exchange = getattr(position.instrument, "exchange", None)
        if (
            exchange is not None
            and held_exchange is not None
            and held_exchange != exchange
        ):
            continue
        return float(position.quantity.value)
    return 0.0


def _copy_portfolio(portfolio: PortfolioSnapshot | None) -> PortfolioSnapshot | None:
    """Copy *portfolio*, dropping positions with no quantity.

    A copy, because the engine holds this across cached results: a caller
    mutating the list it passed in must not retroactively change what an
    already-cached result was annotated with.

    Flat positions are dropped rather than kept.  A closed position in a
    broker's holdings response has a zero quantity, and reporting it would
    make ``in_portfolio`` true for a symbol the book exited — the scan
    would then be telling a user they hold something they do not.
    """
    if portfolio is None:
        return None
    return PortfolioSnapshot(
        positions=[p for p in portfolio.positions if p.quantity.value != 0],
        account=portfolio.account,
    )


