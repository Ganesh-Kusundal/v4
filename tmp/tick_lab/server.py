"""Tick Lab server.  /Users/apple/Downloads/v2/.venv/bin/python server.py [--port 8791]

HalfTrend (v2) on the day's three 09:45 momentum picks, no stop loss.

  /api/latest              -> most recent date in the lake
  /api/scan?date           -> that date's 09:45 picks with tick-sim P&L
  /api/sim?symbol&date     -> ticks and fills for one stock
  both also take max_trades and the cost fields
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import threading
import time
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pandas as pd

import sim
from parity.lake import LAKE

ROOT = Path(__file__).resolve().parent
V4 = ROOT.parent.parent
CACHE = ROOT / ".cache"
CACHE.mkdir(exist_ok=True)
_lock = threading.Lock()   # the engine patches module globals: one sim at a time
_sims: dict = {}
_scan_lock = threading.Lock()  # one lake scan at a time; later callers get the cached result

_SCAN = ("import sys,json; sys.path.insert(0,'tmp/momentum_abs');"
         "from select_momentum_abs import select_momentum_abs_for_date as f;"
         "print(json.dumps(f(sys.argv[1])))")


def latest_date() -> str:
    parts = sorted((LAKE / "symbol=RELIANCE").glob("year=*/month=*/data.parquet"),
                   key=lambda p: (int(p.parts[-3][5:]), int(p.parts[-2][6:])))
    return str(pd.to_datetime(pd.read_parquet(parts[-1], columns=["timestamp"])["timestamp"]).max().date())


def picks(day: str) -> list[str]:
    """The momentum_abs 09:45 top-3 for the day, via the v4 selection script (cached)."""
    date.fromisoformat(day)
    p = CACHE / ("scan_%s.json" % day)
    if day >= date.today().isoformat() and time.strftime("%H:%M") < "09:47":
        # the rule ranks the 09:15-09:45 move; earlier it would rank, and save, a shorter window
        raise ValueError("today's picks are made from the 09:45 bar; scan again after 09:47")
    with _scan_lock:
        return json.loads(p.read_text()) if p.exists() else _scan(day, p)


def _scan(day: str, p: Path) -> list[str]:
    out = subprocess.run(
        [str(V4 / ".venv/bin/python"), "-c", _SCAN, day], cwd=V4, text=True,
        capture_output=True, timeout=300,
        env={**os.environ, "PYTHONPATH": "services/duckdb-analytics/src"})
    if out.returncode:
        raise RuntimeError(out.stderr.strip().splitlines()[-1])
    syms = json.loads(out.stdout.strip().splitlines()[-1])
    p.write_text(json.dumps(syms))
    return syms


def run_sim(symbol: str, day: str, costs: dict, max_trades: int | None = None) -> dict:
    key = (symbol, day, tuple(sorted(costs.items())), max_trades)
    with _lock:
        if day >= date.today().isoformat():   # still trading: never reuse an earlier, shorter run
            _sims.pop(key, None)
        if key not in _sims:
            _sims[key] = sim.simulate(symbol, date.fromisoformat(day), stop="none", costs=costs,
                                      max_trades=max_trades)
        return _sims[key]


def api(path: str, q: dict):
    g = lambda k, d="": q.get(k, [d])[0]
    costs = {k: float(g(k, str(v))) for k, v in sim.DEFAULT_COSTS.items()}
    cap = int(g("max_trades")) if g("max_trades") else None   # absent = v2's 4 / 3-after-a-loss
    if min(costs.values()) < 0:
        raise ValueError("costs cannot be negative")
    if path == "/api/latest":
        return {"date": latest_date(), "costs": sim.DEFAULT_COSTS}
    if path == "/api/scan":
        rows = []
        for sym in picks(g("date")):
            try:
                r = run_sim(sym, g("date"), costs, cap)
                rows.append({"symbol": sym, "pnl": r["pnl"], "n_trades": r["n_trades"]})
            except Exception as e:  # noqa: BLE001
                rows.append({"symbol": sym, "error": str(e)[:200]})
        return {"date": g("date"), "picks": rows}
    if path == "/api/sim":
        return run_sim(g("symbol").upper(), g("date"), costs, cap)
    return None


class H(BaseHTTPRequestHandler):
    def _send(self, body: bytes, ctype: str, code: int = 200):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        u = urlparse(self.path)
        try:
            if u.path in ("/", "/index.html", "/ht.js"):
                name = "ht.js" if u.path == "/ht.js" else "index.html"
                return self._send((ROOT / "ui" / name).read_bytes(),
                                  "text/javascript" if name == "ht.js" else "text/html")
            out = api(u.path, parse_qs(u.query))
            if out is None:
                return self._send(b'{"error":"not found"}', "application/json", 404)
            return self._send(json.dumps(out).encode(), "application/json")
        except Exception as e:  # noqa: BLE001
            return self._send(json.dumps({"error": str(e)[:400]}).encode(), "application/json", 500)

    def log_message(self, *a):
        pass


def _reload_on_change():
    """Restart this process (same pid) when any Python file it runs from changes."""
    files = [*ROOT.glob("*.py"), *(sim.LAB / "parity").glob("*.py")]
    seen = {f: f.stat().st_mtime for f in files}
    while True:
        time.sleep(1)
        for f, m in seen.items():
            if f.exists() and f.stat().st_mtime != m:
                print("reloading:", f.name, "changed", flush=True)
                time.sleep(0.5)   # let an editor finish writing
                os.execv(sys.executable, [sys.executable, *sys.argv])


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8791)
    a = ap.parse_args()
    threading.Thread(target=_reload_on_change, daemon=True).start()
    print("tick lab -> http://127.0.0.1:%d/" % a.port, flush=True)
    ThreadingHTTPServer(("127.0.0.1", a.port), H).serve_forever()
