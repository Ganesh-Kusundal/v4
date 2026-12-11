#!/usr/bin/env python3
"""Exported TS type/interface names declared in more than one non-test file. Usage: ts_types.py <snap>"""
import os, re, sys
from collections import defaultdict
root = os.path.join(sys.argv[1], "vibe-trading"); d = defaultdict(list)
for dp, dirs, fs in os.walk(root):
    dirs[:] = [x for x in dirs if x not in ("node_modules", "__tests__", "tests")]
    for f in fs:
        if f.endswith((".ts", ".tsx")) and ".test." not in f:
            p = os.path.join(dp, f)
            for i, l in enumerate(open(p, errors="replace"), 1):
                m = re.match(r"\s*export\s+(?:interface|type)\s+(\w+)", l)
                if m: d[m.group(1)].append(f"{os.path.relpath(p, root)}:{i}")
dup = {k: v for k, v in d.items() if len({x.split(':')[0] for x in v}) > 1}
cross = {k: v for k, v in dup.items() if any(x.startswith("backend") for x in v) and any(x.startswith("frontend") for x in v)}
print("exported type names:", len(d), "declared in >1 file:", len(dup), "declared in both backend and frontend:", len(cross))
print("in shared/:", sum(1 for v in d.values() if any(x.startswith("shared") for x in v)))
for k in list(cross)[:5]: print(k, cross[k])
