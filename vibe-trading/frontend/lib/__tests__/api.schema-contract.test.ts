/**
 * Finding 22: every transport call in api.ts must resolve to a documented
 * operation in interfaces/contracts/schema.json, with query keys and body
 * fields the server actually accepts.
 */
import { existsSync, readFileSync } from "node:fs";
import path from "node:path";
import { describe, expect, it } from "vitest";

type SchemaNode = {
  $ref?: string;
  type?: string;
  properties?: Record<string, SchemaNode>;
  required?: string[];
  anyOf?: SchemaNode[];
  oneOf?: SchemaNode[];
  allOf?: SchemaNode[];
};

type Operation = {
  parameters?: Array<{ in?: string; name?: string }>;
  requestBody?: {
    content?: { "application/json"?: { schema?: SchemaNode } };
  };
};

type Schema = {
  paths: Record<string, Record<string, Operation>>;
  components: { schemas: Record<string, SchemaNode> };
};

type Helper =
  | "getJson"
  | "postJson"
  | "putJson"
  | "patchJson"
  | "deleteJson"
  | "downloadBlob"
  | "postSse";

const HELPER_METHOD: Record<Helper, string> = {
  getJson: "get",
  postJson: "post",
  putJson: "put",
  patchJson: "patch",
  deleteJson: "delete",
  downloadBlob: "get",
  postSse: "post",
};

const HELPER_PATTERN = /^(getJson|postJson|putJson|patchJson|deleteJson|downloadBlob|postSse)$/;

function findRepoRoot(start: string): string {
  let directory = path.resolve(start);
  for (;;) {
    if (existsSync(path.join(directory, "interfaces/contracts/schema.json"))) return directory;
    const parent = path.dirname(directory);
    if (parent === directory) throw new Error("interfaces/contracts/schema.json not found");
    directory = parent;
  }
}

const repoRoot = findRepoRoot(process.cwd());
const schema = JSON.parse(
  readFileSync(path.join(repoRoot, "interfaces/contracts/schema.json"), "utf8"),
) as Schema;
const libDir = path.join(repoRoot, "vibe-trading/frontend/lib");
const apiSourcePath = path.join(libDir, "api.ts");
const apiSource = readFileSync(apiSourcePath, "utf8");
const optionsSource = readFileSync(path.join(libDir, "options.ts"), "utf8");
const diagnosticsSource = readFileSync(path.join(libDir, "surfaceDiagnostics.ts"), "utf8");

interface Call {
  helper: Helper;
  start: number;
  args: string[];
}

function skipString(source: string, start: number): number {
  const quote = source[start];
  let i = start + 1;
  while (i < source.length) {
    if (source[i] === "\\") {
      i += 2;
      continue;
    }
    if (source[i] === quote) return i + 1;
    i += 1;
  }
  return i;
}

function skipTypeArgs(source: string, start: number): number {
  let depth = 0;
  let i = start;
  while (i < source.length) {
    const ch = source[i];
    if (ch === "'" || ch === '"' || ch === "`") {
      i = skipString(source, i);
      continue;
    }
    if (ch === "<") depth += 1;
    else if (ch === ">") {
      depth -= 1;
      if (depth === 0) return i + 1;
    }
    i += 1;
  }
  return i;
}

function findMatching(source: string, openIndex: number, open: string, close: string): number {
  let depth = 0;
  let i = openIndex;
  while (i < source.length) {
    const ch = source[i];
    if (ch === "/" && source[i + 1] === "/") {
      const nl = source.indexOf("\n", i + 2);
      i = nl < 0 ? source.length : nl + 1;
      continue;
    }
    if (ch === "/" && source[i + 1] === "*") {
      const end = source.indexOf("*/", i + 2);
      i = end < 0 ? source.length : end + 2;
      continue;
    }
    if (ch === "'" || ch === '"' || ch === "`") {
      i = skipString(source, i);
      continue;
    }
    if (ch === open) depth += 1;
    else if (ch === close) {
      depth -= 1;
      if (depth === 0) return i;
    }
    i += 1;
  }
  throw new Error(`unbalanced ${open}${close} at ${openIndex}`);
}

function splitTopLevel(source: string): string[] {
  const parts: string[] = [];
  let depth = 0;
  let start = 0;
  let i = 0;
  while (i < source.length) {
    const ch = source[i];
    if (ch === "/" && source[i + 1] === "/") {
      const nl = source.indexOf("\n", i + 2);
      i = nl < 0 ? source.length : nl + 1;
      continue;
    }
    if (ch === "/" && source[i + 1] === "*") {
      const end = source.indexOf("*/", i + 2);
      i = end < 0 ? source.length : end + 2;
      continue;
    }
    if (ch === "'" || ch === '"' || ch === "`") {
      i = skipString(source, i);
      continue;
    }
    if (ch === "(" || ch === "{" || ch === "[") depth += 1;
    else if (ch === ")" || ch === "}" || ch === "]") depth -= 1;
    else if (ch === "," && depth === 0) {
      parts.push(source.slice(start, i).trim());
      start = i + 1;
    }
    i += 1;
  }
  const tail = source.slice(start).trim();
  if (tail) parts.push(tail);
  return parts;
}

function findCalls(source: string): Call[] {
  const calls: Call[] = [];
  const token = /\b(getJson|postJson|putJson|patchJson|deleteJson|downloadBlob|postSse)\b/g;
  let match: RegExpExecArray | null;
  while ((match = token.exec(source))) {
    let i = match.index + match[0].length;
    while (/\s/.test(source[i] ?? "")) i += 1;
    if (source[i] === "<") {
      i = skipTypeArgs(source, i);
      while (/\s/.test(source[i] ?? "")) i += 1;
    }
    if (source[i] !== "(") continue;
    const close = findMatching(source, i, "(", ")");
    calls.push({
      helper: match[1] as Helper,
      start: match.index,
      args: splitTopLevel(source.slice(i + 1, close)),
    });
    token.lastIndex = close + 1;
  }
  return calls;
}

function unquotePath(argument: string): string {
  const expr = argument.trim();
  if (expr.startsWith("`") && expr.endsWith("`")) return expr.slice(1, -1);
  if ((expr.startsWith('"') && expr.endsWith('"')) || (expr.startsWith("'") && expr.endsWith("'"))) {
    return expr.slice(1, -1);
  }
  throw new Error(`unsupported path expression: ${expr}`);
}

function objectKeys(expr: string): { keys: string[]; spread: boolean } {
  const trimmed = expr.trim();
  if (!trimmed.startsWith("{") || !trimmed.endsWith("}")) {
    throw new Error(`not an object literal: ${trimmed}`);
  }
  const keys: string[] = [];
  let spread = false;
  for (const part of splitTopLevel(trimmed.slice(1, -1))) {
    if (!part) continue;
    if (part.startsWith("...")) {
      spread = true;
      continue;
    }
    const key = /^(?:["']([^"']+)["']|([A-Za-z_$][\w$]*))\s*(?::|$)/.exec(part);
    if (!key) throw new Error(`cannot read object key from: ${part}`);
    keys.push(key[1] ?? key[2]);
  }
  return { keys, spread };
}

function parsePath(rawTemplate: string): { path: string; queryKeys: string[]; querySpread: boolean } {
  let content = rawTemplate;
  const queryKeys: string[] = [];
  let querySpread = false;
  const qsStart = /\$\{\s*qs\s*\(/;
  for (;;) {
    const qs = qsStart.exec(content);
    if (!qs) break;
    const openParen = qs.index + qs[0].length - 1;
    const closeParen = findMatching(content, openParen, "(", ")");
    const [queryArg] = splitTopLevel(content.slice(openParen + 1, closeParen));
    if (queryArg) {
      const parsed = objectKeys(queryArg);
      queryKeys.push(...parsed.keys);
      querySpread ||= parsed.spread;
    }
    let end = closeParen + 1;
    if (content[end] === "}") end += 1;
    content = content.slice(0, qs.index) + content.slice(end);
  }
  const path = content.replace(/\$\{[^}]*\}/g, "{param}").replace(/\/+$/, "") || "/";
  return { path, queryKeys, querySpread };
}

function pathMatches(path: string, schemaPath: string): boolean {
  const actual = path.split("/");
  const expected = schemaPath.split("/");
  if (actual.length !== expected.length) return false;
  return expected.every((segment, index) => {
    if (segment.includes("{")) return actual[index].length > 0;
    return segment === actual[index];
  });
}

function componentProps(node: SchemaNode): { keys: Set<string>; required: Set<string> } {
  if (node.$ref) {
    const name = node.$ref.split("/").pop();
    const target = name ? schema.components.schemas[name] : undefined;
    if (!target) throw new Error(`unresolved schema ref: ${node.$ref}`);
    return componentProps(target);
  }
  const keys = new Set<string>(Object.keys(node.properties ?? {}));
  const required = new Set<string>(node.required ?? []);
  for (const branch of node.allOf ?? []) {
    const resolved = componentProps(branch);
    resolved.keys.forEach((key) => keys.add(key));
    resolved.required.forEach((key) => required.add(key));
  }
  for (const list of [node.anyOf, node.oneOf]) {
    if (!list) continue;
    const realBranches = list.filter((branch) => branch.type !== "null");
    const resolvedBranches = realBranches.map(componentProps);
    resolvedBranches.forEach((resolved) => resolved.keys.forEach((key) => keys.add(key)));
    if (resolvedBranches.length) {
      const common = [...resolvedBranches[0].required].filter((key) =>
        resolvedBranches.every((resolved) => resolved.required.has(key)),
      );
      common.forEach((key) => required.add(key));
    }
  }
  return { keys, required };
}

const aliases = new Map<string, string>();
for (const match of apiSource.matchAll(/export\s+type\s+(\w+)\s*=\s*S\["(\w+)"\]/g)) {
  aliases.set(match[1], match[2]);
}

function interfaceKeys(source: string, name: string): string[] | null {
  const header = new RegExp(`interface\\s+${name}\\b[^{]*\\{`).exec(source);
  if (!header) return null;
  const open = header.index + header[0].length - 1;
  const close = findMatching(source, open, "{", "}");
  const body = source.slice(open + 1, close);
  const keys: string[] = [];
  for (const line of body.split("\n")) {
    const match = /^\s*(?:readonly\s+)?(?:["']([^"']+)["']|([A-Za-z_$][\w$]*))\??\s*:/.exec(line);
    if (match) keys.push(match[1] ?? match[2]);
  }
  return keys;
}

function bodyParamType(call: Call): string {
  const before = apiSource.slice(0, call.start);
  const matches = [...before.matchAll(/\bbody\s*:\s*([^,)=]+)/g)];
  const raw = matches.at(-1)?.[1]?.trim();
  if (!raw) throw new Error(`cannot resolve body parameter type for ${call.helper} at ${call.start}`);
  return raw;
}

function resolveCallBodyType(typeName: string): { keys: string[]; component?: string } {
  const direct = /^S\[\s*["'](\w+)["']\s*\]$/.exec(typeName);
  if (direct) {
    const props = componentProps({ $ref: `#/components/schemas/${direct[1]}` });
    return { keys: [...props.keys], component: direct[1] };
  }
  const alias = aliases.get(typeName);
  if (alias) {
    const props = componentProps({ $ref: `#/components/schemas/${alias}` });
    return { keys: [...props.keys], component: alias };
  }
  for (const source of [apiSource, optionsSource, diagnosticsSource]) {
    const keys = interfaceKeys(source, typeName);
    if (keys) return { keys };
  }
  if (schema.components.schemas[typeName]) {
    const props = componentProps({ $ref: `#/components/schemas/${typeName}` });
    return { keys: [...props.keys], component: typeName };
  }
  throw new Error(`cannot resolve body type ${typeName}`);
}

function bodySchemaFor(operation: Operation): SchemaNode | undefined {
  return operation.requestBody?.content?.["application/json"]?.schema;
}

describe("api.ts -> schema.json", () => {
  it("checks each call's method, path, query keys and body against the schema", () => {
    const calls = findCalls(apiSource);
    expect(calls.length).toBeGreaterThanOrEqual(40);
    const failures: string[] = [];

    for (const call of calls) {
      const rawPath = call.args[0];
      if (!rawPath) {
        failures.push(`${call.helper}: missing path argument`);
        continue;
      }
      const method = HELPER_METHOD[call.helper];
      let parsed: ReturnType<typeof parsePath>;
      try {
        parsed = parsePath(unquotePath(rawPath));
      } catch (error) {
        failures.push(`${call.helper}(${rawPath}): ${(error as Error).message}`);
        continue;
      }
      const matchingPaths = Object.keys(schema.paths).filter((schemaPath) =>
        pathMatches(parsed.path, schemaPath),
      );
      const matchedPath = matchingPaths.find((schemaPath) => schema.paths[schemaPath][method]);
      if (!matchedPath) {
        failures.push(
          `${method.toUpperCase()} ${parsed.path}: no schema operation` +
            (matchingPaths.length ? ` (same path exists: ${matchingPaths.join(", ")})` : ""),
        );
        continue;
      }
      const operation = schema.paths[matchedPath][method];
      const queryNames = new Set(
        (operation.parameters ?? [])
          .filter((parameter) => parameter.in === "query" && parameter.name)
          .map((parameter) => parameter.name as string),
      );
      for (const key of parsed.queryKeys) {
        if (!queryNames.has(key)) {
          failures.push(
            `${method.toUpperCase()} ${matchedPath}: query parameter "${key}" is not declared`,
          );
        }
      }

      const bodyHelpers = new Set<Helper>(["postJson", "putJson", "patchJson", "postSse"]);
      const bodyArg = call.args[1]?.trim();
      const hasBody =
        bodyHelpers.has(call.helper) &&
        bodyArg !== undefined &&
        bodyArg !== "undefined" &&
        bodyArg !== "null";
      if (!hasBody) continue;
      const schemaBody = bodySchemaFor(operation);
      if (!schemaBody) {
        if (!bodyArg.startsWith("{") || !bodyArg.endsWith("}") || objectKeys(bodyArg).keys.length > 0) {
          failures.push(
            `${method.toUpperCase()} ${matchedPath}: sends a body but schema declares no requestBody`,
          );
        }
        continue;
      }
      const allowed = componentProps(schemaBody);
      if (bodyArg.startsWith("{") && bodyArg.endsWith("}")) {
        let keys: string[];
        try {
          keys = objectKeys(bodyArg).keys;
        } catch (error) {
          failures.push(`${method.toUpperCase()} ${matchedPath}: ${(error as Error).message}`);
          continue;
        }
        for (const key of keys) {
          if (!allowed.keys.has(key)) {
            failures.push(
              `${method.toUpperCase()} ${matchedPath}: body field "${key}" is not in schema`,
            );
          }
        }
        for (const key of allowed.required) {
          if (!keys.includes(key)) {
            failures.push(
              `${method.toUpperCase()} ${matchedPath}: required body field "${key}" is omitted`,
            );
          }
        }
        continue;
      }
      if (/^[A-Za-z_$][\w$]*$/.test(bodyArg)) {
        let resolved: ReturnType<typeof resolveCallBodyType>;
        try {
          resolved = resolveCallBodyType(bodyParamType(call));
        } catch (error) {
          failures.push(`${method.toUpperCase()} ${matchedPath}: ${(error as Error).message}`);
          continue;
        }
        for (const key of resolved.keys) {
          if (!allowed.keys.has(key)) {
            failures.push(
              `${method.toUpperCase()} ${matchedPath}: ${bodyParamType(call)} field "${key}" is not in schema`,
            );
          }
        }
        for (const key of allowed.required) {
          if (!resolved.keys.includes(key)) {
            failures.push(
              `${method.toUpperCase()} ${matchedPath}: ${bodyParamType(call)} lacks required field "${key}"`,
            );
          }
        }
        continue;
      }
      failures.push(`${method.toUpperCase()} ${matchedPath}: unsupported body expression ${bodyArg}`);
    }

    expect(failures).toEqual([]);
  });
});
