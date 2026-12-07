import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  Check,
  ChevronDown,
  Cpu,
  FlaskConical,
  Loader2,
  RefreshCw,
  Search,
  Sparkles,
  X,
} from "lucide-react";
import { useTranslation } from "react-i18next";
import { toast } from "sonner";
import {
  api,
  type LLMModelDetail,
  type LLMModelsResponse,
  type LLMModelTestResponse,
  type LLMSettings,
} from "@/lib/api";
import { effortLabelKey } from "@/lib/reasoningEffort";

interface Props {
  settings: LLMSettings | null;
  runtimeProvider?: string;
  runtimeModel?: string;
  runtimeReasoningEffort?: string;
  onSettingsUpdated?: (updated: LLMSettings) => void;
}

function isFreeModelId(modelId: string, detail?: LLMModelDetail): boolean {
  if (detail) return detail.is_free;
  return modelId === "openrouter/free" || modelId.endsWith(":free");
}

function formatContext(ctx?: number): string {
  if (!ctx || ctx <= 0) return "—";
  if (ctx >= 1_000_000) return `${(ctx / 1_000_000).toFixed(ctx % 1_000_000 === 0 ? 0 : 1)}M`;
  return `${Math.round(ctx / 1000)}K`;
}

function formatPricePerMillion(raw?: string): string {
  if (raw === undefined || raw === "") return "—";
  const num = Number(raw);
  if (!Number.isFinite(num) || num === 0) return "$0";
  const perM = num * 1_000_000;
  return perM < 0.01 ? `$${perM.toFixed(4)}/1M` : `$${perM.toFixed(2)}/1M`;
}

export function ModelRuntimeBar({
  settings,
  runtimeProvider,
  runtimeModel,
  runtimeReasoningEffort,
  onSettingsUpdated,
}: Props) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  const [filterMode, setFilterMode] = useState<"free" | "all">("free");
  const [search, setSearch] = useState("");
  const [loadingModels, setLoadingModels] = useState(false);
  const [savingModel, setSavingModel] = useState<string | null>(null);
  const [catalogByProvider, setCatalogByProvider] = useState<Record<string, LLMModelsResponse>>({});
  const [selectedProviderName, setSelectedProviderName] = useState<string>("");
  const [inspectedModel, setInspectedModel] = useState<string>("");
  const [testingModel, setTestingModel] = useState<string | null>(null);
  const [testResults, setTestResults] = useState<Record<string, LLMModelTestResponse>>({});
  const rootRef = useRef<HTMLDivElement>(null);

  const activeProviderId = runtimeProvider || settings?.provider || "";
  const activeModel = runtimeModel || settings?.model_name || "";
  const activeReasoningEffort =
    runtimeReasoningEffort !== undefined
      ? runtimeReasoningEffort
      : settings?.reasoning_effort || "";

  useEffect(() => {
    if (!open) return;
    const onPointerDown = (event: PointerEvent) => {
      if (!rootRef.current?.contains(event.target as Node)) {
        setOpen(false);
      }
    };
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") setOpen(false);
    };
    document.addEventListener("pointerdown", onPointerDown);
    document.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("pointerdown", onPointerDown);
      document.removeEventListener("keydown", onKeyDown);
    };
  }, [open]);

  const loadModelsForProvider = useCallback(
    async (providerName: string, refresh = false) => {
      if (!settings) return;
      const prov = settings.providers.find((p) => p.name === providerName);
      setLoadingModels(true);
      try {
        const res = await api.listLLMModels({
          provider: providerName,
          base_url:
            providerName === settings.provider
              ? settings.base_url
              : prov?.default_base_url,
          refresh,
        });
        setCatalogByProvider((prev) => ({ ...prev, [providerName]: res }));
      } catch (err) {
        toast.error(err instanceof Error ? err.message : "Failed to load models");
      } finally {
        setLoadingModels(false);
      }
    },
    [settings],
  );

  const handleToggleOpen = () => {
    if (!settings) return;
    const next = !open;
    setOpen(next);
    if (next) {
      const targetProv = activeProviderId || settings.provider;
      setSelectedProviderName(targetProv);
      setInspectedModel(activeModel);
      if (targetProv !== "openrouter") {
        setFilterMode("all");
      } else {
        setFilterMode("free");
      }
      if (!catalogByProvider[targetProv]) {
        void loadModelsForProvider(targetProv, false);
      }
    }
  };

  const handleSwitchProviderTab = (provName: string) => {
    setSelectedProviderName(provName);
    setSearch("");
    setFilterMode(provName === "openrouter" ? "free" : "all");
    const prov = settings?.providers.find((p) => p.name === provName);
    if (provName === settings?.provider) {
      setInspectedModel(activeModel);
    } else if (prov) {
      setInspectedModel(prov.default_model);
    }
    if (!catalogByProvider[provName]) {
      void loadModelsForProvider(provName, false);
    }
  };

  const currentProviderTab = selectedProviderName || activeProviderId || settings?.provider || "";
  const activeCatalog = catalogByProvider[currentProviderTab];
  const providerMeta = settings?.providers.find((p) => p.name === currentProviderTab);

  const allProviderModels = useMemo(() => {
    if (activeCatalog?.models?.length) return activeCatalog.models;
    return Array.from(
      new Set([
        ...(currentProviderTab === settings?.provider ? [activeModel] : []),
        ...(providerMeta?.default_model ? [providerMeta.default_model] : []),
        ...(providerMeta?.model_options ?? []),
      ].filter(Boolean)),
    );
  }, [activeCatalog, activeModel, currentProviderTab, providerMeta, settings?.provider]);

  const freeProviderModels = useMemo(() => {
    if (activeCatalog?.free_models?.length) return activeCatalog.free_models;
    return allProviderModels.filter((id) =>
      isFreeModelId(id, activeCatalog?.model_details?.[id]),
    );
  }, [activeCatalog, allProviderModels]);

  const displayedModels = useMemo(() => {
    const base =
      currentProviderTab === "openrouter" && filterMode === "free"
        ? freeProviderModels
        : allProviderModels;
    const q = search.trim().toLowerCase();
    if (!q) return base;
    return base.filter((id) => {
      const detail = activeCatalog?.model_details?.[id];
      const name = (detail?.name || activeCatalog?.model_labels?.[id] || "").toLowerCase();
      return id.toLowerCase().includes(q) || name.includes(q);
    });
  }, [activeCatalog, allProviderModels, currentProviderTab, filterMode, freeProviderModels, search]);

  const handleSelectAndApplyModel = async (modelId: string) => {
    if (!settings) return;
    setInspectedModel(modelId);
    setSavingModel(modelId);
    const prov = settings.providers.find((p) => p.name === currentProviderTab);
    try {
      const updated = await api.updateLLMSettings({
        provider: currentProviderTab || settings.provider,
        model_name: modelId,
        base_url:
          currentProviderTab === settings.provider
            ? settings.base_url
            : (prov?.default_base_url || settings.base_url),
        temperature: settings.temperature,
        timeout_seconds: settings.timeout_seconds,
        max_retries: settings.max_retries,
        reasoning_effort: settings.reasoning_effort,
      });
      onSettingsUpdated?.(updated);
      toast.success(`Switched model to ${modelId}`);
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Failed to switch model");
    } finally {
      setSavingModel(null);
    }
  };

  const handleTestModel = async (modelId: string) => {
    if (!settings || !modelId) return;
    const prov = settings.providers.find((p) => p.name === currentProviderTab);
    setTestingModel(modelId);
    try {
      const res = await api.testLLMModel({
        provider: currentProviderTab || settings.provider,
        model_name: modelId,
        base_url:
          currentProviderTab === settings.provider
            ? settings.base_url
            : (prov?.default_base_url || settings.base_url),
      });
      setTestResults((prev) => ({ ...prev, [modelId]: res }));
    } catch (err) {
      setTestResults((prev) => ({
        ...prev,
        [modelId]: {
          status: "error",
          provider: currentProviderTab,
          model: modelId,
          latency_ms: 0,
          error: err instanceof Error ? err.message : "Test failed",
        },
      }));
    } finally {
      setTestingModel(null);
    }
  };

  const handleEffortChange = async (nextEffort: string) => {
    if (!settings) return;
    try {
      const updated = await api.updateLLMSettings({
        provider: settings.provider,
        model_name: settings.model_name,
        base_url: settings.base_url,
        temperature: settings.temperature,
        timeout_seconds: settings.timeout_seconds,
        max_retries: settings.max_retries,
        reasoning_effort: nextEffort,
      });
      onSettingsUpdated?.(updated);
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Failed to update reasoning effort");
    }
  };

  if (!settings) return null;

  const provider = settings.providers.find((item) => item.name === activeProviderId);
  const providerLabel = provider?.label || activeProviderId || t("agent.unknownProvider");
  const model = activeModel || t("agent.unknownModel");
  const activeDetail = catalogByProvider[activeProviderId]?.model_details?.[model];
  const activeIsFree = activeProviderId === "openrouter" && isFreeModelId(model, activeDetail);

  const effortKey = effortLabelKey(activeReasoningEffort);
  const effortLabel = effortKey ? t(effortKey) : t("settings.providerDefault");
  const availableEfforts = provider?.reasoning_efforts ?? ["low", "medium", "high"];

  const reviewedId = inspectedModel || displayedModels[0] || activeModel;
  const reviewedDetail = activeCatalog?.model_details?.[reviewedId];
  const reviewedIsFree = currentProviderTab === "openrouter" && isFreeModelId(reviewedId, reviewedDetail);
  const reviewedTest = testResults[reviewedId];

  return (
    <div ref={rootRef} className="relative z-30 shrink-0 border-b border-border/70 bg-background/95 px-6 py-2 backdrop-blur-sm">
      <div className="mx-auto flex max-w-3xl items-center gap-2 text-xs">
        <button
          type="button"
          onClick={handleToggleOpen}
          aria-expanded={open}
          aria-label="Select and review chat model"
          className="group inline-flex min-w-0 items-center gap-2 rounded-full border border-border/70 bg-muted/35 px-2.5 py-1 text-left transition-colors hover:border-primary/40 hover:bg-muted/70"
        >
          <span className="relative flex h-2 w-2 shrink-0" aria-hidden="true">
            <span className="absolute inline-flex h-full w-full rounded-full bg-success/30" />
            <span className="relative inline-flex h-2 w-2 rounded-full bg-success" />
          </span>
          <span className="shrink-0 font-medium text-foreground">{providerLabel}</span>
          <span className="text-muted-foreground/60">·</span>
          <span className="truncate font-mono text-[11px] text-muted-foreground group-hover:text-foreground" title={model}>
            {model}
          </span>
          {activeIsFree && (
            <span className="shrink-0 rounded-full bg-emerald-500/15 px-1.5 py-0.5 text-[10px] font-semibold text-emerald-600 dark:text-emerald-400">
              FREE
            </span>
          )}
          <ChevronDown className={`h-3.5 w-3.5 shrink-0 text-muted-foreground transition-transform ${open ? "rotate-180" : ""}`} />
        </button>

        <label className="ml-auto inline-flex shrink-0 items-center gap-1.5 rounded-full border border-border/70 bg-muted/35 px-2.5 py-0.5 text-[10px] text-muted-foreground">
          <Cpu className="h-3 w-3 shrink-0" aria-hidden="true" />
          <span>{t("agent.reasoningStrength")}:</span>
          <select
            aria-label={t("agent.reasoningStrength")}
            value={activeReasoningEffort}
            onChange={(e) => void handleEffortChange(e.target.value)}
            className="cursor-pointer bg-transparent font-medium text-foreground outline-none"
          >
            <option value="">{t("settings.providerDefault")}</option>
            {availableEfforts.map((lvl) => {
              const key = effortLabelKey(lvl);
              return (
                <option key={lvl} value={lvl}>
                  {key ? t(key) : lvl}
                </option>
              );
            })}
          </select>
          <span className="sr-only">{effortLabel}</span>
        </label>
      </div>

      {open && (
        <div
          role="dialog"
          aria-label="Chat model selector and reviewer"
          className="absolute left-1/2 top-full z-50 mt-1 w-[min(46rem,calc(100vw-2rem))] -translate-x-1/2 overflow-hidden rounded-xl border border-border bg-card shadow-2xl"
        >
          {/* Top toolbar */}
          <div className="flex flex-wrap items-center gap-2 border-b border-border/70 bg-muted/30 px-3 py-2.5">
            {settings.providers.length > 1 && (
              <div className="inline-flex rounded-lg border border-border/70 bg-background p-0.5">
                {settings.providers.map((p) => (
                  <button
                    key={p.name}
                    type="button"
                    onClick={() => handleSwitchProviderTab(p.name)}
                    className={`rounded-md px-2.5 py-1 text-xs font-medium transition-colors ${
                      currentProviderTab === p.name
                        ? "bg-primary text-primary-foreground"
                        : "text-muted-foreground hover:text-foreground"
                    }`}
                  >
                    {p.label}
                  </button>
                ))}
              </div>
            )}

            {currentProviderTab === "openrouter" && (
              <div className="inline-flex rounded-lg border border-border/70 bg-background p-0.5">
                <button
                  type="button"
                  onClick={() => setFilterMode("free")}
                  className={`inline-flex items-center gap-1 rounded-md px-2.5 py-1 text-xs font-medium transition-colors ${
                    filterMode === "free"
                      ? "bg-emerald-500/15 text-emerald-700 dark:text-emerald-300"
                      : "text-muted-foreground hover:text-foreground"
                  }`}
                >
                  <Sparkles className="h-3 w-3" />
                  Free ({freeProviderModels.length})
                </button>
                <button
                  type="button"
                  onClick={() => setFilterMode("all")}
                  className={`rounded-md px-2.5 py-1 text-xs font-medium transition-colors ${
                    filterMode === "all"
                      ? "bg-muted text-foreground"
                      : "text-muted-foreground hover:text-foreground"
                  }`}
                >
                  All ({allProviderModels.length})
                </button>
              </div>
            )}

            <div className="relative min-w-[160px] flex-1">
              <Search className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-muted-foreground" />
              <input
                type="text"
                value={search}
                onChange={(e) => setSearch(e.target.value)}
                placeholder="Search models..."
                className="w-full rounded-lg border border-border/70 bg-background py-1 pl-8 pr-2.5 text-xs outline-none focus:border-primary"
              />
            </div>

            <button
              type="button"
              onClick={() => void loadModelsForProvider(currentProviderTab, true)}
              disabled={loadingModels}
              title="Refresh models from OpenRouter"
              className="inline-flex items-center gap-1 rounded-lg border border-border/70 bg-background px-2.5 py-1 text-xs text-muted-foreground transition-colors hover:bg-muted hover:text-foreground disabled:opacity-50"
            >
              <RefreshCw className={`h-3.5 w-3.5 ${loadingModels ? "animate-spin" : ""}`} />
              <span>Refresh</span>
            </button>

            <button
              type="button"
              onClick={() => setOpen(false)}
              aria-label="Close model selector"
              className="rounded-lg p-1 text-muted-foreground hover:bg-muted hover:text-foreground"
            >
              <X className="h-4 w-4" />
            </button>
          </div>

          {/* Two-column list + review inspector */}
          <div className="grid max-h-[24rem] md:grid-cols-[minmax(0,1.25fr)_minmax(0,1fr)]">
            {/* Left: selectable model list */}
            <div className="max-h-[24rem] overflow-y-auto border-b border-border/70 p-2 md:border-b-0 md:border-r">
              {loadingModels && displayedModels.length === 0 ? (
                <div className="flex items-center justify-center gap-2 py-10 text-xs text-muted-foreground">
                  <Loader2 className="h-4 w-4 animate-spin" />
                  Loading models…
                </div>
              ) : displayedModels.length === 0 ? (
                <div className="py-10 text-center text-xs text-muted-foreground">
                  No matching models found.
                </div>
              ) : (
                <div className="space-y-1" role="listbox" aria-label="Available models">
                  {displayedModels.map((id) => {
                    const detail = activeCatalog?.model_details?.[id];
                    const isActive = id === settings.model_name && currentProviderTab === settings.provider;
                    const isInspected = id === reviewedId;
                    const isFree = currentProviderTab === "openrouter" && isFreeModelId(id, detail);
                    const isSavingThis = savingModel === id;

                    return (
                      <div
                        key={id}
                        role="option"
                        aria-selected={isActive}
                        className={`flex items-center gap-2 rounded-lg border px-2.5 py-2 transition-colors ${
                          isInspected
                            ? "border-primary/50 bg-primary/5"
                            : "border-transparent hover:bg-muted/60"
                        }`}
                      >
                        <button
                          type="button"
                          onClick={() => void handleSelectAndApplyModel(id)}
                          onMouseEnter={() => setInspectedModel(id)}
                          className="min-w-0 flex-1 text-left"
                        >
                          <div className="flex items-center gap-1.5">
                            <span className="truncate text-xs font-medium text-foreground">
                              {detail?.name || id}
                            </span>
                            {isFree && (
                              <span className="shrink-0 rounded bg-emerald-500/15 px-1.5 py-0.5 text-[10px] font-semibold text-emerald-600 dark:text-emerald-400">
                                FREE
                              </span>
                            )}
                            {detail?.context_length ? (
                              <span className="shrink-0 rounded bg-muted px-1.5 py-0.5 text-[10px] text-muted-foreground">
                                {formatContext(detail.context_length)}
                              </span>
                            ) : null}
                          </div>
                          <div className="truncate font-mono text-[11px] text-muted-foreground">
                            {id}
                          </div>
                        </button>

                        <button
                          type="button"
                          onClick={() => setInspectedModel(id)}
                          title="Review model details"
                          className="shrink-0 rounded px-1.5 py-1 text-[10px] text-muted-foreground hover:bg-muted hover:text-foreground"
                        >
                          Review
                        </button>

                        {isSavingThis ? (
                          <Loader2 className="h-3.5 w-3.5 shrink-0 animate-spin text-primary" />
                        ) : isActive ? (
                          <Check className="h-3.5 w-3.5 shrink-0 text-primary" />
                        ) : null}
                      </div>
                    );
                  })}
                </div>
              )}
            </div>

            {/* Right: model review & live test */}
            <div className="flex flex-col justify-between gap-3 overflow-y-auto bg-muted/15 p-3.5 text-xs">
              <div className="space-y-3">
                <div>
                  <div className="flex items-center gap-2">
                    <span className="text-[11px] font-semibold uppercase tracking-wider text-muted-foreground">
                      Model Review
                    </span>
                    {reviewedIsFree && (
                      <span className="rounded-full bg-emerald-500/15 px-2 py-0.5 text-[10px] font-semibold text-emerald-600 dark:text-emerald-400">
                        Free Tier
                      </span>
                    )}
                  </div>
                  <div className="mt-1 text-sm font-semibold text-foreground">
                    {reviewedDetail?.name || reviewedId || "Select a model"}
                  </div>
                  <div className="mt-0.5 break-all font-mono text-[11px] text-muted-foreground">
                    {reviewedId}
                  </div>
                </div>

                {reviewedDetail?.description && (
                  <p className="line-clamp-3 text-[11px] leading-relaxed text-muted-foreground">
                    {reviewedDetail.description}
                  </p>
                )}

                <div className="grid grid-cols-2 gap-2 rounded-lg border border-border/70 bg-background/80 p-2.5 text-[11px]">
                  <div>
                    <div className="text-muted-foreground">Pricing (In / Out)</div>
                    <div className="mt-0.5 font-medium text-foreground">
                      {reviewedIsFree
                        ? "$0 / $0"
                        : `${formatPricePerMillion(reviewedDetail?.pricing_prompt)} / ${formatPricePerMillion(reviewedDetail?.pricing_completion)}`}
                    </div>
                  </div>
                  <div>
                    <div className="text-muted-foreground">Context Window</div>
                    <div className="mt-0.5 font-medium text-foreground">
                      {reviewedDetail?.context_length
                        ? `${reviewedDetail.context_length.toLocaleString()} tokens`
                        : "Provider default"}
                    </div>
                  </div>
                  <div>
                    <div className="text-muted-foreground">Modalities</div>
                    <div className="mt-0.5 font-medium text-foreground">
                      {reviewedDetail?.input_modalities?.join(", ") || "text"}
                    </div>
                  </div>
                  <div>
                    <div className="text-muted-foreground">Reasoning</div>
                    <div className="mt-0.5 font-medium text-foreground">
                      {reviewedDetail?.supports_reasoning ? "Supported" : "Standard"}
                    </div>
                  </div>
                </div>

                {reviewedTest && (
                  <div
                    className={`rounded-lg border px-2.5 py-2 text-[11px] ${
                      reviewedTest.status === "ok"
                        ? "border-emerald-500/30 bg-emerald-500/10 text-emerald-700 dark:text-emerald-300"
                        : "border-destructive/30 bg-destructive/10 text-destructive"
                    }`}
                  >
                    {reviewedTest.status === "ok" ? (
                      <div>
                        <span className="font-semibold">Live check passed</span> ({reviewedTest.latency_ms} ms):{" "}
                        <span className="font-mono">{reviewedTest.response_preview}</span>
                      </div>
                    ) : (
                      <div>
                        <span className="font-semibold">Live check failed:</span> {reviewedTest.error}
                      </div>
                    )}
                  </div>
                )}
              </div>

              <div className="flex items-center gap-2 pt-1">
                <button
                  type="button"
                  disabled={!reviewedId || testingModel === reviewedId}
                  onClick={() => void handleTestModel(reviewedId)}
                  className="inline-flex flex-1 items-center justify-center gap-1.5 rounded-lg border border-border bg-background px-3 py-1.5 text-xs font-medium text-foreground transition-colors hover:bg-muted disabled:opacity-50"
                >
                  {testingModel === reviewedId ? (
                    <Loader2 className="h-3.5 w-3.5 animate-spin" />
                  ) : (
                    <FlaskConical className="h-3.5 w-3.5" />
                  )}
                  <span>Test Model</span>
                </button>
                <button
                  type="button"
                  disabled={!reviewedId || savingModel === reviewedId}
                  onClick={() => void handleSelectAndApplyModel(reviewedId)}
                  className="inline-flex flex-1 items-center justify-center gap-1.5 rounded-lg bg-primary px-3 py-1.5 text-xs font-medium text-primary-foreground transition-opacity hover:opacity-90 disabled:opacity-50"
                >
                  {savingModel === reviewedId ? (
                    <Loader2 className="h-3.5 w-3.5 animate-spin" />
                  ) : (
                    <Check className="h-3.5 w-3.5" />
                  )}
                  <span>
                    {reviewedId === settings.model_name && currentProviderTab === settings.provider
                      ? "Active Model"
                      : "Use Model"}
                  </span>
                </button>
              </div>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
