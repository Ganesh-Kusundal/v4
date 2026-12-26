"""Replay Desk — standalone server for the parity_lab engine.

  /Users/apple/Downloads/v2/.venv/bin/python serve_ui.py [--port 8790]

No dependency on the trading app or its worker: bars come from the lake
(PARITY_LAKE), fills from parity.ParityEngine only.

Endpoints:
  /                 -> ui/index.html
  /api/cases        -> data/cases.jsonl (symbol-day- lock cases)
  /api/bars         -> ?symbol&day&tf=1m|5m|15m|60m
  /api/replay       -> ?symbol&day&entry_start&mult&nsym -> engine fills+pnl
"""
from __future__ import annotations

import argparse
import json
import sys
import threading
import time
from datetime import date, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pandas as pd

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, "/Users/apple/Downloads/v2/src")
sys.path.insert(0, "/Users/apple/Downloads/v2")

from marketdata.resample import resample_ohlcv                 # noqa: E402
from parity.drivers import replay_fills                        # noqa: E402
from parity.engine import ParityEngine                         # noqa: E402
from parity.lake import load_1m                                # noqa: E402

UTC = timezone.utc
CACHE = ROOT / ".cache" / "ui"
CACHE.mkdir(parents=True, exist_ok=True)
CASES_FILE = ROOT / "data" / "cases.jsonl"
CAPITAL = 10_000_000.0
_lock = threading.Lock()


def _cached(name: str, fn):
    p = CACHE / (name + ".json")
    if p.exists() and time.time() - p.stat().st_mtime < 86400:
        try:
            return json.loads(p.read_text())
        except Exception:
            pass
    with _lock:
        if p.exists() and time.time() - p.stat().st_mtime < 86400:
            return json.loads(p.read_text())
        out = fn()
        p.write_text(json.dumps(out))
        return out


def _params(qs):
    return dict(
        symbol=qs.get("symbol", [""])[0].upper(),
        day=qs.get("day", [""])[0],
        entry_start=qs.get("entry_start", [""])[0] or None,
        mult=float(qs.get("mult", ["0.3"])[0]),
        nsym=int(qs.get("nsym", ["3"])[0]),
    )


def _bars_json(df: pd.DataFrame):
    return [{"t": int(ts.replace(tzinfo=UTC).timestamp()),
             "o": float(r.Open), "h": float(r.High), "l": float(r.Low),
             "c": float(r.Close), "v": float(r.Volume)}
            for ts, r in df.iterrows()]


def api_bars(qs):
    p = _params(qs)
    freq = {"1m": None, "5m": "5min", "15m": "15min", "60m": "60min"}.get(
        qs.get("tf", ["5m"])[0], "5min")
    warm = int(qs.get("warm", ["0"])[0])
    day = date.fromisoformat(p["day"])
    m1 = load_1m(p["symbol"], day, days=10 if warm else 1)
    if not warm:
        m1 = m1[m1.index.date == day]
    df = m1 if freq is None else resample_ohlcv(m1, freq)
    return _bars_json(df)


def _engine(p):
    day = date.fromisoformat(p["day"])
    m1 = load_1m(p["symbol"], day)
    b5 = resample_ohlcv(m1, "5min")
    eng = ParityEngine(
        investment=CAPITAL / p["nsym"] * 5.0, candles=30,
        profile_name="halftrend", use_tsl=True, entry_start=p["entry_start"],
        max_trades_per_day=4, max_trades_on_loss_day=3,
        position_size_pct=0.95, trailing_stop_atr_mult=p["mult"],
        disable_reverse_after_loss=True, max_daily_loss_pct=0.05,
        trade_day=day, precompute_indicators=True, indicator_template=b5)
    return replay_fills(eng, m1, b5, eod=True)


def api_replay(qs):
    p = _params(qs)
    key = "replay2_%s_%s_%s_%s_%s" % (  # replay2: TSL exits fill at T+6 open; old cache entries are stale
        p["symbol"], p["day"], p["entry_start"], p["mult"], p["nsym"])

    def go():
        res = {k: v for k, v in _engine(p).items() if k != "transactions"}
        eq, cum = [], 0.0
        for f in res["fills"]:
            cum += f["dpnl"]
            eq.append({"t": f["t"], "v": round(cum, 2)})
        return {"fills": res["fills"], "pnl": res["pnl"], "open": res["open"],
                "equity": eq, "n_trades": res["n_trades"],
                "capital_base": CAPITAL / p["nsym"],
                "params": p}
    return _cached(key, go)


def api_cases():
    rows, seen = [], set()
    if CASES_FILE.exists():
        for line in CASES_FILE.open():
            d = json.loads(line)
            k = (d["symbol"], d["day"], d.get("entry_start"))
            if k in seen:
                continue
            seen.add(k)
            rows.append({"symbol": d["symbol"], "day": d["day"],
                         "entry_start": d.get("entry_start"),
                         "pnl_artifact": round(d.get("pnl", 0), 2),
                         "n_trades": d.get("n_trades")})
    return {"cases": rows}


class H(BaseHTTPRequestHandler):
    def _json(self, obj, code=200):
        b = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        u = urlparse(self.path)
        qs = parse_qs(u.query)
        try:
            if u.path == "/api/cases":
                return self._json(api_cases())
            if u.path == "/api/bars":
                return self._json(api_bars(qs))
            if u.path == "/api/replay":
                return self._json(api_replay(qs))
            if u.path in ("/", "/index.html"):
                b = (ROOT / "ui" / "index.html").read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.send_header("Content-Length", str(len(b)))
                self.end_headers()
                return self.wfile.write(b)
            return self._json({"error": "not found"}, 404)
        except Exception as e:  # noqa: BLE001
            return self._json({"error": str(e)[:400]}, 500)

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8790)
    ap.add_argument("--host", default="127.0.0.1")
    a = ap.parse_args()
    print("replay desk -> http://%s:%d/" % (a.host, a.port))
    ThreadingHTTPServer((a.host, a.port), H).serve_forever()
