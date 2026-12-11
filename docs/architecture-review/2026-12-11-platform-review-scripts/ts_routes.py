#!/usr/bin/env python3
"""Count Express route registrations incl. multi-line ones. Usage: ts_routes.py <snapshot_root>"""
import os, re, sys
from collections import Counter
root = os.path.join(sys.argv[1], "vibe-trading")
rx = re.compile(r"\b(\w+)\.(get|post|put|delete|patch|all)\(\s*([\"'`])(/[^\"'`]*)\3", re.S)
c = Counter(); n = 0; meth = Counter()
for d, dirs, fs in os.walk(root):
    dirs[:] = [x for x in dirs if x not in ("node_modules", "__tests__", "frontend")]
    for f in fs:
        if f.endswith(".ts") and ".test." not in f:
            s = open(os.path.join(d, f)).read()
            for m in rx.finditer(s):
                if m.group(1) in ("axios", "http", "https", "client", "api", "url", "params", "headers", "map", "cache"): continue
                c[os.path.relpath(os.path.join(d, f), sys.argv[1])] += 1; n += 1; meth[m.group(1)] += 1
print("ts_http_routes", n); print(dict(meth))
for k, v in sorted(c.items()): print(v, k)
