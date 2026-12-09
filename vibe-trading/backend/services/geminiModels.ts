/**
 * Real Gemini model catalogue via the provider's models.list endpoint.
 * The key travels in the `x-goog-api-key` header (never the URL, which
 * gets logged). Throws on any transport/HTTP failure — callers surface
 * that as unavailable instead of falling back to invented model names.
 */
export async function fetchGeminiModelIds(apiKey: string): Promise<string[]> {
  const resp = await fetch("https://generativelanguage.googleapis.com/v1beta/models", {
    headers: { "x-goog-api-key": apiKey, Accept: "application/json" },
    signal: AbortSignal.timeout(12_000),
  });
  if (!resp.ok) {
    throw new Error(`Gemini models HTTP ${resp.status}`);
  }
  const payload = (await resp.json().catch(() => null)) as {
    models?: Array<{ name?: string; supportedGenerationMethods?: string[] }>;
  } | null;
  if (!payload || !Array.isArray(payload.models)) {
    throw new Error("Gemini models response missing models array");
  }
  return payload.models
    .filter((m) => typeof m.name === "string" && m.supportedGenerationMethods?.includes("generateContent"))
    .map((m) => (m.name as string).replace(/^models\//, ""));
}
