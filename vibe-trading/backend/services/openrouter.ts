export interface OpenRouterModelDetail {
  id: string;
  name: string;
  description?: string;
  context_length?: number;
  is_free: boolean;
  supports_reasoning: boolean;
  input_modalities: string[];
  output_modalities: string[];
  pricing_prompt?: string;
  pricing_completion?: string;
}

export interface OpenRouterModelsCatalog {
  models: string[];
  free_models: string[];
  source: "provider" | "default";
  effort_levels: Record<string, string[]>;
  default_effort_levels: Record<string, string>;
  model_labels: Record<string, string>;
  model_details: Record<string, OpenRouterModelDetail>;
}

export interface OpenRouterToolCall {
  id: string;
  type: "function";
  function: {
    name: string;
    arguments: string;
  };
}

export interface OpenRouterToolSpec {
  type: "function";
  function: {
    name: string;
    description: string;
    parameters: Record<string, unknown>;
  };
}

export interface OpenRouterChatMessage {
  role: "system" | "user" | "assistant" | "tool";
  content: string | null;
  tool_calls?: OpenRouterToolCall[];
  tool_call_id?: string;
  name?: string;
}

export const OPENROUTER_DEFAULT_BASE_URL = "https://openrouter.ai/api/v1";
export const OPENROUTER_DEFAULT_MODEL = "openrouter/free";

export const DEFAULT_OPENROUTER_FREE_MODELS: Array<{
  id: string;
  name: string;
  context_length: number;
  supports_reasoning: boolean;
  input_modalities?: string[];
}> = [
  {
    id: "openrouter/free",
    name: "Free Models Router",
    context_length: 200000,
    supports_reasoning: true,
    input_modalities: ["text", "image"],
  },
  {
    id: "google/gemma-4-31b-it:free",
    name: "Google: Gemma 4 31B (free)",
    context_length: 262144,
    supports_reasoning: true,
    input_modalities: ["text", "image", "video"],
  },
  {
    id: "google/gemma-4-26b-a4b-it:free",
    name: "Google: Gemma 4 26B A4B (free)",
    context_length: 262144,
    supports_reasoning: true,
    input_modalities: ["text", "image", "video"],
  },
  {
    id: "nvidia/nemotron-3-ultra-550b-a55b:free",
    name: "NVIDIA: Nemotron 3 Ultra (free)",
    context_length: 1000000,
    supports_reasoning: true,
  },
  {
    id: "nvidia/nemotron-3.5-lightning:free",
    name: "NVIDIA: Nemotron 3.5 Lightning (free)",
    context_length: 1000000,
    supports_reasoning: true,
  },
  {
    id: "nvidia/nemotron-3.5-super-vl:free",
    name: "NVIDIA: Nemotron 3.5 Super VL (free)",
    context_length: 1000000,
    supports_reasoning: true,
    input_modalities: ["text", "image", "video"],
  },
  {
    id: "baidu/ernie-5.5-flash-preview:free",
    name: "Baidu: ERNIE-5.5-Flash-Preview (free)",
    context_length: 1024000,
    supports_reasoning: true,
  },
  {
    id: "recursive/flint-v1.1:free",
    name: "Recursive: Flint 1.1 (free)",
    context_length: 262144,
    supports_reasoning: true,
  },
  {
    id: "particle-ai/particle-1:free",
    name: "Particle AI: Particle-1 (free)",
    context_length: 1048576,
    supports_reasoning: true,
    input_modalities: ["text", "image"],
  },
  {
    id: "liquid/lfm-3-1.7b:free",
    name: "LiquidAI: LFM3-1.7B (free)",
    context_length: 262144,
    supports_reasoning: true,
  },
];

export function isConfiguredApiKey(value?: string | null): boolean {
  const trimmed = (value ?? "").trim();
  if (!trimmed) return false;
  if (/^MY_[A-Z0-9_]+$/i.test(trimmed)) return false;
  return true;
}

export function normalizeBaseUrl(baseUrl?: string | null): string {
  const raw = (baseUrl ?? "").trim() || OPENROUTER_DEFAULT_BASE_URL;
  return raw.replace(/\/+$/, "");
}

function formatContextShort(ctx?: number): string {
  if (!ctx || ctx <= 0) return "";
  if (ctx >= 1_000_000) return `${Math.round(ctx / 100_000) / 10}M ctx`;
  return `${Math.round(ctx / 1000)}K ctx`;
}

function buildFallbackCatalog(): OpenRouterModelsCatalog {
  const models: string[] = [];
  const free_models: string[] = [];
  const effort_levels: Record<string, string[]> = {};
  const default_effort_levels: Record<string, string> = {};
  const model_labels: Record<string, string> = {};
  const model_details: Record<string, OpenRouterModelDetail> = {};

  for (const item of DEFAULT_OPENROUTER_FREE_MODELS) {
    models.push(item.id);
    free_models.push(item.id);
    effort_levels[item.id] = item.supports_reasoning ? ["low", "medium", "high"] : [];
    if (item.supports_reasoning) default_effort_levels[item.id] = "medium";
    const ctxText = formatContextShort(item.context_length);
    model_labels[item.id] = `Free${ctxText ? ` · ${ctxText}` : ""} · ${item.name}`;
    model_details[item.id] = {
      id: item.id,
      name: item.name,
      context_length: item.context_length,
      is_free: true,
      supports_reasoning: item.supports_reasoning,
      input_modalities: item.input_modalities ?? ["text"],
      output_modalities: ["text"],
      pricing_prompt: "0",
      pricing_completion: "0",
    };
  }

  return {
    models,
    free_models,
    source: "default",
    effort_levels,
    default_effort_levels,
    model_labels,
    model_details,
  };
}

interface RawOpenRouterModel {
  id?: string;
  name?: string;
  description?: string;
  context_length?: number;
  pricing?: { prompt?: string; completion?: string };
  architecture?: { input_modalities?: string[]; output_modalities?: string[] };
  supported_parameters?: string[];
}

let cachedCatalog: { baseUrl: string; expiresAt: number; data: OpenRouterModelsCatalog } | null = null;
const CACHE_TTL_MS = 5 * 60_000;

export async function fetchOpenRouterModels(opts: {
  baseUrl?: string;
  apiKey?: string;
  refresh?: boolean;
} = {}): Promise<OpenRouterModelsCatalog> {
  const baseUrl = normalizeBaseUrl(opts.baseUrl);
  if (!opts.refresh && cachedCatalog && cachedCatalog.baseUrl === baseUrl && Date.now() < cachedCatalog.expiresAt) {
    return cachedCatalog.data;
  }

  const headers: Record<string, string> = {
    Accept: "application/json",
    "HTTP-Referer": process.env.APP_URL || "http://localhost:3090",
    "X-Title": "Vibe-Trading",
  };
  if (isConfiguredApiKey(opts.apiKey)) {
    headers.Authorization = `Bearer ${opts.apiKey!.trim()}`;
  }

  try {
    const resp = await fetch(`${baseUrl}/models`, {
      headers,
      signal: AbortSignal.timeout(12_000),
    });
    if (!resp.ok) {
      throw new Error(`OpenRouter models HTTP ${resp.status}`);
    }
    const payload = (await resp.json()) as { data?: RawOpenRouterModel[] };
    const rawList = Array.isArray(payload.data) ? payload.data : [];
    if (rawList.length === 0) {
      return buildFallbackCatalog();
    }

    const detailsList: OpenRouterModelDetail[] = [];
    for (const m of rawList) {
      if (!m?.id) continue;
      const outMods = Array.isArray(m.architecture?.output_modalities)
        ? m.architecture!.output_modalities
        : ["text"];
      if (!outMods.includes("text") || outMods.includes("audio")) continue;

      const promptPrice = m.pricing?.prompt;
      const completionPrice = m.pricing?.completion;
      const isFree =
        m.id === OPENROUTER_DEFAULT_MODEL ||
        m.id.endsWith(":free") ||
        (promptPrice !== undefined &&
          completionPrice !== undefined &&
          Number(promptPrice) === 0 &&
          Number(completionPrice) === 0);

      const supportsReasoning = Boolean(
        m.supported_parameters?.includes("reasoning") ||
          m.supported_parameters?.includes("include_reasoning"),
      );

      detailsList.push({
        id: m.id,
        name: (m.name || m.id).trim(),
        description: typeof m.description === "string" ? m.description.slice(0, 280) : undefined,
        context_length: typeof m.context_length === "number" ? m.context_length : undefined,
        is_free: isFree,
        supports_reasoning: supportsReasoning,
        input_modalities: Array.isArray(m.architecture?.input_modalities)
          ? m.architecture!.input_modalities
          : ["text"],
        output_modalities: outMods,
        pricing_prompt: promptPrice,
        pricing_completion: completionPrice,
      });
    }

    detailsList.sort((a, b) => {
      if (a.id === OPENROUTER_DEFAULT_MODEL && b.id !== OPENROUTER_DEFAULT_MODEL) return -1;
      if (b.id === OPENROUTER_DEFAULT_MODEL && a.id !== OPENROUTER_DEFAULT_MODEL) return 1;
      if (a.is_free !== b.is_free) return a.is_free ? -1 : 1;
      if (a.is_free && b.is_free) {
        return (b.context_length ?? 0) - (a.context_length ?? 0);
      }
      return a.id.localeCompare(b.id);
    });

    const models: string[] = [];
    const free_models: string[] = [];
    const effort_levels: Record<string, string[]> = {};
    const default_effort_levels: Record<string, string> = {};
    const model_labels: Record<string, string> = {};
    const model_details: Record<string, OpenRouterModelDetail> = {};

    for (const d of detailsList) {
      models.push(d.id);
      if (d.is_free) free_models.push(d.id);
      effort_levels[d.id] = d.supports_reasoning ? ["low", "medium", "high"] : [];
      if (d.supports_reasoning) default_effort_levels[d.id] = "medium";
      const ctxText = formatContextShort(d.context_length);
      const badge = d.is_free ? "Free" : "";
      const prefix = [badge, ctxText].filter(Boolean).join(" · ");
      model_labels[d.id] = prefix ? `${prefix} · ${d.name}` : d.name;
      model_details[d.id] = d;
    }

    const catalog: OpenRouterModelsCatalog = {
      models,
      free_models,
      source: "provider",
      effort_levels,
      default_effort_levels,
      model_labels,
      model_details,
    };
    cachedCatalog = { baseUrl, expiresAt: Date.now() + CACHE_TTL_MS, data: catalog };
    return catalog;
  } catch {
    return buildFallbackCatalog();
  }
}

async function parseErrorMessage(resp: Response): Promise<string> {
  const errText = await resp.text();
  let msg = `OpenRouter HTTP ${resp.status}`;
  try {
    const parsed = JSON.parse(errText) as { error?: { message?: string } };
    if (parsed?.error?.message) msg = parsed.error.message;
  } catch {
    if (errText.trim()) msg = errText.slice(0, 240);
  }
  return msg;
}

function isToolUnsupportedError(status: number, msg: string): boolean {
  return (
    (status === 400 || status === 404 || status === 422) &&
    /tool|function|no endpoints found/i.test(msg)
  );
}

async function fetchOpenRouterWithFallbacks(opts: {
  baseUrl: string;
  apiKey: string;
  body: Record<string, unknown>;
  signal?: AbortSignal;
}): Promise<{ resp: Response; bodyUsed: Record<string, unknown> }> {
  const doFetch = async (payload: Record<string, unknown>) =>
    fetch(`${opts.baseUrl}/chat/completions`, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        Authorization: `Bearer ${opts.apiKey.trim()}`,
        "HTTP-Referer": process.env.APP_URL || "http://localhost:3090",
        "X-Title": "Vibe-Trading",
      },
      body: JSON.stringify(payload),
      signal: opts.signal,
    });

  let currentBody = { ...opts.body };
  let resp = await doFetch(currentBody);

  if (!resp.ok && currentBody.reasoning && resp.status === 400) {
    const retryBody = { ...currentBody };
    delete retryBody.reasoning;
    resp = await doFetch(retryBody);
    currentBody = retryBody;
  }

  if (!resp.ok && currentBody.tools) {
    const msg = await parseErrorMessage(resp);
    if (isToolUnsupportedError(resp.status, msg)) {
      // If a user selected a non-tool-capable model, first try routing through openrouter/free if different
      if (currentBody.model !== OPENROUTER_DEFAULT_MODEL) {
        const routerBody = { ...currentBody, model: OPENROUTER_DEFAULT_MODEL };
        const routerResp = await doFetch(routerBody);
        if (routerResp.ok) {
          return { resp: routerResp, bodyUsed: routerBody };
        }
        // Check if even openrouter/free failed on tool routing; if so strip tools cleanly
        const noToolsBody = { ...currentBody };
        delete noToolsBody.tools;
        delete noToolsBody.tool_choice;
        const plainResp = await doFetch(noToolsBody);
        return { resp: plainResp, bodyUsed: noToolsBody };
      }
      const noToolsBody = { ...currentBody };
      delete noToolsBody.tools;
      delete noToolsBody.tool_choice;
      const plainResp = await doFetch(noToolsBody);
      return { resp: plainResp, bodyUsed: noToolsBody };
    }
    throw new Error(msg);
  }

  return { resp, bodyUsed: currentBody };
}

export async function callOpenRouterCompletion(opts: {
  baseUrl?: string;
  apiKey: string;
  model: string;
  messages: OpenRouterChatMessage[];
  tools?: OpenRouterToolSpec[];
  toolChoice?: "auto" | "none" | "required";
  temperature?: number;
  maxTokens?: number;
  reasoningEffort?: string;
  signal?: AbortSignal;
}): Promise<{
  text: string;
  toolCalls: OpenRouterToolCall[];
  finishReason: string | null;
  inputTokens: number;
  outputTokens: number;
  resolvedModel: string;
}> {
  const baseUrl = normalizeBaseUrl(opts.baseUrl);
  const body: Record<string, unknown> = {
    model: opts.model,
    messages: opts.messages,
    temperature: opts.temperature ?? 0.2,
  };
  if (opts.tools && opts.tools.length > 0) {
    body.tools = opts.tools;
    body.tool_choice = opts.toolChoice ?? "auto";
  }
  if (opts.maxTokens) body.max_tokens = opts.maxTokens;
  if (opts.reasoningEffort && ["low", "medium", "high"].includes(opts.reasoningEffort)) {
    body.reasoning = { effort: opts.reasoningEffort };
  }

  const { resp } = await fetchOpenRouterWithFallbacks({
    baseUrl,
    apiKey: opts.apiKey,
    body,
    signal: opts.signal,
  });

  if (!resp.ok) {
    throw new Error(await parseErrorMessage(resp));
  }

  const json = (await resp.json()) as {
    model?: string;
    choices?: Array<{
      finish_reason?: string | null;
      message?: {
        content?: string | null;
        tool_calls?: Array<{
          id?: string;
          type?: string;
          function?: { name?: string; arguments?: string };
        }>;
      };
    }>;
    usage?: { prompt_tokens?: number; completion_tokens?: number };
  };

  const rawToolCalls = json.choices?.[0]?.message?.tool_calls ?? [];
  const toolCalls: OpenRouterToolCall[] = rawToolCalls
    .filter((tc) => Boolean(tc?.function?.name))
    .map((tc, i) => ({
      id: tc.id || `call_${i}`,
      type: "function",
      function: {
        name: String(tc.function?.name ?? ""),
        arguments: String(tc.function?.arguments ?? "{}"),
      },
    }));

  return {
    text: (json.choices?.[0]?.message?.content ?? "").trim(),
    toolCalls,
    finishReason: json.choices?.[0]?.finish_reason ?? null,
    inputTokens: json.usage?.prompt_tokens ?? 0,
    outputTokens: json.usage?.completion_tokens ?? 0,
    resolvedModel: json.model || opts.model,
  };
}

export async function streamOpenRouterCompletion(opts: {
  baseUrl?: string;
  apiKey: string;
  model: string;
  messages: OpenRouterChatMessage[];
  tools?: OpenRouterToolSpec[];
  toolChoice?: "auto" | "none" | "required";
  temperature?: number;
  reasoningEffort?: string;
  signal?: AbortSignal;
  onTextDelta: (delta: string) => void;
  onReasoningDelta?: (tail: string) => void;
}): Promise<{
  fullText: string;
  toolCalls: OpenRouterToolCall[];
  finishReason: string | null;
  inputTokens: number;
  outputTokens: number;
  resolvedModel: string;
}> {
  const baseUrl = normalizeBaseUrl(opts.baseUrl);
  const body: Record<string, unknown> = {
    model: opts.model,
    messages: opts.messages,
    temperature: opts.temperature ?? 0.2,
    stream: true,
    stream_options: { include_usage: true },
  };
  if (opts.tools && opts.tools.length > 0) {
    body.tools = opts.tools;
    body.tool_choice = opts.toolChoice ?? "auto";
  }
  if (opts.reasoningEffort && ["low", "medium", "high"].includes(opts.reasoningEffort)) {
    body.reasoning = { effort: opts.reasoningEffort };
  }

  const { resp } = await fetchOpenRouterWithFallbacks({
    baseUrl,
    apiKey: opts.apiKey,
    body,
    signal: opts.signal,
  });

  if (!resp.ok) {
    throw new Error(await parseErrorMessage(resp));
  }

  if (!resp.body) {
    throw new Error("OpenRouter returned an empty response stream.");
  }

  const reader = resp.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  let fullText = "";
  let reasoningAccum = "";
  let inputTokens = 0;
  let outputTokens = 0;
  let resolvedModel = opts.model;
  let finishReason: string | null = null;
  const toolAccumulator = new Map<
    number,
    { id: string; name: string; arguments: string }
  >();

  const processLine = (line: string) => {
    const trimmed = line.trim();
    if (!trimmed || !trimmed.startsWith("data:")) return;
    const dataStr = trimmed.slice(5).trim();
    if (!dataStr || dataStr === "[DONE]") return;
    try {
      const chunk = JSON.parse(dataStr) as {
        model?: string;
        error?: { message?: string };
        choices?: Array<{
          finish_reason?: string | null;
          delta?: {
            content?: string | null;
            reasoning?: string | null;
            reasoning_content?: string | null;
            tool_calls?: Array<{
              index?: number;
              id?: string;
              type?: string;
              function?: { name?: string; arguments?: string };
            }>;
          };
        }>;
        usage?: { prompt_tokens?: number; completion_tokens?: number };
      };
      if (chunk.error?.message) {
        throw new Error(chunk.error.message);
      }
      if (chunk.model) resolvedModel = chunk.model;
      const choice = chunk.choices?.[0];
      if (choice?.finish_reason) finishReason = choice.finish_reason;
      const delta = choice?.delta;
      const rDelta = delta?.reasoning ?? delta?.reasoning_content ?? "";
      if (rDelta && opts.onReasoningDelta) {
        reasoningAccum = (reasoningAccum + rDelta).slice(-240);
        opts.onReasoningDelta(reasoningAccum);
      }
      if (delta?.content) {
        fullText += delta.content;
        opts.onTextDelta(delta.content);
      }
      if (Array.isArray(delta?.tool_calls)) {
        for (const tc of delta.tool_calls) {
          const idx = typeof tc.index === "number" ? tc.index : 0;
          const existing = toolAccumulator.get(idx) ?? {
            id: tc.id || `call_${idx}`,
            name: "",
            arguments: "",
          };
          if (tc.id) existing.id = tc.id;
          if (tc.function?.name) existing.name += tc.function.name;
          if (tc.function?.arguments) existing.arguments += tc.function.arguments;
          toolAccumulator.set(idx, existing);
        }
      }
      if (chunk.usage) {
        inputTokens = chunk.usage.prompt_tokens ?? inputTokens;
        outputTokens = chunk.usage.completion_tokens ?? outputTokens;
      }
    } catch (err) {
      if (err instanceof Error && err.message && !err.message.includes("JSON")) {
        throw err;
      }
    }
  };

  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    let nlIdx = buffer.indexOf("\n");
    while (nlIdx !== -1) {
      const line = buffer.slice(0, nlIdx);
      buffer = buffer.slice(nlIdx + 1);
      processLine(line);
      nlIdx = buffer.indexOf("\n");
    }
  }
  if (buffer.trim()) {
    processLine(buffer);
  }

  const toolCalls: OpenRouterToolCall[] = Array.from(toolAccumulator.entries())
    .sort((a, b) => a[0] - b[0])
    .map(([, v]) => ({
      id: v.id,
      type: "function" as const,
      function: {
        name: v.name.trim(),
        arguments: v.arguments.trim() || "{}",
      },
    }))
    .filter((tc) => Boolean(tc.function.name));

  return { fullText, toolCalls, finishReason, inputTokens, outputTokens, resolvedModel };
}
