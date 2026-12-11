#!/usr/bin/env python3
"""Static measurements over a snapshot of HEAD. Usage: measure.py <snapshot_root> <out_dir>
Python is measured with the ast module. TypeScript has no parser installed in this
checkout (node_modules absent), so TS is measured with regex + a brace scanner and
labelled as such in the report."""
import ast, hashlib, io, json, os, re, sys, tokenize
from collections import Counter, defaultdict

ROOT, OUT = sys.argv[1], sys.argv[2]
SRC_EXT = (".py", ".ts", ".tsx")
SKIP_DIRS = {"node_modules", ".git"}


def all_files():
    for d, dirs, files in os.walk(ROOT):
        dirs[:] = [x for x in dirs if x not in SKIP_DIRS]
        for f in files:
            yield os.path.relpath(os.path.join(d, f), ROOT)


FILES = sorted(all_files())
SRC = [f for f in FILES if f.endswith(SRC_EXT)]


def is_test(p):
    parts = p.split("/")
    n = parts[-1]
    return ("tests" in parts[:-1] or "__tests__" in parts[:-1] or n.startswith("test_")
            or re.search(r"(_test\.|\.test\.|\.spec\.)", n) is not None)


TOOLING_TOP = {"scripts", "deploy", "benchmarks", ".claude", ".agents", ".github", ".crush", ".pi", ".qoder", ".trae"}
TOOLING_NAMES = {"vite.config.ts", "vitest.config.ts", "tailwind.config.ts", "postcss.config.js", "conftest.py"}


def is_app(p):
    parts = p.split("/")
    if len(parts) == 1 or is_test(p):
        return False
    if parts[0] in TOOLING_TOP or parts[-1] in TOOLING_NAMES:
        return False
    if any(x in ("scripts", "migrations", "benchmarks") for x in parts[:-1]):
        return False
    return True


def component(p):
    parts = p.split("/")
    if parts[0] == "vibe-trading":
        return "vibe-trading/" + (parts[1] if len(parts) > 2 else "(root)")
    if parts[0] == "services":
        return "services/" + parts[1]
    return parts[0]


TESTS = [f for f in SRC if is_test(f)]
APP = [f for f in SRC if is_app(f)]
OTHER = [f for f in SRC if not is_test(f) and not is_app(f)]
R = {"files": {"tracked": len(FILES), "source": len(SRC), "test": len(TESTS), "app": len(APP), "other_source": len(OTHER),
               "source_by_ext": Counter(os.path.splitext(f)[1] for f in SRC),
               "app_by_component": Counter(component(f) for f in APP),
               "test_by_component": Counter(component(f) for f in TESTS),
               "other_list": OTHER}}


def read(p):
    with open(os.path.join(ROOT, p), encoding="utf-8", errors="replace") as fh:
        return fh.read()


def loc(text):
    return sum(1 for l in text.splitlines() if l.strip())


R["loc"] = {"app_by_component": Counter(), "test_by_component": Counter()}
TEXT = {}
for f in SRC:
    TEXT[f] = read(f)
    (R["loc"]["test_by_component"] if is_test(f) else R["loc"]["app_by_component"] if is_app(f) else Counter())[component(f)] += loc(TEXT[f])

TREES = {}
PARSE_FAIL = []
for f in SRC:
    if f.endswith(".py"):
        try:
            TREES[f] = ast.parse(TEXT[f])
        except SyntaxError as e:
            PARSE_FAIL.append(f)
R["parse_fail"] = PARSE_FAIL

# ---------- routes ----------
HTTP = {"get", "post", "put", "delete", "patch", "head", "options", "websocket", "api_route", "websocket_route", "route"}
routes = []
for f, t in TREES.items():
    if is_test(f):
        continue
    for n in ast.walk(t):
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for d in n.decorator_list:
                if isinstance(d, ast.Call) and isinstance(d.func, ast.Attribute) and d.func.attr in HTTP:
                    path = d.args[0].value if d.args and isinstance(d.args[0], ast.Constant) else "?"
                    if isinstance(path, str) and (path.startswith("/") or path in ("", "?")):
                        routes.append({"file": f, "line": d.lineno, "method": d.func.attr, "path": path, "fn": n.name, "lang": "py"})
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr in ("add_api_route", "add_websocket_route", "add_route"):
            routes.append({"file": f, "line": n.lineno, "method": n.func.attr, "path": "?", "fn": "", "lang": "py"})
TS_ROUTE = re.compile(r"\b(\w*[rR]outer|app|api|server)\.(get|post|put|delete|patch|all)\(\s*([\"'`])(/[^\"'`]*)\3")
for f in SRC:
    if f.endswith((".ts", ".tsx")) and not is_test(f) and "/frontend/" not in f:
        for i, line in enumerate(TEXT[f].splitlines(), 1):
            m = TS_ROUTE.search(line)
            if m:
                routes.append({"file": f, "line": i, "method": m.group(2), "path": m.group(4), "fn": "", "lang": "ts"})
            if re.search(r"new WebSocketServer\(|\.on\(\s*['\"]upgrade['\"]", line):
                routes.append({"file": f, "line": i, "method": "ws", "path": "?", "fn": "", "lang": "ts"})
R["routes"] = {"total": len(routes), "by_component": Counter(component(r["file"]) for r in routes),
               "by_lang": Counter(r["lang"] for r in routes), "by_file": Counter(r["file"] for r in routes)}
json.dump(routes, open(os.path.join(OUT, "routes.json"), "w"), indent=1)

# ---------- broad handlers (python, AST) ----------
LOGNAMES = {"debug", "info", "warning", "warn", "error", "exception", "critical", "log", "print"}


def names_in(node):
    if node is None:
        return ["<bare>"]
    if isinstance(node, ast.Tuple):
        return [x for e in node.elts for x in names_in(e)]
    if isinstance(node, ast.Name):
        return [node.id]
    if isinstance(node, ast.Attribute):
        return [node.attr]
    return ["?"]


def walk_no_nested(nodes):
    stack = list(nodes)
    while stack:
        n = stack.pop()
        yield n
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)):
            continue
        stack.extend(ast.iter_child_nodes(n))


ERRISH = re.compile(r"error|Error|fail|Fail|status_code|JSONResponse|HTTPException|reject|Reject|ok=False|success=False|\"ok\": False|'ok': False")


def classify(h, src):
    has_raise = has_return = has_log = False
    ret_err = False
    for n in walk_no_nested(h.body):
        if isinstance(n, ast.Raise):
            has_raise = True
        elif isinstance(n, ast.Return):
            has_return = True
            seg = ast.get_source_segment(src, n) or ""
            if ERRISH.search(seg):
                ret_err = True
        elif isinstance(n, ast.Call):
            fn = n.func
            nm = fn.attr if isinstance(fn, ast.Attribute) else getattr(fn, "id", "")
            if nm in LOGNAMES:
                has_log = True
    if has_raise:
        return "re-raise"
    if has_return:
        return "return error value" if ret_err else "return default"
    if has_log:
        return "log and continue"
    only_trivial = all(isinstance(s, (ast.Pass, ast.Continue)) or (isinstance(s, ast.Expr) and isinstance(s.value, ast.Constant)) for s in h.body)
    return "silent" if only_trivial else "handle without log (silent)"


handlers = []
all_excepts = Counter()
for f, t in TREES.items():
    scope = "test" if is_test(f) else "app" if is_app(f) else "other"
    for n in ast.walk(t):
        if isinstance(n, ast.ExceptHandler):
            all_excepts[scope] += 1
            nm = names_in(n.type)
            if "<bare>" in nm or "Exception" in nm or "BaseException" in nm:
                handlers.append({"file": f, "line": n.lineno, "scope": scope, "type": ",".join(nm), "class": classify(n, TEXT[f]),
                                 "noqa": "noqa" in TEXT[f].splitlines()[n.lineno - 1]})
json.dump(handlers, open(os.path.join(OUT, "broad_handlers.json"), "w"), indent=1)
app_h = [h for h in handlers if h["scope"] == "app"]
R["broad_py"] = {"all_except_handlers": all_excepts, "broad_total_by_scope": Counter(h["scope"] for h in handlers),
                 "app_by_class": Counter(h["class"] for h in app_h),
                 "app_by_component": {c: Counter(h["class"] for h in app_h if component(h["file"]) == c) for c in sorted({component(h["file"]) for h in app_h})},
                 "app_top_files": Counter(h["file"] for h in app_h).most_common(15)}

# ---------- TS catch blocks (regex + brace scan; every TS catch is untyped => broad) ----------
ts_catch = []
CATCH = re.compile(r"\bcatch\s*(\(\s*[\w:\s]*\))?\s*\{")
PROMISE_CATCH = re.compile(r"\.catch\(")
for f in SRC:
    if not f.endswith((".ts", ".tsx")):
        continue
    s = TEXT[f]
    scope = "test" if is_test(f) else "app" if is_app(f) else "other"
    for m in CATCH.finditer(s):
        i = m.end()
        depth = 1
        while i < len(s) and depth:
            depth += {"{": 1, "}": -1}.get(s[i], 0)
            i += 1
        body = s[m.end():i - 1]
        if re.search(r"\bthrow\b", body):
            c = "re-raise"
        elif re.search(r"res\.status\(\s*[45]\d\d|\.status\(\s*[45]\d\d\)|sendError|next\(\w+\)|reject\(", body):
            c = "return error value"
        elif re.search(r"\breturn\b", body):
            c = "return default"
        elif re.search(r"console\.|logger\.|log\(|toast|setError|set\w*Error", body):
            c = "log and continue"
        elif body.strip() == "" or re.fullmatch(r"\s*(//[^\n]*\s*|/\*.*?\*/\s*)*", body, re.S):
            c = "silent"
        else:
            c = "handle without log (silent)"
        ts_catch.append({"file": f, "line": s.count("\n", 0, m.start()) + 1, "scope": scope, "class": c})
json.dump(ts_catch, open(os.path.join(OUT, "ts_catch.json"), "w"), indent=1)
app_c = [h for h in ts_catch if h["scope"] == "app"]
R["broad_ts"] = {"by_scope": Counter(h["scope"] for h in ts_catch), "app_by_class": Counter(h["class"] for h in app_c),
                 "app_by_component": {c: Counter(h["class"] for h in app_c if component(h["file"]) == c) for c in sorted({component(h["file"]) for h in app_c})},
                 "promise_catch_app": sum(len(PROMISE_CATCH.findall(TEXT[f])) for f in APP if f.endswith((".ts", ".tsx")))}

# ---------- duplicates (python AST) ----------
def is_stub(body):
    if not body:
        return True
    if len(body) == 1:
        s = body[0]
        if isinstance(s, ast.Pass):
            return True
        if isinstance(s, ast.Raise):
            return True
        if isinstance(s, ast.Return) and s.value is None:
            return True
        if isinstance(s, ast.Expr) and isinstance(s.value, ast.Constant):
            return True
    return False


def dup_groups(files):
    g = defaultdict(list)
    for f in files:
        t = TREES.get(f)
        if not t:
            continue
        for n in ast.walk(t):
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                body = n.body
                if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant) and isinstance(body[0].value.value, str):
                    body = body[1:]
                lines = n.end_lineno - n.lineno + 1
                if lines < 8 or is_stub(body):
                    continue
                key = hashlib.sha1("".join(ast.dump(s) for s in body).encode()).hexdigest()
                g[key].append({"file": f, "line": n.lineno, "name": n.name, "lines": lines})
    return [v for v in g.values() if len(v) > 1]


def dup_summary(groups):
    return {"groups": len(groups), "functions": sum(len(g) for g in groups), "lines": sum(x["lines"] for g in groups for x in g),
            "cross_file_groups": sum(1 for g in groups if len({x["file"] for x in g}) > 1),
            "cross_component_groups": sum(1 for g in groups if len({component(x["file"]) for x in g}) > 1)}


ga = dup_groups([f for f in APP if f.endswith(".py")])
gt = dup_groups([f for f in TESTS if f.endswith(".py")])
gall = dup_groups([f for f in SRC if f.endswith(".py")])
json.dump({"app": ga, "tests": gt}, open(os.path.join(OUT, "duplicates.json"), "w"), indent=1)
R["dup_py"] = {"app": dup_summary(ga), "tests": dup_summary(gt), "all_py": dup_summary(gall)}

# second way: token-normalised text of each function (comments/whitespace removed)
def tok_key(src_seg):
    out = []
    try:
        for tk in tokenize.generate_tokens(io.StringIO(src_seg).readline):
            if tk.type in (tokenize.COMMENT, tokenize.NL, tokenize.NEWLINE, tokenize.INDENT, tokenize.DEDENT):
                continue
            out.append(tk.string)
    except Exception:
        return None
    return hashlib.sha1(" ".join(out).encode()).hexdigest()


g2 = defaultdict(list)
for f in APP:
    t = TREES.get(f)
    if not t:
        continue
    lines = TEXT[f].splitlines()
    for n in ast.walk(t):
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.end_lineno - n.lineno + 1 >= 8:
            body = n.body
            if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant) and isinstance(body[0].value.value, str):
                body = body[1:]
            if is_stub(body):
                continue
            seg = "\n".join(lines[body[0].lineno - 1:n.end_lineno])
            import textwrap
            k = tok_key(textwrap.dedent(seg))
            if k:
                g2[k].append(f)
R["dup_py"]["app_second_way_token_groups"] = sum(1 for v in g2.values() if len(v) > 1)

# TS duplicate functions: regex-located function bodies, whitespace-normalised (approximate, labelled)
tsg = defaultdict(list)
FN = re.compile(r"(?:function\s+(\w+)\s*\([^)]*\)[^{;]*|(?:const|let)\s+(\w+)\s*=\s*(?:async\s*)?\([^)]*\)[^={;]*=>\s*)\{")
for f in APP:
    if not f.endswith((".ts", ".tsx")):
        continue
    s = TEXT[f]
    for m in FN.finditer(s):
        i = m.end(); depth = 1
        while i < len(s) and depth:
            depth += {"{": 1, "}": -1}.get(s[i], 0); i += 1
        body = s[m.end():i - 1]
        nl = body.count("\n") + 1
        if nl >= 8:
            k = hashlib.sha1(re.sub(r"\s+", "", re.sub(r"//[^\n]*", "", body)).encode()).hexdigest()
            tsg[k].append({"file": f, "line": s.count("\n", 0, m.start()) + 1, "name": m.group(1) or m.group(2), "lines": nl})
tsd = [v for v in tsg.values() if len(v) > 1]
json.dump(tsd, open(os.path.join(OUT, "duplicates_ts.json"), "w"), indent=1)
R["dup_ts_app_regex"] = dup_summary(tsd)

# identical files
hashes = defaultdict(list)
for f in SRC:
    if loc(TEXT[f]) >= 5:
        hashes[hashlib.sha1(TEXT[f].encode()).hexdigest()].append(f)
R["identical_files"] = [v for v in hashes.values() if len(v) > 1]

# ---------- import graph (python) ----------
PKG = {}
for f in SRC:
    m = re.match(r"(.+?)/src/([A-Za-z_]\w*)/", f)
    if m:
        PKG[m.group(2)] = component(f)
R["packages"] = PKG
edges = defaultdict(list)
lazy = defaultdict(int)
typeonly = defaultdict(int)


class V(ast.NodeVisitor):
    def __init__(s, f):
        s.f, s.depth, s.tc = f, 0, 0

    def visit_FunctionDef(s, n):
        s.depth += 1; s.generic_visit(n); s.depth -= 1
    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_If(s, n):
        tc = "TYPE_CHECKING" in ast.dump(n.test)
        s.tc += tc
        for b in n.body:
            s.visit(b)
        s.tc -= tc
        for b in n.orelse:
            s.visit(b)

    def rec(s, mod, line):
        top = mod.split(".")[0]
        if top in PKG:
            a, b = component(s.f), PKG[top]
            if a != b:
                edges[(a, b)].append(f"{s.f}:{line}")
                if s.tc:
                    typeonly[(a, b)] += 1
                elif s.depth:
                    lazy[(a, b)] += 1

    def visit_Import(s, n):
        for a in n.names:
            s.rec(a.name, n.lineno)

    def visit_ImportFrom(s, n):
        if n.module and n.level == 0:
            s.rec(n.module, n.lineno)


for f in APP:
    if f in TREES:
        V(f).visit(TREES[f])
E = [{"from": a, "to": b, "count": len(v), "lazy": lazy[(a, b)], "type_only": typeonly[(a, b)], "example": v[0]} for (a, b), v in sorted(edges.items())]
json.dump(E, open(os.path.join(OUT, "import_edges.json"), "w"), indent=1)
adj = defaultdict(set)
for e in E:
    adj[e["from"]].add(e["to"])
mutual = sorted({tuple(sorted((a, b))) for a in adj for b in adj[a] if a in adj.get(b, ())})
R["imports"] = {"edges": len(E), "mutual_pairs": mutual, "fan_out": {a: len(b) for a, b in adj.items()},
                "fan_in": Counter(b for a in adj for b in adj[a])}
# tests importing across packages (which packages each test tree reaches into)
# TS cross-area imports
ts_edges = defaultdict(list)
for f in APP:
    if f.endswith((".ts", ".tsx")):
        for i, line in enumerate(TEXT[f].splitlines(), 1):
            m = re.search(r"from\s+['\"](\.{1,2}/[^'\"]+)['\"]", line)
            if m:
                tgt = os.path.normpath(os.path.join(os.path.dirname(f), m.group(1)))
                a, b = component(f), component(tgt + "/x") if "/" in tgt else tgt
                if a != b:
                    ts_edges[(a, b)].append(f"{f}:{i}")
R["ts_cross_imports"] = {f"{a} -> {b}": [len(v), v[0]] for (a, b), v in sorted(ts_edges.items())}

# ---------- env vars ----------
env = defaultdict(lambda: {"files": set(), "defaults": defaultdict(list)})
ENVNAME = re.compile(r"^[A-Z][A-Z0-9_]{2,}$")
for f, t in TREES.items():
    if is_test(f):
        continue
    for n in ast.walk(t):
        name = default = None
        if isinstance(n, ast.Call) and n.args and isinstance(n.args[0], ast.Constant) and isinstance(n.args[0].value, str) and ENVNAME.match(n.args[0].value):
            fn = ast.unparse(n.func)
            if "environ" in fn or "getenv" in fn or re.search(r"(^|[._])env", fn, re.I):
                name = n.args[0].value
                if len(n.args) > 1:
                    default = ast.unparse(n.args[1])
                for k in n.keywords:
                    if k.arg == "default":
                        default = ast.unparse(k.value)
        elif isinstance(n, ast.Subscript) and "environ" in ast.unparse(n.value) and isinstance(n.slice, ast.Constant) and isinstance(n.slice.value, str):
            name = n.slice.value
        if name:
            env[name]["files"].add(f)
            if default is not None:
                env[name]["defaults"][default].append(f"{f}:{n.lineno}")
TSENV = re.compile(r"(?:process\.env|import\.meta\.env)(?:\.([A-Z][A-Z0-9_]+)|\[['\"]([A-Z][A-Z0-9_]+)['\"]\])(?:\s*(?:\|\||\?\?)\s*([^;,)\n]+))?")
for f in SRC:
    if f.endswith((".ts", ".tsx")) and not is_test(f):
        for i, line in enumerate(TEXT[f].splitlines(), 1):
            for m in TSENV.finditer(line):
                nm = m.group(1) or m.group(2)
                env[nm]["files"].add(f)
                if m.group(3):
                    env[nm]["defaults"][m.group(3).strip()].append(f"{f}:{i}")
envout = {k: {"files": len(v["files"]), "file_list": sorted(v["files"]), "defaults": {d: s for d, s in v["defaults"].items()}} for k, v in sorted(env.items())}
json.dump(envout, open(os.path.join(OUT, "env.json"), "w"), indent=1)
R["env"] = {"vars": len(envout), "read_in_more_than_one_file": sum(1 for v in envout.values() if v["files"] > 1),
            "max": sorted(((v["files"], k) for k, v in envout.items()), reverse=True)[:15],
            "disagreeing_defaults": {k: v["defaults"] for k, v in envout.items() if len(v["defaults"]) > 1}}

# ---------- tests ----------
tf = Counter()
for f in TESTS:
    if f in TREES:
        tf[component(f)] += sum(1 for n in ast.walk(TREES[f]) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name.startswith("test"))
    elif f.endswith((".ts", ".tsx")):
        tf[component(f)] += len(re.findall(r"^\s*(?:it|test)(?:\.each\([^)]*\))?\(\s*['\"`]", TEXT[f], re.M))
R["test_functions"] = {"total": sum(tf.values()), "by_component": tf}
# which app packages do the tests under trading/tests import?
timp = Counter()
for f in TESTS:
    if f.startswith("trading/tests") and f in TREES:
        seen = set()
        for n in ast.walk(TREES[f]):
            mod = n.module if isinstance(n, ast.ImportFrom) else None
            mods = [mod] if mod else [a.name for a in n.names] if isinstance(n, ast.Import) else []
            for m in mods:
                if m and m.split(".")[0] in PKG:
                    seen.add(PKG[m.split(".")[0]])
        for s in seen:
            timp[s] += 1
R["trading_tests_import_components"] = timp

# ---------- residue ----------
res = Counter()
EMOJI = re.compile("[\U0001F300-\U0001FAFF\u2600-\u27BF\u2B50\u2B06\u2705\u274C]")
print_sites = Counter()
for f in APP:
    s = TEXT[f]
    if f in TREES:
        k = sum(1 for n in ast.walk(TREES[f]) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "print")
        res["print_calls_py_app"] += k
        if k:
            print_sites[f] = k
        res["noqa_py_app"] += len(re.findall(r"#\s*noqa", s))
        res["type_ignore_py_app"] += len(re.findall(r"#\s*type:\s*ignore", s))
        res["typing_Any_py_app"] += len(re.findall(r"\bAny\b", s))
    else:
        res["console_calls_ts_app"] += len(re.findall(r"\bconsole\.(log|warn|error|info|debug)\(", s))
        res["eslint_disable_ts_app"] += len(re.findall(r"eslint-disable", s))
        res["ts_ignore_ts_app"] += len(re.findall(r"@ts-(ignore|expect-error|nocheck)", s))
        res["any_types_ts_app"] += len(re.findall(r"(:\s*any\b|\bas\s+any\b|<any>|any\[\])", s))
    res["emoji_lines_app"] += sum(1 for l in s.splitlines() if EMOJI.search(l) and re.search(r"print\(|console\.|log(ger)?\.", l))
res["old_bak_files"] = sum(1 for f in FILES if re.search(r"\.(old|bak|orig|backup)$|~$", f))
res["root_level_scripts"] = sum(1 for f in FILES if "/" not in f and f.endswith((".py", ".sh", ".js", ".mjs", ".ts")))
R["residue"] = res
R["print_sites"] = print_sites.most_common(10)
docs = [f for f in FILES if f.endswith(".md")]
R["docs"] = {"md_total": len(docs), "by_dir": Counter("/".join(f.split("/")[:3]) for f in docs if f.startswith("docs")).most_common(25),
             "plan_status_docs": sum(1 for f in docs if re.search(r"plan|status|handoff|inventory|progress|todo|remediation|audit|review", f, re.I))}
R["committed_binaries"] = Counter(os.path.splitext(f)[1] for f in FILES if f.endswith((".whl", ".so", ".dylib", ".exe", ".dll", ".jar", ".zip", ".tar", ".gz", ".parquet", ".duckdb", ".sqlite", ".db", ".woff2", ".png", ".bin")))
big = sorted(((os.path.getsize(os.path.join(ROOT, f)), f) for f in FILES), reverse=True)[:12]
R["largest_files"] = big
# largest app files
R["largest_app_files_loc"] = sorted(((loc(TEXT[f]), f) for f in APP), reverse=True)[:15]


def enc(o):
    if isinstance(o, (set, frozenset)):
        return sorted(o)
    if isinstance(o, Counter):
        return dict(o.most_common())
    raise TypeError(type(o))


json.dump(R, open(os.path.join(OUT, "measure.json"), "w"), indent=1, default=enc)
print(json.dumps(R, indent=1, default=enc))
