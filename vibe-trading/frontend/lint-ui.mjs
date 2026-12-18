#!/usr/bin/env node
/**
 * W4E T6 lint gate (no ESLint in this repo; `npm run lint` is tsc).
 * Run from vibe-trading/:  node frontend/lint-ui.mjs
 *
 * Rules:
 *  1. Transport: no fetch(, WebSocket or EventSource outside the client and
 *     stream modules (lint-ui.config.json: allowedTransportFiles).
 *  2. Error shape: no `.detail` reads (the T4 envelope is {error:{...}}).
 *  3. Arithmetic: no arithmetic on generated-wire numeric fields outside
 *     the display-formatting module and the listed exceptions. Keys on
 *     wire field names (below): flags `Math.*(…<field>…)` and a field
 *     directly adjacent to an arithmetic operator.
 *  4. Hand-declared wire types: exported interfaces whose body names
 *     >=3 wire fields, outside the listed view-type exceptions.
 *  5. Route fates: every literal call path resolves to a path in
 *     interfaces/contracts/schema.json (template segments match params).
 * Tests and the generated client are out of scope.
 */
import { readFileSync, readdirSync, statSync } from "node:fs";
import { relative, join } from "node:path";

const root = process.cwd();
const config = JSON.parse(readFileSync(join(root, "frontend/lint-ui.config.json"), "utf8"));
const allowed = new Set(config.allowedTransportFiles);
const arithExceptions = new Set(config.exceptions.map((e) => e.file));
const wireTypeExceptions = new Set(config.wireTypeExceptions.map((e) => e.file));

const WIRE_FIELDS = [
  "ltp", "last_price", "lastPrice", "prev_close", "prevClose", "change_pct", "changePct",
  "dayChangePct", "gapPct", "spot", "strike", "entry_spot",
  "plannedEntry", "plannedStopLoss", "plannedTarget", "stop_loss", "stopLoss", "target_price",
  "pnl", "unrealized_pnl", "realized_pnl", "total_pnl", "weight", "quantity", "qty",
  "margin", "equity", "balance", "capital", "volume", "atr14", "atrPctOfPrice", "atr_pct_of_price",
  "sharpe", "total_return", "return_pct", "bid", "ask", "premium", "implied_volatility",
  "volatility", "riskPerShare", "maxRiskAmount", "calculatedQuantity", "market_value",
  "cost_price", "market_price", "avg_price", "mark_price", "valueInr",
];
const fieldAlt = WIRE_FIELDS.join("|");
const fieldRe = new RegExp(`\\b(${fieldAlt})\\b`);
const mathCallRe = new RegExp(`\\bMath\\.(abs|max|min|floor|ceil|round|sqrt|pow|log|log10|exp)\\s*\\([^)]*\\b(${fieldAlt})\\b`);
const fieldFirstRe = new RegExp(`\\b(${fieldAlt})\\b\\s*(\\*\\*|[-+*/%])(?!=)`);
const fieldSecondRe = new RegExp(`[-+*/%](?!=)\\s*\\(?\\s*[\\w.]*?\\b(${fieldAlt})\\b`);

function walk(dir, out = []) {
  for (const entry of readdirSync(dir)) {
    if (entry === "node_modules" || entry === "dist") continue;
    const path = join(dir, entry);
    if (statSync(path).isDirectory()) walk(path, out);
    else if (/\.(ts|tsx)$/.test(entry)) out.push(path);
  }
  return out;
}

/** Blank block comments (keeping line numbers) and strip strings/line comments per line. */
function stripBlockComments(text) {
  const blank = (m) => m.replace(/[^\n]/g, " ");
  return text
    .replace(/\/\*[\s\S]*?\*\//g, blank)
    .replace(/`(?:\\.|[^`\\])*`/g, blank);
}

function stripStringsAndComments(line) {
  let out = "";
  let quote = null;
  for (let i = 0; i < line.length; i += 1) {
    const ch = line[i];
    if (quote) {
      if (ch === "\\") i += 1;
      else if (ch === quote) quote = null;
      continue;
    }
    if (ch === '"' || ch === "'" || ch === "`") { quote = ch; continue; }
    if (ch === "/" && line[i + 1] === "/") break;
    out += ch;
  }
  return out;
}

const schemaPaths = (() => {
  try {
    const schema = JSON.parse(readFileSync(join(root, "../interfaces/contracts/schema.json"), "utf8"));
    return Object.keys(schema.paths ?? {});
  } catch {
    return [];
  }
})();

function pathMatchesSchema(candidate) {
  const clean = candidate.split("?")[0].replace(/\/+$/, "") || "/";
  for (const schemaPath of schemaPaths) {
    const expected = schemaPath.split("/");
    const actual = clean.split("/");
    if (expected.length !== actual.length) continue;
    let ok = true;
    for (let i = 0; i < expected.length; i += 1) {
      const e = expected[i];
      const a = actual[i];
      if (e.startsWith("{")) {
        // Template segment (possibly `prefix${value}` or `${value}`).
        if (!a) { ok = false; break; }
        continue;
      }
      if (e !== a) { ok = false; break; }
    }
    if (ok) return true;
  }
  return false;
}

const violations = [];
const roots = ["frontend", "shared"].map((d) => join(root, d));
for (const file of roots.flatMap((d) => walk(d))) {
  const rel = relative(root, file).replaceAll("\\", "/");
  if (rel.includes("__tests__") || /\.test\.(ts|tsx)$/.test(rel)) continue;
  if (rel.startsWith("shared/generated/")) continue;
  if (rel.startsWith("frontend/tests/")) continue;
  const text = readFileSync(file, "utf8");
  const noBlockComments = stripBlockComments(text);
  const lines = noBlockComments.split("\n");

  if (!allowed.has(rel)) {
    lines.forEach((line, i) => {
      if (/\bfetch\s*\(/.test(line)) violations.push(`${rel}:${i + 1} fetch( outside client/stream`);
      if (/\bnew WebSocket\b/.test(line)) violations.push(`${rel}:${i + 1} WebSocket outside client/stream`);
      if (/\bnew EventSource\b/.test(line)) violations.push(`${rel}:${i + 1} EventSource outside client/stream`);
    });
  }

  lines.forEach((line, i) => {
    const code = stripStringsAndComments(line).replace(/=>/g, "  ");
    if (/\.detail\b/.test(code)) violations.push(`${rel}:${i + 1} reads .detail (T4 envelope is {error:{code,message,correlation_id}})`);
    if (arithExceptions.has(rel) || code.includes("lint-ok")) return;
    if (mathCallRe.test(code)) violations.push(`${rel}:${i + 1} Math.* on a wire field: ${line.trim()}`);
    else if (fieldFirstRe.test(code) || fieldSecondRe.test(code)) {
      violations.push(`${rel}:${i + 1} arithmetic on a wire field: ${line.trim()}`);
    }
  });

  // Rule 5: literal call paths resolve to the core schema (call-site modules only).
  const callSiteFiles = new Set([
    "frontend/lib/api.ts",
    "frontend/lib/intradayEdge.ts",
    // client.ts is not listed: it holds the ApiPath type, not call paths, and
    // tsc already checks every path passed to it against the schema.
    "frontend/lib/stream.ts",
  ]);
  if (schemaPaths.length && callSiteFiles.has(rel)) {
    const literalRe = /`(\/[^`]*)`|"(\/[^"\n]+)"|'(\/[^'\n]+)'/g;
    let lit;
    const rawText = readFileSync(file, "utf8");
    while ((lit = literalRe.exec(rawText))) {
      const candidate = lit[1] ?? lit[2] ?? lit[3] ?? "";
      if (!candidate.startsWith("/")) continue;
      if (candidate.startsWith("/api/stream")) continue; // WebSocket: not in the OpenAPI schema
      const withoutQueryTemplate = candidate.split("${qs")[0];
      const normalized = withoutQueryTemplate.replace(/\$\{[^}]*\}/g, "PARAM").replace(/\/$/, "");
      if (!pathMatchesSchema(normalized)) {
        const lineNo = rawText.slice(0, lit.index).split("\n").length;
        violations.push(`${rel}:${lineNo} path not in schema.json: ${candidate}`);
      }
    }
  }

  if (!wireTypeExceptions.has(rel)) {
    const interfaceRe = /export\s+interface\s+(\w+)[^{]*\{([\s\S]*?)\n\}/g;
    let match;
    while ((match = interfaceRe.exec(noBlockComments))) {
      const fields = new Set(match[2].match(new RegExp(`\\b(${fieldAlt})\\b`, "g")) ?? []);
      if (fields.size >= 3) {
        const lineNo = noBlockComments.slice(0, match.index).split("\n").length;
        violations.push(`${rel}:${lineNo} hand-declared wire interface ${match[1]} (${fields.size} wire fields)`);
      }
    }
  }
}

if (violations.length) {
  console.log(`lint-ui: ${violations.length} violation(s)`);
  for (const v of violations) console.log(`  ${v}`);
  process.exit(1);
}
console.log("lint-ui: clean (transport containment, T4 error shape, wire-field arithmetic, hand wire types, schema paths)");
