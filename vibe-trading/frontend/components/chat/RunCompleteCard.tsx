import { useTranslation } from 'react-i18next';
import { lazy, memo, Suspense, useEffect, useState } from "react";
import { Link } from "react-router";
import { LayoutDashboard, FileText } from "lucide-react";
import { api } from "@/lib/api";
import { AgentAvatar } from "./AgentAvatar";
import { MetricsCard } from "./MetricsCard";
import type { AgentMessage } from "@/types/agent";

const MiniEquityChart = lazy(() =>
  import("@/components/charts/MiniEquityChart").then((module) => ({
    default: module.MiniEquityChart,
  })),
);

function MiniEquityChartSkeleton() {
  return <div className="h-20 rounded-lg bg-muted/40 animate-pulse" />;
}

interface Props {
  msg: AgentMessage;
}

export const RunCompleteCard = memo(function RunCompleteCard({ msg }: Props) {
  const { t } = useTranslation();
  const [curve, setCurve] = useState(msg.equityCurve);
  const [curveLoading, setCurveLoading] = useState(!msg.equityCurve && Boolean(msg.runId));

  useEffect(() => {
    if (curve || !msg.runId) return;

    let cancelled = false;
    setCurveLoading(true);
    api.getRunPreview(msg.runId).then(r => {
      if (!cancelled) {
        setCurve(r.equity_curve.map(e => ({ time: e.time, equity: e.equity })));
      }
    }).catch(() => {}).finally(() => {
      if (!cancelled) setCurveLoading(false);
    });

    return () => {
      cancelled = true;
    };
  }, [msg.runId, curve]);

  return (
    <div className="flex gap-3">
      <AgentAvatar />
      <div className="flex-1 min-w-0 space-y-2">
        {msg.metrics && Object.keys(msg.metrics).length > 0 && (
          <MetricsCard metrics={msg.metrics} compact />
        )}
        {curveLoading ? (
          <MiniEquityChartSkeleton />
        ) : curve && curve.length > 1 ? (
          <Suspense fallback={<MiniEquityChartSkeleton />}>
            <MiniEquityChart data={curve} height={80} />
          </Suspense>
        ) : null}
        <div className="flex items-center gap-3 flex-wrap">
          {msg.runId && (
            <Link
              to={`/runs/${encodeURIComponent(msg.runId)}?view=dashboard`}
              className="text-sm text-primary hover:underline inline-flex items-center gap-1.5 font-medium"
            >
              <LayoutDashboard className="h-3.5 w-3.5" />
              {t("runComplete.fullReport")}
            </Link>
          )}
          {msg.shadowId && (
            <a
              href={`/shadow-reports/${encodeURIComponent(msg.shadowId)}?format=html`}
              target="_blank"
              rel="noopener noreferrer"
              className="text-sm text-teal-600 dark:text-teal-400 hover:underline inline-flex items-center gap-1.5 font-medium"
            >
              <FileText className="h-3.5 w-3.5" />
              Shadow Report
            </a>
          )}
        </div>
      </div>
    </div>
  );
});
