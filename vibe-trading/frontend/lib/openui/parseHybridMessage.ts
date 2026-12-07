export type MessageSegment =
  | { kind: "markdown"; text: string }
  | { kind: "openui"; code: string; complete: boolean };

const OPENUI_OPEN_RE = /^[ \t]*```openui(?:-lang)?[ \t]*$/i;
const OPENUI_CLOSE_RE = /^[ \t]*```[ \t]*$/;
const MD_FENCE_OPEN_RE = /^[ \t]*(`{3,}|~{3,})(.*)$/;
const MD_FENCE_CLOSE_RE = /^[ \t]*(`{3,}|~{3,})[ \t]*$/;

/**
 * Split an assistant message into interleaved markdown and OpenUI Lang segments.
 * Preserves non-OpenUI fenced code blocks (e.g. ```ts, ```python) inside markdown
 * segments and marks unclosed ```openui / ```openui-lang blocks as incomplete
 * while streaming.
 */
export function parseHybridMessage(content: string): MessageSegment[] {
  if (!content) return [];

  const segments: MessageSegment[] = [];
  const len = content.length;

  let pos = 0;
  let mdStart = 0;
  let hasOpenUI = false;
  let inOpenUI = false;
  let openuiCodeStart = 0;
  let mdFenceChar: "`" | "~" | null = null;
  let mdFenceLen = 0;

  const pushMarkdown = (endIdx: number) => {
    if (endIdx <= mdStart) return;
    const text = content.slice(mdStart, endIdx);
    if (text.trim().length > 0) {
      segments.push({ kind: "markdown", text });
    }
  };

  while (pos < len) {
    const nlIdx = content.indexOf("\n", pos);
    const lineEnd = nlIdx === -1 ? len : nlIdx;
    const nextPos = nlIdx === -1 ? len : nlIdx + 1;
    const rawLine = content.slice(pos, lineEnd);
    const line = rawLine.endsWith("\r") ? rawLine.slice(0, -1) : rawLine;

    if (inOpenUI) {
      if (OPENUI_CLOSE_RE.test(line)) {
        const code = content.slice(openuiCodeStart, pos).replace(/\r?\n$/, "");
        segments.push({ kind: "openui", code, complete: true });
        inOpenUI = false;
        mdStart = nextPos;
      }
    } else if (mdFenceChar !== null) {
      const closeMatch = line.match(MD_FENCE_CLOSE_RE);
      if (
        closeMatch &&
        closeMatch[1][0] === mdFenceChar &&
        closeMatch[1].length >= mdFenceLen
      ) {
        mdFenceChar = null;
        mdFenceLen = 0;
      }
    } else if (OPENUI_OPEN_RE.test(line)) {
      pushMarkdown(pos);
      hasOpenUI = true;
      inOpenUI = true;
      openuiCodeStart = nextPos;
    } else {
      const fenceMatch = line.match(MD_FENCE_OPEN_RE);
      if (fenceMatch) {
        const marker = fenceMatch[1];
        const info = fenceMatch[2];
        const char = marker[0] as "`" | "~";
        // Per CommonMark, backtick fence info strings cannot contain backticks.
        if (char !== "`" || !info.includes("`")) {
          mdFenceChar = char;
          mdFenceLen = marker.length;
        }
      }
    }

    pos = nextPos;
  }

  if (inOpenUI) {
    segments.push({
      kind: "openui",
      code: content.slice(openuiCodeStart),
      complete: false,
    });
    return segments;
  }

  if (!hasOpenUI) {
    return [{ kind: "markdown", text: content }];
  }

  pushMarkdown(len);
  return segments;
}
