import { useTranslation } from "react-i18next";
import { GRAPH_COLUMNS, graphNodes, type DiagnosticRow, type GraphNode, type RuleSetDto } from "@/lib/brain";
import { formatMetricVal } from "@/lib/formatters";
import { cn } from "@/lib/utils";

// Fixed geometry: boxes are placed by index, so the SVG lines need no layout measurement.
const COL_W = 176;
const GAP = 36;
const HEAD = 28;
const BOX_H = 76;
const ROW_GAP = 10;
const x = (col: number) => col * (COL_W + GAP);
const y = (row: number) => HEAD + row * (BOX_H + ROW_GAP);

function NodeBox({ node }: { node: GraphNode }) {
  const { t } = useTranslation();
  const r = node.row;
  return (
    <div
      role="group"
      aria-label={node.label}
      data-low-sample={r ? String(node.lowSample) : undefined}
      style={{ height: BOX_H }}
      className={cn(
        "overflow-hidden rounded-md border bg-background px-2 py-1.5 text-[11px] leading-snug shadow-sm",
        node.lowSample && "border-dashed bg-muted/40 text-muted-foreground opacity-60",
      )}
    >
      <p className="truncate font-mono text-muted-foreground" title={node.label}>{node.label}</p>
      {r ? (
        <>
          <p className="font-medium tabular-nums">{t("brainLab.graph.counts", { n: r.n, wins: r.wins })}</p>
          <p className="truncate tabular-nums">
            {t("brainLab.graph.avg", { win: formatMetricVal("avg_win", r.avg_win), loss: formatMetricVal("avg_loss", r.avg_loss) })}
          </p>
          {node.lowSample ? <p className="italic">{t("brainLab.graph.lowSample")}</p> : null}
        </>
      ) : (
        <p className="truncate text-sm font-medium" title={node.value}>{node.value}</p>
      )}
    </div>
  );
}

/**
 * Factors → Context → Regime → Setup → Action → Execution. Rule nodes show the value of the open
 * version; Action nodes show what the open slice measured per context (counts, never estimates).
 */
export function DecisionGraph({ ruleSet, rows }: { ruleSet: RuleSetDto; rows: DiagnosticRow[] }) {
  const { t } = useTranslation();
  const nodes = graphNodes(ruleSet, rows);
  const columns = GRAPH_COLUMNS.map((c) => nodes.filter((n) => n.column === c));
  const tallest = Math.max(1, ...columns.map((c) => c.length));
  const width = x(GRAPH_COLUMNS.length) - GAP;
  const height = y(tallest) - ROW_GAP;
  // Each box feeds the middle of the next column.
  const lines = columns.slice(0, -1).flatMap((col, i) => {
    const target = HEAD + (Math.max(1, columns[i + 1].length) * (BOX_H + ROW_GAP) - ROW_GAP) / 2;
    return col.map((_, j) => ({ x1: x(i) + COL_W, y1: y(j) + BOX_H / 2, x2: x(i + 1), y2: target }));
  });

  return (
    <div className="space-y-2 p-4">
      <div className="overflow-x-auto">
        <div className="relative" style={{ width, height }}>
          <svg aria-hidden="true" width={width} height={height} className="pointer-events-none absolute inset-0 text-border">
            {lines.map((l, i) => <line key={i} {...l} stroke="currentColor" strokeWidth={1.25} />)}
          </svg>
          {GRAPH_COLUMNS.map((column, i) => (
            <section key={column} aria-label={t(`brainLab.graph.columns.${column}`)} className="absolute top-0" style={{ left: x(i), width: COL_W }}>
              <h3 style={{ height: HEAD }} className="text-xs font-medium uppercase tracking-wide text-muted-foreground">
                {t(`brainLab.graph.columns.${column}`)}
              </h3>
              <div className="flex flex-col" style={{ gap: ROW_GAP }}>
                {columns[i].length
                  ? columns[i].map((node) => <NodeBox key={node.id} node={node} />)
                  : <p style={{ height: BOX_H }} className="rounded-md border border-dashed p-2 text-[11px] text-muted-foreground">{t("brainLab.graph.noContexts")}</p>}
              </div>
            </section>
          ))}
        </div>
      </div>
      <p className="text-xs text-muted-foreground">{t("brainLab.graph.note")}</p>
    </div>
  );
}
