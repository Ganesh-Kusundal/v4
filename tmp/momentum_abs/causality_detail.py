import sys, json, subprocess, tempfile
sys.path.insert(0, "/tmp/candle_viewer")
from pathlib import Path
from datetime import date, datetime
import serve
V2PY, V2ROOT, V2WORKER = serve.V2PY, serve.V2ROOT, serve.V2WORKER

def run(bars, mult=0.3):
    inp = {"bars": bars, "partial": False, "investment": 10_000_000/3*5,
           "candles": 30, "profile": "halftrend", "max_trades_per_day": 4,
           "max_trades_on_loss_day": 3, "position_size_pct": 0.95,
           "trailing_stop_atr_mult": mult, "use_tsl": True,
           "entry_start": None, "disable_reverse_after_loss": True,
           "max_daily_loss_pct": 0.05}
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
        json.dump(inp, f); ip = f.name
    op = ip + ".out"
    subprocess.run([str(V2PY), str(V2WORKER), ip, op], cwd=str(V2ROOT),
                   capture_output=True, text=True, timeout=300)
    o = json.loads(Path(op).read_text())
    for x in (ip, op):
        try: Path(x).unlink()
        except OSError: pass
    return o

r = json.load(open('/Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/tmp/momentum_abs/pipeline_bt_6m_m5.json'))[100]  # ABFRL 2026-08-10
day = date.fromisoformat(r['day']); sym = r['symbol']
raw, _ = serve._session_bars(sym, day, days=10)
bars = [{"t": b["time"] + 19800, "o": b["open"], "h": b["high"],
         "l": b["low"], "c": b["close"], "v": b["volume"]} for b in raw]
cut = int((datetime(day.year,day.month,day.day,12) - datetime(1970,1,1)).total_seconds())
trunc = [b for b in bars if b["t"] < cut]
full = run(bars); part = run(trunc)
def show(o, tag):
    print(tag, 'pnl', round(o.get('pnl') or 0))
    for f in o.get('fills', []):
        tt = datetime.utcfromtimestamp(f['t']) + __import__('datetime').timedelta(hours=5,minutes=30)
        print('  ', tt.strftime('%H:%M'), f['reason'], f['side'], f['px'], f['action'])
show(full,'FULL'); show(part,'TRUNC@12')
