import { useEffect, useState } from "react";
import { defineComponent, type SourceBinding } from "@openuidev/react-lang";
import { z } from "zod/v4";
import { EquityChart } from "@/components/charts/EquityChart";
import { RiskDrawdownPanel } from "@/components/charts/RiskDrawdownPanel";
import { MetricsCard } from "@/components/chat/MetricsCard";
import { api, ApiError, type RunData } from "@/lib/api";
import { UNAVAILABLE_SOURCE } from "../../../../shared/format.ts";
import { WidgetShell } from "./WidgetShell";

const VALID_SECTIONS = ["metrics", "equity", "drawdown"] as const;
type SummarySection = (typeof VALID_SECTIONS)[number];

const BacktestSummaryWidgetPropsSchema = z.object({
  runId: z.string(),
  sections: z.array(z.enum(VALID_SECTIONS)).optional(),
});

function coerceRunId(value: unknown): string {
  if (typeof value === "string") return value.trim();
  if (typeof value === "number" && Number.isFinite(value)) return String(value);
  return "";
}

function coerceSections(value: unknown): SummarySection[] {
  if (!Array.isArray(value)) return [...VALID_SECTIONS];
  const filtered: SummarySection[] = [];
  for (const entry of value) {
    if (
      typeof entry === "string" &&
      (VALID_SECTIONS as readonly string[]).includes(entry) &&
      !filtered.includes(entry as SummarySection)
    ) {
      filtered.push(entry as SummarySection);
    }
  }
  return filtered.length > 0 ? filtered : [...VALID_SECTIONS];
}

function sanitizeMetrics(raw: RunData["metrics"]): Record<string, number> | null {
  if (!raw || typeof raw !== "object") return null;
  const clean: Record<string, number> = {};
  for (const [key, value] of Object.entries(raw)) {
    const num = typeof value === "number" ? value : Number(value);
    if (Number.isFinite(num)) {
      clean[key] = num;
    }
  }
  return Object.keys(clean).length > 0 ? clean : null;
}

interface BacktestState {
  loading: boolean;
  run: RunData | null;
  error: string | null;
}

function BacktestSummaryWidgetView({
  runId: rawRunId,
  sections: rawSections,
  sourceBinding,
}: {
  runId: unknown;
  sections: unknown;
  sourceBinding?: SourceBinding;
}) {
  const runId = coerceRunId(rawRunId);
  const sections = coerceSections(rawSections);

  const [state, setState] = useState<BacktestState>({
    loading: Boolean(runId),
    run: null,
    error: null,
  });

  useEffect(() => {
    if (!runId) {
      setState({ loading: false, run: null, error: null });
      return;
    }

    let cancelled = false;
    setState((prev) => ({ ...prev, loading: true, error: null }));

    api
      .getRun(runId)
      .then((run) => {
        if (cancelled) return;
        setState({ loading: false, run, error: null });
      })
      .catch((err: unknown) => {
        if (cancelled) return;
        const message =
          err instanceof ApiError && err.status === 404
            ? `Backtest run "${runId}" was not found.`
            : err instanceof Error
              ? err.message
              : "Failed to load backtest run.";
        setState({ loading: false, run: null, error: message });
      });

    return () => {
      cancelled = true;
    };
  }, [runId]);

  const run = state.run;
  const safeMetrics = run ? sanitizeMetrics(run.metrics) : null;
  const equityCurve = run && Array.isArray(run.equity_curve) ? run.equity_curve : [];
  const drawdownEpisodes = run?.risk_xray?.drawdown?.episodes;

  const showMetrics = sections.includes("metrics") && safeMetrics !== null;
  const showEquity = sections.includes("equity") && equityCurve.length > 0;
  const showDrawdown = sections.includes("drawdown") && Boolean(drawdownEpisodes);
  const hasContent = showMetrics || showEquity || showDrawdown;

  const dataSource =
    Array.isArray(run?.run_card?.data_sources) && typeof run.run_card.data_sources[0] === "string"
      ? run.run_card.data_sources[0]
      : null;

  const unavailableReason = !runId
    ? "Backtest runId is required."
    : !state.loading && !state.error && (!run || !hasContent)
      ? "No backtest metrics, equity curve, or drawdown data available for this run."
      : null;

  const sourceTag =
    state.error || unavailableReason ? UNAVAILABLE_SOURCE : dataSource;

  return (
    <WidgetShell
      title={runId ? `Backtest Summary · ${runId}` : "Backtest Summary"}
      subtitle={run?.prompt ? run.prompt : run?.status ? `Status: ${run.status}` : undefined}
      source={sourceTag}
      loading={state.loading}
      error={state.error}
      unavailableReason={unavailableReason}
      sourceBinding={sourceBinding}
    >
      <div className="space-y-4">
        {showMetrics && safeMetrics ? <MetricsCard metrics={safeMetrics} /> : null}
        {showEquity ? <EquityChart data={equityCurve} height={260} /> : null}
        {showDrawdown ? <RiskDrawdownPanel episodes={drawdownEpisodes} /> : null}
      </div>
    </WidgetShell>
  );
}

export const BacktestSummaryWidget = defineComponent({
  name: "BacktestSummaryWidget",
  props: BacktestSummaryWidgetPropsSchema,
  description:
    "Backtest summary card showing key performance metrics, equity curve, and drawdown episodes for a completed run.",
  component: ({ props, bindSource }) => (
    <BacktestSummaryWidgetView
      runId={props?.runId}
      sections={props?.sections}
      sourceBinding={bindSource?.()}
    />
  ),
});
