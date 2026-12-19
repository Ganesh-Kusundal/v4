import { useTranslation } from "react-i18next";
import type { RoundTrip } from "@/lib/api";
import { tradingDaysOf } from "@/lib/backtestStyles";
import { formatIstTime, formatMetricVal } from "@/lib/formatters";
import { cn } from "@/lib/utils";

function signedClass(v: number): string {
  return v > 0 ? "text-success" : v < 0 ? "text-danger" : "text-muted-foreground";
}

/**
 * The server's round trips, one row each. (RunDetail keeps its own fill-shaped table.)
 * A row click opens the IST trading day the trip entered on.
 */
export function TradesTab({ trips, onOpenDay }: { trips: RoundTrip[]; onOpenDay?: (day: string) => void }) {
  const { t } = useTranslation();
  if (trips.length === 0) return <p className="p-4 text-sm text-muted-foreground">{t("backtestLab.trips.none")}</p>;
  const caption = t("backtestLab.trips.caption");

  return (
    <div className="space-y-2 p-4">
      <p className="text-xs text-muted-foreground">{t("backtestLab.trips.pnlNote")}</p>
      <div className="overflow-x-auto rounded-xl border border-border/60 bg-card shadow-sm">
        <table aria-label={caption} className="w-full whitespace-nowrap text-sm">
          <thead>
            <tr className="border-b bg-muted/40 text-left text-[11px] uppercase tracking-wide text-muted-foreground [&_th]:font-medium">
              <th className="py-2 ps-4 pr-4">{t("backtestLab.trips.entry")}</th>
              <th className="py-2 pr-4">{t("backtestLab.trips.exit")}</th>
              <th className="py-2 pr-4">{t("backtestLab.trips.side")}</th>
              <th className="py-2 pr-4 text-right">{t("backtestLab.trips.qty")}</th>
              <th className="py-2 pr-4 text-right">{t("backtestLab.trips.entryPrice")}</th>
              <th className="py-2 pr-4 text-right">{t("backtestLab.trips.exitPrice")}</th>
              <th className="py-2 pr-4 text-right">{t("backtestLab.trips.pnl")}</th>
              <th className="py-2 pr-4 text-right">{t("backtestLab.trips.returnPct")}</th>
              <th className="py-2 pr-4 text-right">{t("backtestLab.trips.held")}</th>
              <th className="py-2 pr-4">{t("backtestLab.trips.exitReason")}</th>
            </tr>
          </thead>
          <tbody>
            {trips.map((trip, i) => {
              const pnl = trip.net_pnl ?? trip.gross_pnl;
              return (
                <tr
                  key={`${trip.instrument}-${trip.entry_time}-${i}`}
                  onClick={onOpenDay ? () => onOpenDay(tradingDaysOf([trip.entry_time])[0]) : undefined}
                  className={cn("border-b last:border-0 hover:bg-muted/40", onOpenDay && "cursor-pointer")}
                >
                  <td className="py-2 ps-4 pr-4 font-mono text-xs">
                    {/* The button makes the row reachable by keyboard; its click bubbles to the row. */}
                    {onOpenDay ? <button type="button" className="hover:underline">{formatIstTime(trip.entry_time)}</button> : formatIstTime(trip.entry_time)}
                  </td>
                  <td className="py-2 pr-4 font-mono text-xs">{formatIstTime(trip.exit_time)}</td>
                  <td className={cn("py-2 pr-4", trip.side === "LONG" ? "text-success" : "text-danger")}>{trip.side}</td>
                  <td className="py-2 pr-4 text-right font-mono tabular-nums">{trip.qty}</td>
                  <td className="py-2 pr-4 text-right font-mono tabular-nums">{trip.entry_price}</td>
                  <td className="py-2 pr-4 text-right font-mono tabular-nums">{trip.exit_price}</td>
                  {/* net_profit / avg_holding_minutes are the rupee and duration formats; the values are the trip's own. */}
                  <td className={cn("py-2 pr-4 text-right font-mono tabular-nums", signedClass(pnl))}>{formatMetricVal("net_profit", pnl)}</td>
                  <td className={cn("py-2 pr-4 text-right font-mono tabular-nums", signedClass(trip.return_pct))}>
                    {trip.return_pct > 0 ? "+" : ""}{trip.return_pct.toFixed(2)}%
                  </td>
                  <td className="py-2 pr-4 text-right font-mono tabular-nums">{formatMetricVal("avg_holding_minutes", trip.holding_minutes)}</td>
                  <td className="py-2 pr-4 text-xs text-muted-foreground">{trip.exit_reason ?? "—"}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </div>
  );
}
