"""Upstox REST client mixin - MarketDataMixin. """

from __future__ import annotations

import logging
from collections.abc import Sequence
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any, Protocol

from tradex_domain.enums import Timeframe
from tradex_domain.errors import CapabilityNotSupportedError, SDKError
from tradex_domain.instruments import Instrument, Option
from tradex_domain.market import OHLC, Candle, Depth, HistoricalSeries, Quote
from tradex_domain.market_calendar import IST
from tradex_domain.options import Expiry, OptionChain, OptionPair
from tradex_domain.value_objects import InstrumentId, Price

if TYPE_CHECKING:
    from tradex_brokers.upstox._facade import UptoxFacade


from tradex_brokers.common.option_legs import greeks_block, opt_float, option_leg
from tradex_brokers.common.provider_common import (
    as_price,
    parse_date,
    parse_timestamp,
    provider_key,
    require_success,
    unwrap_data,
)

log = logging.getLogger(__name__)

_UPSTOX_MAX_BATCH_SIZE = 500


def _validated(body: object) -> object:
    """Reject failure bodies before parsing (never fabricate a zero quote).

    Upstox answers a rate-limited or WAF-blocked read with a 429/403 JSON body,
    which the row parsers would otherwise turn into ``Quote(ltp=0)`` — a
    success on the health surface and a zero price on the wire.
    """
    if isinstance(body, dict):
        require_success(body)
    return body


# ponytail: timeframe mappings single-sourced from domain/timeframe.py
def _unit_interval(value: str) -> tuple[str, str]:
    from tradex_domain.timeframe import upstox_unit_interval

    return upstox_unit_interval(value)


def _target_timeframe(value: str) -> Timeframe:
    from tradex_domain.timeframe import to_timeframe

    try:
        return to_timeframe(value)
    except ValueError:
        return Timeframe.D1


def _candles_from_rows(
    rows: object,
    instrument: Instrument,
    timeframe: Timeframe,
    start: datetime,
    end: datetime,
) -> list[Candle]:
    """Parse Upstox candle rows (``[ts, o, h, l, c, v, oi]``) into ``Candle``s.

    A row that cannot produce a real candle — wrong shape, missing OHLCV,
    unparseable timestamp — is skipped and counted, never zero-filled: a
    fabricated 0-OHLCV bar passes timestamp-only coverage checks downstream
    and lands in the lake indistinguishable from a real session.
    """
    from tradex_domain import make_candle

    candles: list[Candle] = []
    skipped = 0
    for row in rows if isinstance(rows, list) else []:
        # [ts, o, h, l, c, v, (oi)]: all six leading fields are required.
        if (
            not isinstance(row, list)
            or len(row) < 6
            or any(row[i] is None for i in range(1, 6))
        ):
            skipped += 1
            continue
        try:
            timestamp = parse_timestamp(row[0])
        except SDKError:
            skipped += 1
            continue
        candles.append(
            make_candle(
                instrument,
                timeframe,
                open=row[1],
                high=row[2],
                low=row[3],
                close=row[4],
                volume=row[5],
                timestamp=timestamp,
            )
        )
    if skipped:
        log.warning(
            "upstox history: skipped %d malformed candle row(s) for %s",
            skipped, instrument.instrument_id,
        )
    return candles


def _aware_utc(value: datetime) -> datetime:
    """Normalize a timestamp for window comparison (all comparisons in UTC).

    Aware values (``+05:30`` strings, UTC epoch) convert to UTC. Naive values
    are pinned to IST — the domain convention for naive timestamps
    (``candle_epoch``: naive = IST) and the same reading ``history()``'s
    routing already gives naive bounds — so a naive bound/candle compares
    against aware ones instead of raising ``TypeError`` or silently shifting
    the window by 5.5 hours.
    """
    if value.tzinfo is None:
        return value.replace(tzinfo=IST).astimezone(UTC)
    return value.astimezone(UTC)


def _clip_to_window(
    series: HistoricalSeries, start: datetime, end: datetime
) -> HistoricalSeries:
    """Drop candles outside ``[start, end]`` (inclusive), keeping the window.

    The intraday endpoint takes no window and the historical endpoint only
    takes dates, so neither can be trusted to honour intraday bounds: a
    09:15–10:00 request would otherwise return candles up to the current
    time — lookahead the caller cannot see from the series window it
    claims. Clipping here is the one place both paths converge.
    """
    lo = _aware_utc(start)
    hi = _aware_utc(end)
    candles = [c for c in series.candles if lo <= _aware_utc(c.timestamp) <= hi]
    return HistoricalSeries(
        instrument=series.instrument,
        timeframe=series.timeframe,
        candles=candles,
        start=start,
        end=end,
    )


def _upstox_leg(leg: object) -> dict[str, object] | None:
    """Normalized option-chain leg dict (spec: greeks/IV exposure design)."""
    if not isinstance(leg, dict):
        return None
    raw_market = leg.get("market_data")
    market: dict[str, Any] = raw_market if isinstance(raw_market, dict) else leg
    raw_greeks = leg.get("option_greeks")
    if not isinstance(raw_greeks, dict):
        raw_greeks = leg.get("greeks")
    greeks: dict[str, Any] = raw_greeks if isinstance(raw_greeks, dict) else {}
    return option_leg(
        "upstox",
        {
            "ltp": opt_float(market.get("ltp", market.get("last_price"))),
            "oi": opt_float(market.get("oi")),
            "volume": opt_float(market.get("volume")),
            "previous_oi": opt_float(market.get("prev_oi")),
            "bid": opt_float(market.get("bid_price")),
            "ask": opt_float(market.get("ask_price")),
            "bid_qty": opt_float(market.get("bid_qty")),
            "ask_qty": opt_float(market.get("ask_qty")),
            "iv": opt_float(greeks.get("iv", market.get("iv", leg.get("iv")))),
            "greeks": greeks_block(greeks),
            "pop": opt_float(greeks.get("pop")),
        },
    )


class MarketDataMixin(Protocol):
    def ltp(self: UptoxFacade, instrument: Instrument) -> Price:
        """Last traded price via V3 GET /market-quote/ltp."""
        key = provider_key(self._registry, instrument.instrument_id)
        body = self._request(
            "GET", "/market-quote/ltp", host="v3", cache_read=True, params={"instrument_key": key})
        row = self._market_row(unwrap_data(_validated(body)), key)
        return (
            as_price(row.get("last_price", row.get("ltp")))
            if isinstance(row, dict)
            else as_price(None)
        )

    def ltp_batch(
        self: UptoxFacade, instruments: Sequence[Instrument]
    ) -> dict[InstrumentId, Price]:
        """Native multi-key LTP via GET /market-quote/ltp (chunked <=500)."""
        keys, key_map = self._resolve_batch_keys(instruments)
        result: dict[InstrumentId, Price] = {}
        for start in range(0, len(keys), _UPSTOX_MAX_BATCH_SIZE):
            chunk = keys[start : start + _UPSTOX_MAX_BATCH_SIZE]
            body = self._request(
                "GET", "/market-quote/ltp", host="v3", cache_read=True,
                params={"instrument_key": ",".join(chunk)})
            raw = unwrap_data(_validated(body))
            if not isinstance(raw, dict):
                continue
            for row in raw.values():
                if not isinstance(row, dict):
                    continue
                instrument = key_map.get(str(row.get("instrument_token", "")))
                if instrument is None:
                    continue
                result[instrument.instrument_id] = as_price(
                    row.get("last_price", row.get("ltp"))
                )
        return result

    def quote_batch(
        self: UptoxFacade, instruments: Sequence[Instrument]
    ) -> dict[InstrumentId, Quote]:
        """Native multi-key quote via V3 GET /market-quote/quotes (chunked <=500).

        Uses V3 so ``prev_close_price`` is included alongside LTP, OHLC, and volume.
        """
        keys, key_map = self._resolve_batch_keys(instruments)
        result: dict[InstrumentId, Quote] = {}
        for start in range(0, len(keys), _UPSTOX_MAX_BATCH_SIZE):
            chunk = keys[start : start + _UPSTOX_MAX_BATCH_SIZE]
            body = self._request(
                "GET",
                "/market-quote/quotes",
                host="v3",
                cache_read=True,
                params={"instrument_key": ",".join(chunk)})
            raw = unwrap_data(_validated(body))
            if not isinstance(raw, dict):
                continue
            for row in raw.values():
                if not isinstance(row, dict):
                    continue
                instrument = key_map.get(str(row.get("instrument_token", "")))
                if instrument is None:
                    continue
                result[instrument.instrument_id] = self._quote_from_row(instrument, row)
        return result

    def get_ohlc(
        self: UptoxFacade, instruments: Sequence[Instrument], interval: str = "1d"
    ) -> dict[InstrumentId, OHLC]:
        """OHLC snapshot via GET /market-quote/ohlc (interval: 1d, I1, I30)."""
        keys, key_map = self._resolve_batch_keys(instruments)
        if len(keys) > _UPSTOX_MAX_BATCH_SIZE:
            raise ValueError(f"up to {_UPSTOX_MAX_BATCH_SIZE} instruments per OHLC request")
        body = self._request(
            "GET", "/market-quote/ohlc", cache_read=True,
            params={"instrument_key": ",".join(keys), "interval": interval})
        raw = unwrap_data(_validated(body))
        result: dict[InstrumentId, OHLC] = {}
        if not isinstance(raw, dict):
            return result
        for row in raw.values():
            if not isinstance(row, dict):
                continue
            instrument = key_map.get(str(row.get("instrument_token", "")))
            ohlc = row.get("ohlc")
            if instrument is None or not isinstance(ohlc, dict):
                continue
            result[instrument.instrument_id] = OHLC(
                open=as_price(ohlc.get("open")),
                high=as_price(ohlc.get("high")),
                low=as_price(ohlc.get("low")),
                close=as_price(ohlc.get("close")))
        return result

    def get_quote(self: UptoxFacade, instrument: Instrument) -> Quote:
        """Single quote via V3 GET /market-quote/quotes.

        V3 is the only version whose row carries ``prev_close_price``. It keys
        ``data`` by ``<EXCHANGE>:<SYMBOL>``, so :meth:`_market_row` matches the
        row on its ``instrument_token`` instead.
        """
        key = provider_key(self._registry, instrument.instrument_id)
        body = self._request(
            "GET", "/market-quote/quotes", host="v3", cache_read=True,
            params={"instrument_key": key})
        row = self._market_row(unwrap_data(_validated(body)), key)
        return self._quote_from_row(instrument, row)

    def depth(self: UptoxFacade, instrument: Instrument) -> Depth:
        """Market depth via GET /market-quote/quotes."""
        from tradex_domain import build_depth

        key = provider_key(self._registry, instrument.instrument_id)
        body = self._request(
            "GET", "/market-quote/quotes", cache_read=True, params={"instrument_key": key})
        row = self._market_row(unwrap_data(_validated(body)), key)
        depth_data = (
            row.get("depth", {})
            if isinstance(row, dict) and isinstance(row.get("depth"), dict)
            else {}
        )
        return build_depth(instrument, depth_data=depth_data)

    def _fetch_candles(
        self: UptoxFacade,
        instrument: Instrument,
        timeframe: Timeframe | str,
        path: str,
        label: str,
        *,
        start: datetime,
        end: datetime) -> HistoricalSeries:
        """Fetch and parse v3 candle rows into a ``HistoricalSeries``."""
        body = self._request("GET", path, host="v3", cache_read=True)
        raw = unwrap_data(_validated(body))
        rows = raw.get("candles", []) if isinstance(raw, dict) else []
        value = timeframe.value if isinstance(timeframe, Timeframe) else str(timeframe)
        target = _target_timeframe(value)
        candles = _candles_from_rows(rows, instrument, target, start, end)
        return HistoricalSeries(
            instrument=instrument, timeframe=target, candles=candles, start=start, end=end
        )

    def history(
        self: UptoxFacade,
        instrument: Instrument,
        timeframe: Timeframe | str,
        start: datetime,
        end: datetime) -> HistoricalSeries:
        """Historical candles via V3 GET /historical-candle/:key/:unit/:interval/:to/:from.

        Same-IST-day requests (start on today, IST) route to the
        ``/historical-candle/intraday/`` endpoint: Upstox's historical
        endpoint only publishes a day's candles after market close, so
        calling it intraday returns 0 candles even though the intraday
        endpoint serves them.
        """
        from tradex_domain.market_calendar import to_ist_naive

        start_ist = to_ist_naive(start) if start.tzinfo is not None else start
        end_ist = to_ist_naive(end) if end.tzinfo is not None else end
        today_ist = to_ist_naive(datetime.now(UTC)).date()
        if start_ist.date() >= today_ist:
            # The intraday endpoint serves the whole current day and takes
            # no window — clip to the requested [start, end].
            return _clip_to_window(
                self.intraday_candles(instrument, timeframe), start, end
            )
        key = provider_key(self._registry, instrument.instrument_id)
        value = timeframe.value if isinstance(timeframe, Timeframe) else str(timeframe)
        unit, interval = _unit_interval(value)
        path = f"/historical-candle/{key}/{unit}/{interval}/{end.date()}/{start.date()}"
        series = self._fetch_candles(
            instrument, timeframe, path, "Upstox history", start=start, end=end
        )
        if end_ist.date() < today_ist:
            return _clip_to_window(series, start, end)
        # The historical endpoint excludes the current session; the intraday
        # endpoint is the only source for today. Merge both for a multi-day
        # request that reaches into today (weekly intraday is unsupported).
        try:
            intraday = self.intraday_candles(instrument, timeframe)
        except ValueError:
            return _clip_to_window(series, start, end)
        merged = {candle.timestamp: candle for candle in series.candles}
        merged.update({candle.timestamp: candle for candle in intraday.candles})
        ordered = [merged[stamp] for stamp in sorted(merged)]
        # The intraday leg is a whole current day — clip the merged series
        # so today's later candles cannot leak past `end`.
        return _clip_to_window(
            HistoricalSeries(
                instrument=instrument,
                timeframe=series.timeframe,
                candles=ordered,
                start=start,
                end=end,
            ),
            start,
            end,
        )

    def intraday_candles(
        self: UptoxFacade,
        instrument: Instrument,
        timeframe: Timeframe | str) -> HistoricalSeries:
        """Current-day candles via V3 GET /historical-candle/intraday/:key/:unit/:interval."""
        key = provider_key(self._registry, instrument.instrument_id)
        value = timeframe.value if isinstance(timeframe, Timeframe) else str(timeframe)
        unit, interval = _unit_interval(value)
        if unit not in ("minutes", "hours", "days"):
            raise ValueError(f"unsupported intraday timeframe: {value!r}")
        now = datetime.now(UTC)
        path = f"/historical-candle/intraday/{key}/{unit}/{interval}"
        return self._fetch_candles(
            instrument, timeframe, path, "Upstox intraday", start=now, end=now
        )

    def get_option_chain(
        self: UptoxFacade,
        underlying: Instrument,
        expiry: date | str | None = None) -> OptionChain:
        """Option chain via GET /option/chain."""
        if expiry is None:
            raise CapabilityNotSupportedError(
                "Upstox option-chain requests require an explicit expiry"
            )
        key = provider_key(self._registry, underlying.instrument_id)
        params: dict[str, object] = {
            "instrument_key": key,
            "expiry_date": expiry.isoformat() if isinstance(expiry, date) else str(expiry),
        }
        body = self._request(
            "GET", "/option/chain", cache_read=True, params=params)
        data = unwrap_data(body)
        envelope_expiry = (
            parse_date(data.get("expiry", data.get("expiry_date")))
            if isinstance(data, dict)
            else None
        )
        envelope_spot = (
            data.get("underlying_spot_price", data.get("underlying_value"))
            if isinstance(data, dict)
            else None
        )
        rows = data.get("chain", data) if isinstance(data, dict) else data
        if isinstance(rows, dict):
            rows = [rows]
        if not isinstance(rows, list):
            return OptionChain(underlying=underlying, _expiries=())
        option_exchange = "BFO" if underlying.exchange.value == "BSE" else "NFO"
        grouped: dict[date, list[OptionPair]] = {}
        references: dict[date, Price | None] = {}
        for row in rows:
            if not isinstance(row, dict):
                continue
            expiry_date = parse_date(row.get("expiry", row.get("expiry_date"))) or envelope_expiry
            requested_expiry = parse_date(expiry)
            if expiry_date is None or requested_expiry is None or expiry_date != requested_expiry:
                continue
            strike_raw = row.get("strike_price", row.get("strike"))
            if expiry_date is None or strike_raw is None:
                continue
            try:
                strike = Decimal(str(strike_raw))
                call = Option.of(option_exchange, underlying.symbol, expiry_date, strike, "CE")
                put = Option.of(option_exchange, underlying.symbol, expiry_date, strike, "PE")
            except (TypeError, ValueError):
                continue
            call_data = row.get("call_options")
            put_data = row.get("put_options")
            call_key = (
                call_data.get("instrument_key", call_data.get("instrument_token"))
                if isinstance(call_data, dict) else None
            )
            put_key = (
                put_data.get("instrument_key", put_data.get("instrument_token"))
                if isinstance(put_data, dict) else None
            )
            # Only pair legs whose native key is truthy: a zero/empty
            # placeholder key would collapse to ``"0"``/``"None"`` and
            # collide across strikes in the registry, and a pair with an
            # unmapped leg would break quote/order lookups (Dhan parity fix).
            # A strike with only one real leg (single-sided row) is dropped
            # too — mapping it would leave the other leg unusable.
            if call_key and put_key:
                self._registry.register(call.instrument_id, {"key": str(call_key)})
                self._registry.register(put.instrument_id, {"key": str(put_key)})
                grouped.setdefault(expiry_date, []).append(
                    OptionPair(
                        call=call,
                        put=put,
                        strike=Price(value=strike),
                        call_leg=_upstox_leg(call_data),
                        put_leg=_upstox_leg(put_data),
                    )
                )
            spot = row.get("underlying_spot_price", row.get("underlying_value", envelope_spot))
            references[expiry_date] = (
                as_price(spot) if spot is not None else references.get(expiry_date)
            )
        expiries = tuple(
            Expiry(
                underlying=underlying,
                expiry_date=expiry_date,
                pairs=tuple(sorted(pairs, key=lambda pair: pair.strike.value)),
                reference_price=references.get(expiry_date))
            for expiry_date, pairs in sorted(grouped.items())
        )
        return OptionChain(underlying=underlying, _expiries=expiries)

    def get_news(
        self: UptoxFacade,
        category: str,
        instrument_keys: list[str] | None = None,
        page_number: int | None = None,
        page_size: int | None = None) -> list[dict[str, object]]:
        """News via GET /news (Upstox v2 news feed).

        Real v2 contract (verified against the official Upstox docs):
        ``category`` is required — one of ``instrument_keys`` (pass the keys
        via ``instrument_keys``, max 30), ``positions``, or ``holdings`` —
        and the key parameter is the *plural* ``instrument_keys``. The
        response ``data`` maps each instrument key to an array of news items;
        those arrays are flattened into a single list here.
        """
        if category not in ("instrument_keys", "positions", "holdings"):
            raise ValueError(
                f"invalid Upstox news category: {category!r} "
                "(expected 'instrument_keys', 'positions', or 'holdings')"
            )
        if category == "instrument_keys" and not instrument_keys:
            raise ValueError(
                "instrument_keys is required when category='instrument_keys'"
            )
        if instrument_keys and len(instrument_keys) > 30:
            raise ValueError(
                "Upstox news supports at most 30 instrument keys per request"
            )
        params: dict[str, object] = {"category": category}
        # ``instrument_keys`` only applies to the ``instrument_keys`` category
        # (the API ignores it otherwise); always sent as the plural param.
        if category == "instrument_keys" and instrument_keys:
            params["instrument_keys"] = ",".join(instrument_keys)
        if page_number is not None:
            params["page_number"] = page_number
        if page_size is not None:
            params["page_size"] = page_size
        body = self._request("GET", "/news", cache_read=True, params=params)
        rows = unwrap_data(_validated(body))
        # Real v2 shape: ``data = {instrument_key: [news_item, ...]}``.
        # The unwrapped payload is therefore a dict of key -> item arrays;
        # flatten the arrays into one list. A bare list is accepted too.
        if isinstance(rows, dict):
            # Keep the grouping key on each item, or the owner is lost.
            return [
                {**item, "instrument_key": key}
                for key, group in rows.items()
                if isinstance(group, list)
                for item in group
                if isinstance(item, dict)
            ]
        if isinstance(rows, list):
            return [r for r in rows if isinstance(r, dict)]
        return []

    # ------------------------------------------------------------------
    # expired instruments (Upstox Plus tier)
    # ------------------------------------------------------------------

    def expired_option_contracts(
        self: UptoxFacade, underlying_key: str, expiry_date: str
    ) -> list[dict]:
        """Expired option contracts via GET /expired-instruments/option/contract."""
        body = self._request(
            "GET",
            "/expired-instruments/option/contract",
            cache_read=True,
            params={"instrument_key": underlying_key, "expiry_date": expiry_date},
        )
        rows = unwrap_data(body)
        if isinstance(rows, dict):
            rows = rows.get("data", rows)
        return (
            [row for row in rows if isinstance(row, dict)]
            if isinstance(rows, list)
            else []
        )

    def expired_future_contracts(
        self: UptoxFacade, underlying_key: str, expiry_date: str
    ) -> list[dict]:
        """Expired future contracts via GET /expired-instruments/future/contract."""
        body = self._request(
            "GET",
            "/expired-instruments/future/contract",
            cache_read=True,
            params={"instrument_key": underlying_key, "expiry_date": expiry_date},
        )
        rows = unwrap_data(body)
        if isinstance(rows, dict):
            rows = rows.get("data", rows)
        return (
            [row for row in rows if isinstance(row, dict)]
            if isinstance(rows, list)
            else []
        )

    def expired_candles(
        self: UptoxFacade,
        expired_instrument_key: str,
        interval: str,
        to_date: str,
        from_date: str,
    ) -> list:
        """Expired-contract OHLC via GET /expired-instruments/historical-candle/...

        ``expired_instrument_key`` is the opaque key returned by the
        expired-contracts endpoints (``NSE_FO|<token>|<dd-mm-yyyy>``); it is
        URL-quoted because it contains ``|``.
        """
        from urllib.parse import quote

        key = quote(str(expired_instrument_key), safe="")
        path = (
            f"/expired-instruments/historical-candle/{key}/{interval}"
            f"/{to_date}/{from_date}"
        )
        body = self._request("GET", path, cache_read=True)
        data = unwrap_data(body)
        candles = data.get("candles", []) if isinstance(data, dict) else []
        return candles if isinstance(candles, list) else []
