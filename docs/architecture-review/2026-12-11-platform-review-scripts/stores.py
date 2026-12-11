#!/usr/bin/env python3
"""Stores, writers, layer-contract check. Usage: stores.py <snapshot_root> <out_dir>"""
import json, os, re, sys, tomllib
from collections import defaultdict

ROOT, OUT = sys.argv[1], sys.argv[2]
sys.argv = [sys.argv[0], ROOT, OUT]


def files(exts):
    for d, dirs, fs in os.walk(ROOT):
        dirs[:] = [x for x in dirs if x not in ("node_modules", ".git")]
        for f in fs:
            if f.endswith(exts):
                yield os.path.relpath(os.path.join(d, f), ROOT)


def is_test(p):
    parts = p.split("/")
    return "tests" in parts or "__tests__" in parts or parts[-1].startswith("test_") or re.search(r"(_test\.|\.test\.|\.spec\.)", parts[-1])


def comp(p):
    parts = p.split("/")
    return "/".join(parts[:2]) if parts[0] in ("vibe-trading", "services", "trading") else parts[0]


SQL = {"create": re.compile(r"CREATE\s+(?:VIRTUAL\s+)?TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?[\"`\[]?(\w+)", re.I),
       "write": re.compile(r"\b(?:INSERT(?:\s+OR\s+\w+)?\s+INTO|UPDATE|DELETE\s+FROM|REPLACE\s+INTO)\s+[\"`\[]?(\w+)", re.I)}
tables = defaultdict(lambda: {"create": set(), "write": set()})
connects, parquet_w, json_w, mem = [], [], [], []
for f in files((".py", ".ts", ".tsx")):
    if is_test(f):
        continue
    txt = open(os.path.join(ROOT, f), errors="replace").read()
    for i, line in enumerate(txt.splitlines(), 1):
        for kind, rx in SQL.items():
            for m in rx.finditer(line):
                t = m.group(1)
                if kind == "write" and (t.upper() in ("SET", "OR", "INTO") or not re.search(r"[\"'`]", line)):
                    continue
                tables[t][kind].add(f"{f}:{i}")
        if re.search(r"sqlite3\.connect\(|duckdb\.connect\(|aiosqlite\.connect\(", line):
            connects.append(f"{f}:{i}")
        if re.search(r"\.to_parquet\(|pq\.write_table\(|write_to_dataset\(|ParquetWriter\(|COPY .* TO .*parquet", line):
            parquet_w.append(f"{f}:{i}")
        if re.search(r"json\.dump\(|\.write_text\(|writeFile(Sync)?\(|fs\.rename|os\.replace\(|localStorage\.setItem\(|indexedDB\.open\(", line):
            json_w.append(f"{f}:{i}")
real = {t: v for t, v in tables.items() if v["create"]}
out = {"tables": {t: {"created_in": sorted(v["create"]), "written_in_files": sorted({x.rsplit(":", 1)[0] for x in v["write"]}),
                      "writer_components": sorted({comp(x) for x in v["write"]})} for t, v in sorted(real.items())},
       "db_connect_sites": connects, "parquet_write_sites": parquet_w,
       "file_write_sites_by_component": {}, }
bc = defaultdict(list)
for s in json_w:
    bc[comp(s)].append(s)
out["file_write_sites_by_component"] = {k: len(v) for k, v in bc.items()}
out["file_write_sites"] = json_w
json.dump(out, open(os.path.join(OUT, "stores.json"), "w"), indent=1)
print("tables with CREATE:", len(real))
for t, v in out["tables"].items():
    print(f"  {t}: created {len(v['created_in'])}x [{v['created_in'][0]}] writer files={len(v['written_in_files'])} {v['written_in_files']}")
print("db connect sites:", len(connects)); [print("  ", c) for c in connects]
print("parquet write sites:", len(parquet_w)); [print("  ", c) for c in parquet_w]
print("file-write sites by component:", out["file_write_sites_by_component"])

# ----- layer contracts vs measured edges
cfg = tomllib.load(open(os.path.join(ROOT, "pyproject.toml"), "rb"))["tool"]["importlinter"]
edges = json.load(open(os.path.join(OUT, "import_edges.json")))
pk = json.load(open(os.path.join(OUT, "measure.json")))["packages"]
c2p = {v: k for k, v in pk.items()}
forb = {(s, f) for c in cfg["contracts"] if c["type"] == "forbidden" for s in c["source_modules"] for f in c["forbidden_modules"]}
print("contracts:", len(cfg["contracts"]), "types:", sorted({c["type"] for c in cfg["contracts"]}), "names:", [c["name"] for c in cfg["contracts"]])
print("sources with a contract:", sorted({c["source_modules"][0] for c in cfg["contracts"] if "source_modules" in c}))
print("root packages without their own contract:", sorted(set(cfg["root_packages"]) - {s for c in cfg["contracts"] for s in c.get("source_modules", [])}))
viol = [e for e in edges if (c2p[e["from"]], c2p[e["to"]]) in forb]
print("measured edges violating a forbidden contract:", len(viol), viol)
ig = [c.get("ignore_imports") for c in cfg["contracts"] if c.get("ignore_imports")]
print("ignore_imports entries:", sum(len(x) for x in ig), ig)
