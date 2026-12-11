#!/usr/bin/env python3
"""Second env-setting count: any `<mapping>.get("UPPER_NAME"...)` in non-test Python, merged with env.json. Usage: env2.py <snap> <out>"""
import ast, json, os, re, sys
from collections import defaultdict
root, out = sys.argv[1], sys.argv[2]
e = json.load(open(os.path.join(out, "env.json")))
names = defaultdict(set)
for d, dirs, fs in os.walk(root):
    dirs[:] = [x for x in dirs if x not in ("tests", "__tests__", "node_modules")]
    for f in fs:
        if f.endswith(".py") and not f.startswith("test_"):
            p = os.path.join(d, f)
            for n in ast.walk(ast.parse(open(p).read())):
                if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "get" and n.args and isinstance(n.args[0], ast.Constant) and isinstance(n.args[0].value, str) and re.match(r"^[A-Z][A-Z0-9]+_[A-Z0-9_]+$", n.args[0].value):
                    names[n.args[0].value].add(os.path.relpath(p, root))
extra = {k: sorted(v) for k, v in names.items() if k not in e}
print("first scan:", len(e), "extra names via mapping.get:", len(extra), "union:", len(e) + len(extra))
by = defaultdict(int)
for k, v in extra.items():
    for f in v: by[f] += 1
print(dict(by))
