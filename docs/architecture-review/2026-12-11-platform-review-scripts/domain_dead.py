#!/usr/bin/env python3
"""Domain-model inventory and name-based dead-code candidates. Usage: domain_dead.py <snap>"""
import ast, os, re, sys
from collections import defaultdict, Counter
root = sys.argv[1]
def pyfiles():
    for d, dirs, fs in os.walk(root):
        dirs[:] = [x for x in dirs if x not in ("node_modules", ".git")]
        for f in fs:
            if f.endswith(".py"): yield os.path.relpath(os.path.join(d, f), root)
def is_test(p):
    q = p.split("/"); return "tests" in q or q[-1].startswith("test_") or q[-1] == "conftest.py"
src = {f: open(os.path.join(root, f), errors="replace").read() for f in pyfiles()}
alltext_ts = ""
for d, dirs, fs in os.walk(os.path.join(root, "vibe-trading")):
    dirs[:] = [x for x in dirs if x != "node_modules"]
WANT = {"Candle", "Bar", "Quote", "Tick", "Signal", "Order", "OrderRequest", "BracketOrderRequest", "Fill", "Trade", "Position", "Holding", "RiskLimits", "RiskConfig", "Session", "TradingSession", "TradingDay", "Instrument", "Equity", "Indicator", "HistoricalSeries", "OrderReceipt", "RoundTrip"}
print("== domain classes of interest (name, file:line, fields)")
defs = defaultdict(list)
for f, s in src.items():
    if is_test(f) or "/src/" not in f: continue
    try: t = ast.parse(s)
    except SyntaxError: continue
    for n in t.body:
        if isinstance(n, ast.ClassDef):
            defs[n.name].append((f, n))
for name in sorted(WANT):
    for f, n in defs.get(name, []):
        fields = [b.target.id for b in n.body if isinstance(b, ast.AnnAssign) and isinstance(b.target, ast.Name)]
        print(f"{name}: {f}:{n.lineno} fields={len(fields)} {fields[:22]}")
print("== class names defined in more than one src file:", sum(1 for k, v in defs.items() if len({f for f, _ in v}) > 1))
for k, v in sorted(defs.items()):
    if len({f for f, _ in v}) > 1 and not k.startswith("_"): print("  ", k, [f"{f.split('/src/')[1]}:{n.lineno}" for f, n in v][:4])
# dead-code candidates: public top-level def/class in app src whose name appears in no other file and only once in its own
print("== dead-code candidates (name-based; approximate)")
blob = {f: s for f, s in src.items()}
tsblob = []
for d, dirs, fs in os.walk(root):
    dirs[:] = [x for x in dirs if x not in ("node_modules", ".git")]
    for f in fs:
        if f.endswith((".ts", ".tsx", ".toml", ".yml", ".sh", ".md")):
            try: tsblob.append(open(os.path.join(d, f), errors="replace").read())
            except Exception: pass
other = "\n".join(tsblob)
cand = defaultdict(list); testonly = defaultdict(list); total = 0
for f, s in src.items():
    if is_test(f) or "/src/" not in f: continue
    t = ast.parse(s)
    for n in t.body:
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and not n.name.startswith("_") and not n.decorator_list:
            total += 1
            rx = re.compile(r"\b" + re.escape(n.name) + r"\b")
            own = len(rx.findall(s))
            ext_src = sum(1 for g, x in blob.items() if g != f and not is_test(g) and rx.search(x))
            ext_test = sum(1 for g, x in blob.items() if g != f and is_test(g) and rx.search(x))
            # __init__ re-exports count as src refs; discount them
            ext_real = sum(1 for g, x in blob.items() if g != f and not is_test(g) and not g.endswith("__init__.py") and rx.search(x))
            if own == 1 and ext_real == 0 and not rx.search(other):
                (testonly if ext_test else cand)[f.split("/")[0]].append(f"{n.name}@{f.split('/src/')[1]}:{n.lineno}")
print("public undecorated top-level defs:", total)
print("referenced nowhere (not even tests):", sum(map(len, cand.values())), {k: len(v) for k, v in cand.items()})
print("referenced only by tests / __init__ re-export:", sum(map(len, testonly.values())), {k: len(v) for k, v in testonly.items()})
for k, v in list(cand.items()) + list(testonly.items()):
    print("  ", k, v[:6])
