import { useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { CandlestickChart, Download, Loader2 } from "lucide-react";
import { cn } from "@/lib/utils";
import { api } from "@/lib/api";
import {
  buildPayoffRequest,
  buildPresetLegs,
  DEFAULT_PARAMS,
  daysToExpiry,
  epochSecondsToIsoDate,
  isoDateToEpochSeconds,
  MAX_OPTION_LEGS,
  type OptionLeg,
  type OptionsChainData,
  type OptionsPayoffRequest,
  type OptionsPayoffResponse,
  type OptionsLabParams,
  type PayoffAlternative,
} from "@/lib/options";
import { StrategyBuilder } from "@/components/options/StrategyBuilder";
import { PayoffComparisons } from "@/components/options/PayoffComparisons";
import { StrategyScenarioComparison } from "@/components/options/StrategyScenarioComparison";
import { GreeksCards } from "@/components/options/GreeksCards";
import { MarketContextBar, type MarketSource } from "@/components/options/MarketContextBar";
import { OptionChainPicker, type ChainPick } from "@/components/options/OptionChainPicker";
import { OptionsPayoffChart } from "@/components/charts/OptionsPayoffChart";
import { OptionsScenarioMatrix } from "@/components/charts/OptionsScenarioMatrix";
import { VolatilitySurfaceGrid } from "@/components/options/VolatilitySurfaceGrid";
import { useAnalysisState } from "@/hooks/useAnalysisState";
import { buildOptionsAnalysisJson, buildOptionsScenarioCsv } from "@/lib/optionsExport";

const ANALYZE_DEBOUNCE_MS = 250;
type OptionsLabView = "payoff" | "scenarios" | "greeks";
const VIEWS: readonly OptionsLabView[] = ["payoff", "scenarios", "greeks"];

function MetricCard({
  label, value, badge, badgeTone = "neutral", valueTone = "neutral",
}: {
  label: string;
  value: string;
  badge?: string;
  badgeTone?: "debit" | "credit" | "neutral";
  valueTone?: "positive" | "negative" | "neutral";
}) {
  const badgeCls =
    badgeTone === "debit"
      ? "bg-danger/10 text-danger"
      : badgeTone === "credit"
        ? "bg-success/10 text-success"
        : "bg-muted text-muted-foreground";
  const valueCls =
    valueTone === "positive" ? "text-success" : valueTone === "negative" ? "text-danger" : "";
  return (
    <div className="rounded-xl border border-border/60 bg-card p-4 shadow-sm">
      <div className="flex items-center justify-between gap-2">
        <div className="text-xs text-muted-foreground">{label}</div>
        {badge && (
          <span className={cn("rounded px-1.5 py-0.5 text-[10px] font-medium", badgeCls)}>{badge}</span>
        )}
      </div>
      <div className={cn("mt-1 truncate text-sm font-semibold tabular-nums", valueCls)}>{value}</div>
    </div>
  );
}

export function OptionsLab() {
  const { t } = useTranslation();

  const [draft, setDraft] = useAnalysisState("options", {
    label: null as string | null,
    alternatives: null as PayoffAlternative[] | null,
    params: DEFAULT_PARAMS as OptionsLabParams,
    legs: buildPresetLegs("long_call", DEFAULT_PARAMS.entry_spot) ?? [],
    activePresetId: "long_call" as string | null,
    focusedLeg: null as number | null,
    view: "payoff" as OptionsLabView,
    underlying: "NIFTY",
    expiryDate: "",
    chain: null as OptionsChainData | null,
    chainSource: null as "live" | "core" | null,
    chainError: null as string | null,
    showAllStrikes: false,
    result: null as OptionsPayoffResponse | null,
    resultRequest: null as OptionsPayoffRequest | null,
    updatedAt: "",
  });
  const {
    params, legs, activePresetId, focusedLeg: focusedIndex, view, chain, result, resultRequest, updatedAt,
  } = draft;
  const label = draft.label ?? t("options.comparison.current");
  const alternatives = draft.alternatives ?? [];
  const setParams = (params: OptionsLabParams) => setDraft((d) => ({ ...d, params }));
  const [retry, setRetry] = useState(0);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [chainLoading, setChainLoading] = useState(false);
  const [chainNonce, setChainNonce] = useState(0);
  const generation = useRef(0);
  const chainGeneration = useRef(0);

  const req = useMemo(() => {
    const primary = buildPayoffRequest(legs, params);
    return primary ? { ...primary, label, alternatives } : null;
  }, [legs, params, label, alternatives]);
  const signature = req ? JSON.stringify(req) : null;
  const currentSignature = useRef(signature);
  currentSignature.current = signature;
  const fresh = signature !== null && signature === JSON.stringify(resultRequest);
  const comparisonCurves = useMemo(
    () => result?.alternatives?.flatMap((alternative) =>
      alternative.status === "ok" && alternative.expiry_curve
        ? [{ label: alternative.label, curve: alternative.expiry_curve }]
        : [],
    ) ?? [],
    [result?.alternatives],
  );

  // One debounced payoff calculation for every view.
  useEffect(() => {
    const gen = ++generation.current;
    const controller = new AbortController();
    setError(null);
    if (!req || (fresh && retry === 0)) { setLoading(false); return; }
    setLoading(true);
    const timer = setTimeout(async () => {
      try {
        const res = await api.analyzeOptionsPayoff(req, controller.signal);
        if (generation.current === gen && currentSignature.current === signature) {
          setDraft((d) => ({ ...d, result: res, resultRequest: req, updatedAt: new Date().toISOString() }));
        }
      } catch (e) {
        if (!controller.signal.aborted && generation.current === gen) {
          setError(e instanceof Error ? e.message : t("options.errorGeneric"));
        }
      } finally {
        if (generation.current === gen) setLoading(false);
      }
    }, ANALYZE_DEBOUNCE_MS);
    return () => { clearTimeout(timer); generation.current += 1; controller.abort(); };
    // A completed result must not dispatch its own calculation again.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [signature, retry]);

  // Chain fetch: one owner (this page), keyed by underlying + expiry date.
  useEffect(() => {
    const expiry = draft.expiryDate.trim();
    const expiryEpoch = isoDateToEpochSeconds(expiry);
    if (expiryEpoch === null) { setChainLoading(false); return; }
    const gen = ++chainGeneration.current;
    const controller = new AbortController();
    setChainLoading(true);
    setDraft((d) => ({ ...d, chainError: null }));
    api.getOptionsChain(draft.underlying, expiryEpoch, undefined, controller.signal)
      .then((res) => {
        if (chainGeneration.current !== gen) return;
        const data = res.data;
        if (!res.ok || !data) {
          setDraft((d) => ({ ...d, chain: null, chainSource: null, chainError: res.error ?? null }));
          return;
        }
        const days = daysToExpiry(epochSecondsToIsoDate(data.expiration) ?? expiry);
        const spot = data.underlying_price != null && data.underlying_price > 0
          ? data.underlying_price
          : null;
        setDraft((d) => ({
          ...d,
          chain: data,
          chainSource: res.source === "live" ? "live" : "core",
          chainError: null,
          ...(spot !== null ? { activePresetId: null } : {}),
          params: {
            ...d.params,
            ...(spot !== null ? { entry_spot: spot } : {}),
            ...(days != null ? { expiry_days: days } : {}),
          },
        }));
      })
      .catch((e: unknown) => {
        if (controller.signal.aborted || chainGeneration.current !== gen) return;
        setDraft((d) => ({
          ...d, chain: null, chainSource: null, chainError: e instanceof Error ? e.message : null,
        }));
      })
      .finally(() => { if (chainGeneration.current === gen) setChainLoading(false); });
    return () => { chainGeneration.current += 1; controller.abort(); };
  }, [draft.underlying, draft.expiryDate, chainNonce, setDraft]);

  const loadChain = (underlying: string) => {
    setDraft((d) => ({
      ...d, underlying, chain: null, chainSource: null, chainError: null, showAllStrikes: false,
    }));
    setChainNonce((n) => n + 1);
  };
  const changeExpiry = (expiryDate: string) => {
    setDraft((d) => ({
      ...d, expiryDate, chain: null, chainSource: null, chainError: null, showAllStrikes: false,
    }));
  };
  const applyPick = (pick: ChainPick, add: boolean) => {
    setDraft((d) => {
      const focused = d.focusedLeg;
      if (add || focused === null || focused < 0 || focused >= d.legs.length) {
        if (d.legs.length >= MAX_OPTION_LEGS) return d;
        const leg: OptionLeg = {
          option_type: pick.option_type, strike: pick.strike, qty: 1,
          ...(pick.premium !== undefined ? { premium: pick.premium } : {}),
        };
        return { ...d, activePresetId: null, legs: [...d.legs, leg], focusedLeg: d.legs.length };
      }
      const next = d.legs.map((leg, index) => (index === focused
        ? {
            option_type: pick.option_type, strike: pick.strike, qty: leg.qty,
            ...(pick.premium !== undefined ? { premium: pick.premium } : {}),
          }
        : leg));
      return { ...d, activePresetId: null, legs: next };
    });
  };

  const applyPreset = (presetId: string) => {
    const presetLegs = buildPresetLegs(presetId, params.entry_spot);
    if (!presetLegs) return;
    setDraft((d) => ({ ...d, activePresetId: presetId, legs: presetLegs, focusedLeg: null }));
  };
  const handleLegsChange = (next: OptionLeg[]) => {
    setDraft((d) => ({
      ...d,
      activePresetId: null,
      legs: next,
      focusedLeg: d.focusedLeg !== null && d.focusedLeg < next.length ? d.focusedLeg : null,
    }));
  };

  const exportSnapshot = (format: "json" | "csv") => {
    if (!result || !resultRequest) return;
    try {
      const json = format === "json";
      const content = json ? buildOptionsAnalysisJson(resultRequest, result) : buildOptionsScenarioCsv(result, resultRequest);
      const blob = new Blob([content], { type: json ? "application/json;charset=utf-8" : "text/csv;charset=utf-8" });
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = json ? "options-analysis.json" : "options-scenarios.csv";
      document.body.appendChild(link);
      link.click();
      link.remove();
      URL.revokeObjectURL(url);
    } catch (e) {
      setError(e instanceof Error ? e.message : t("options.errorGeneric"));
    }
  };

  const summary = result?.summary ?? null;
  const dash = "–";
  const breakevensText = summary
    ? summary.breakevens.length > 0
      ? summary.breakevens.map((be) => be.toLocaleString()).join(", ")
      : t("options.metrics.none")
    : dash;
  const maxProfitText = summary
    ? summary.profit_unbounded
      ? t("options.metrics.unlimited")
      : summary.max_profit !== null
        ? summary.max_profit.toLocaleString(undefined, { maximumFractionDigits: 2 })
        : t("options.metrics.none")
    : dash;
  const maxLossText = summary
    ? summary.loss_unbounded
      ? t("options.metrics.unlimited")
      : summary.max_loss !== null
        ? summary.max_loss.toLocaleString(undefined, { maximumFractionDigits: 2 })
        : t("options.metrics.none")
    : dash;

  const chainSpot = chain?.underlying_price != null && chain.underlying_price > 0
    ? chain.underlying_price
    : null;
  const manual = chainSpot === null;
  const source: MarketSource = chain === null ? "manual" : (draft.chainSource ?? "core");
  const focusedLeg = focusedIndex !== null ? legs[focusedIndex] ?? null : null;

  return (
    <div className="flex w-full flex-col gap-4 p-6">
      {/* Header */}
      <div>
        <div className="flex items-center gap-3">
          <CandlestickChart className="h-6 w-6 text-primary" />
          <h1 className="text-2xl font-bold">{t("options.title")}</h1>
        </div>
        <p className="mt-1 text-sm text-muted-foreground">{t("options.subtitle")}</p>
      </div>

      <MarketContextBar
        underlying={draft.underlying}
        expiryDate={draft.expiryDate}
        spot={params.entry_spot}
        expiryDays={params.expiry_days}
        source={source}
        manual={manual}
        loading={chainLoading}
        error={draft.chainError}
        onLoad={loadChain}
        onExpiryChange={changeExpiry}
        onSpotChange={(entry_spot) => setParams({ ...params, entry_spot })}
        onExpiryDaysChange={(expiry_days) => setParams({ ...params, expiry_days })}
      />

      {/* Builder + results */}
      <div role="status" aria-live="polite" className="rounded-lg border bg-card px-3 py-2 text-sm">
        {!req ? t("analysis.invalid") : loading ? t("analysis.updating") : error ? t("analysis.failed") : fresh ? t("analysis.updated") : t("analysis.editing")}
        {result && !fresh && <span className="ms-2 text-warning">{t("analysis.previousResult")}</span>}
        {updatedAt && <span className="ms-2 text-xs text-muted-foreground">{t("analysis.lastComputed", { time: new Date(updatedAt).toLocaleTimeString() })}</span>}
      </div>

      <div className="grid gap-4 xl:grid-cols-[minmax(26rem,2fr)_minmax(0,3fr)]">
        <div className="flex min-w-0 flex-col gap-4">
          <StrategyBuilder
            legs={legs}
            params={params}
            activePresetId={activePresetId}
            focusedLeg={focusedIndex}
            onFocusLeg={(index) => setDraft((d) => ({ ...d, focusedLeg: index }))}
            onApplyPreset={applyPreset}
            onLegsChange={handleLegsChange}
            onParamsChange={setParams}
          />
          {error && (
            <div role="alert" className="flex items-center justify-between rounded border border-danger/30 bg-danger/5 p-3 text-sm text-danger">
              {error}
              <button onClick={() => setRetry((n) => n + 1)}>{t("connection.retry")}</button>
            </div>
          )}
          <OptionChainPicker
            chain={chain}
            loading={chainLoading}
            error={draft.chainError}
            showAll={draft.showAllStrikes}
            focusedLeg={focusedLeg}
            onPick={(pick) => applyPick(pick, false)}
            onAddLeg={(pick) => applyPick(pick, true)}
            onToggleShowAll={() => setDraft((d) => ({ ...d, showAllStrikes: !d.showAllStrikes }))}
          />
        </div>

        <div className="flex min-w-0 flex-col gap-4">
          {/* Key-metrics strip */}
          <div className={cn("grid grid-cols-2 gap-3 2xl:grid-cols-4", (loading || !fresh) && "opacity-60")}>
            <MetricCard
              label={t("options.metrics.entryCost")}
              value={summary ? summary.entry_cost.toLocaleString(undefined, { maximumFractionDigits: 2 }) : dash}
              badge={summary ? t(`options.metrics.${summary.entry_side}`) : undefined}
              badgeTone={summary ? (summary.entry_side === "flat" ? "neutral" : summary.entry_side) : "neutral"}
            />
            <MetricCard label={t("options.metrics.breakevens")} value={breakevensText} />
            <MetricCard
              label={t("options.metrics.maxProfit")}
              value={maxProfitText}
              valueTone={summary && !summary.profit_unbounded && (summary.max_profit ?? 0) > 0 ? "positive" : "neutral"}
            />
            <MetricCard
              label={t("options.metrics.maxLoss")}
              value={maxLossText}
              valueTone={summary && !summary.loss_unbounded && (summary.max_loss ?? 0) < 0 ? "negative" : "neutral"}
            />
          </div>

          <div role="tablist" aria-label={t("options.views.label")} className="flex gap-1 border-b border-border/60">
            {VIEWS.map((viewId) => (
              <button
                key={viewId}
                type="button"
                role="tab"
                aria-selected={view === viewId}
                onClick={() => setDraft((d) => ({ ...d, view: viewId }))}
                className={cn(
                  "rounded-t-md px-3 py-1.5 text-sm transition-colors",
                  view === viewId
                    ? "border-b-2 border-primary font-medium text-foreground"
                    : "text-muted-foreground hover:text-foreground",
                )}
              >
                {t(`options.views.${viewId}`)}
              </button>
            ))}
          </div>

          {view === "payoff" && (
            <>
              <section className="rounded-xl border border-border/60 bg-card p-4 shadow-sm">
                <div className="mb-2 flex items-center justify-between">
                  <div className="text-sm font-semibold">{t("options.payoff.title")}</div>
                  <div className="flex items-center gap-2">
                    {result && resultRequest && (
                      <>
                        <button type="button" onClick={() => exportSnapshot("json")} className="flex items-center gap-1 rounded-md border px-2 py-1 text-xs text-muted-foreground hover:text-foreground">
                          <Download className="h-3.5 w-3.5" />{t("options.exportJson")}
                        </button>
                        <button type="button" onClick={() => exportSnapshot("csv")} className="flex items-center gap-1 rounded-md border px-2 py-1 text-xs text-muted-foreground hover:text-foreground">
                          <Download className="h-3.5 w-3.5" />{t("options.exportCsv")}
                        </button>
                      </>
                    )}
                    {loading && (
                      <span className="flex items-center gap-1.5 text-xs text-muted-foreground">
                        <Loader2 className="h-3.5 w-3.5 animate-spin" />
                        {t("options.builder.analyzing")}
                      </span>
                    )}
                  </div>
                </div>
                <OptionsPayoffChart
                  curve={result?.expiry_curve ?? { spot: [], pnl: [] }}
                  entrySpot={resultRequest?.entry_spot ?? params.entry_spot}
                  breakevens={summary?.breakevens ?? []}
                  comparisonCurves={comparisonCurves}
                />
              </section>
              <PayoffComparisons
                label={label} alternatives={alternatives} legs={legs} comparisons={result?.comparisons}
                onChange={(label, alternatives) => setDraft((d) => ({ ...d, label, alternatives }))}
              />
            </>
          )}

          {view === "scenarios" && (
            <>
              <section className="rounded-xl border border-border/60 bg-card p-4 shadow-sm">
                <label htmlFor="option-expiry-spots" className="text-xs text-muted-foreground">
                  {t("options.expiryScenarios.input")}
                </label>
                <input
                  id="option-expiry-spots"
                  type="text"
                  value={params.expiry_spots_text ?? ""}
                  onChange={(e) => setParams({ ...params, expiry_spots_text: e.target.value })}
                  placeholder="90, 100, 110"
                  className="mt-1 w-full rounded-md border border-border/60 bg-background px-2 py-1.5 text-sm outline-none focus:ring-2 focus:ring-primary/40"
                />
              </section>
              {!!result?.expiry_scenarios?.length && (
                <section className="overflow-x-auto rounded-xl border border-border/60 bg-card p-4 shadow-sm">
                  <h2 className="mb-2 text-sm font-semibold">{t("options.expiryScenarios.title")}</h2>
                  <table className="w-full text-sm tabular-nums">
                    <thead><tr className="text-start text-muted-foreground">
                      <th className="p-2 text-start">{t("options.expiryScenarios.spot")}</th>
                      <th className="p-2 text-end">{t("options.expiryScenarios.pnl")}</th>
                      <th className="p-2 text-end">{t("options.expiryScenarios.return")}</th>
                    </tr></thead>
                    <tbody>{result.expiry_scenarios.map((row, index) => (
                      <tr key={index} className="border-t border-border/40">
                        <td className="p-2">{row.spot.toLocaleString()}</td>
                        <td className="p-2 text-end">{row.pnl.toLocaleString(undefined, { maximumFractionDigits: 2 })}</td>
                        <td className="p-2 text-end">{row.return_percent == null ? "—" : `${row.return_percent.toFixed(2)}%`}</td>
                      </tr>
                    ))}</tbody>
                  </table>
                </section>
              )}
              {resultRequest && <StrategyScenarioComparison request={resultRequest} />}
              <section className="rounded-xl border border-border/60 bg-card p-4 shadow-sm">
                <div className="mb-2 text-sm font-semibold">{t("options.scenario.title")}</div>
                <OptionsScenarioMatrix grid={result?.scenario_grid ?? { iv_values: [], spot: [], pnl: [] }} />
                {result && result.limitations.length > 0 && (
                  <ul className="mt-2 list-disc ps-5 text-xs text-muted-foreground">
                    {result.limitations.map((lim, i) => <li key={i}>{lim}</li>)}
                  </ul>
                )}
              </section>
            </>
          )}

          {view === "greeks" && (
            <>
              {result && <GreeksCards greeks={result.greeks} />}
              <VolatilitySurfaceGrid />
            </>
          )}
        </div>
      </div>

      <p className="pb-2 text-xs text-muted-foreground">{t("options.disclaimer")}</p>
    </div>
  );
}
