import { useMemo } from "react";
import { useTranslation } from "react-i18next";
import { cn } from "@/lib/utils";
import { ivLabel, type OptionLeg, type OptionsChainData, type OptionsContractRow } from "@/lib/options";

export interface ChainPick {
  option_type: "call" | "put";
  strike: number;
  premium?: number;
}

interface Props {
  chain: OptionsChainData | null;
  loading: boolean;
  error: string | null;
  showAll: boolean;
  focusedLeg: OptionLeg | null;
  onPick: (pick: ChainPick) => void;
  onAddLeg: (pick: ChainPick) => void;
  onToggleShowAll: () => void;
}

const NEAR_ATM_ROWS = 7;

function fmtPrice(value: number | null | undefined): string {
  if (value == null || !Number.isFinite(value)) return "—";
  return value.toLocaleString(undefined, { maximumFractionDigits: 2 });
}

function fmtIv(value: number | null | undefined): string {
  if (value == null || !Number.isFinite(value)) return "—";
  return ivLabel(value);
}

function fmtDelta(value: number | null | undefined): string {
  if (value == null || !Number.isFinite(value)) return "—";
  return value.toFixed(2);
}

function pickFrom(row: OptionsContractRow, optionType: "call" | "put"): ChainPick {
  return row.last_price == null
    ? { option_type: optionType, strike: row.strike }
    : { option_type: optionType, strike: row.strike, premium: row.last_price };
}

interface LadderRow {
  strike: number;
  call: OptionsContractRow | null;
  put: OptionsContractRow | null;
}

export function OptionChainPicker({ chain, loading, error, showAll, focusedLeg, onPick, onAddLeg, onToggleShowAll }: Props) {
  const { t } = useTranslation();

  const rows = useMemo<LadderRow[]>(() => {
    const byStrike = new Map<number, LadderRow>();
    for (const row of chain?.calls ?? []) {
      const entry = byStrike.get(row.strike) ?? { strike: row.strike, call: null, put: null };
      entry.call = row;
      byStrike.set(row.strike, entry);
    }
    for (const row of chain?.puts ?? []) {
      const entry = byStrike.get(row.strike) ?? { strike: row.strike, call: null, put: null };
      entry.put = row;
      byStrike.set(row.strike, entry);
    }
    return [...byStrike.values()].sort((a, b) => a.strike - b.strike);
  }, [chain]);

  const atmStrike =
    chain?.atm_strike != null && Number.isFinite(chain.atm_strike) && chain.atm_strike > 0
      ? chain.atm_strike
      : null;

  const visible = useMemo(() => {
    if (showAll || atmStrike === null || rows.length <= NEAR_ATM_ROWS) return rows;
    const atmIndex = rows.reduce(
      (best, row, index) =>
        Math.abs(row.strike - atmStrike) < Math.abs(rows[best].strike - atmStrike) ? index : best,
      0,
    );
    const half = Math.floor(NEAR_ATM_ROWS / 2);
    const start = Math.max(0, Math.min(atmIndex - half, rows.length - NEAR_ATM_ROWS));
    return rows.slice(start, start + NEAR_ATM_ROWS);
  }, [rows, showAll, atmStrike]);

  const sideCell = (row: LadderRow, side: "call" | "put") => {
    const data = side === "call" ? row.call : row.put;
    if (!data) return <span className="text-muted-foreground">—</span>;
    const pick = pickFrom(data, side);
    const pickLabel = t(side === "call" ? "options.chain.pickCall" : "options.chain.pickPut", { strike: row.strike });
    const addLabel = t(side === "call" ? "options.chain.addCall" : "options.chain.addPut", { strike: row.strike });
    return (
      <div className={cn("flex items-center gap-1", side === "put" && "justify-end")}>
        {side === "call" && (
          <button type="button" aria-label={addLabel} onClick={() => onAddLeg(pick)}
            className="rounded border px-1 text-xs text-muted-foreground hover:text-foreground">+</button>
        )}
        <button type="button" aria-label={pickLabel} onClick={() => onPick(pick)}
          className={cn("rounded px-1.5 py-1 hover:bg-muted/60", side === "call" ? "text-start" : "text-end")}>
          <span className="block tabular-nums">{fmtPrice(data.last_price)}</span>
          <span className="block text-[10px] text-muted-foreground">
            IV {fmtIv(data.implied_volatility)} · Δ {fmtDelta(data.delta)}
          </span>
        </button>
        {side === "put" && (
          <button type="button" aria-label={addLabel} onClick={() => onAddLeg(pick)}
            className="rounded border px-1 text-xs text-muted-foreground hover:text-foreground">+</button>
        )}
      </div>
    );
  };

  return (
    <section aria-label={t("options.chain.title")} className="rounded-xl border border-border/60 bg-card p-4 shadow-sm">
      <div className="mb-2 flex items-center justify-between gap-2">
        <h2 className="text-sm font-semibold">{t("options.chain.title")}</h2>
        {chain && (
          <button type="button" className="text-xs text-primary underline" onClick={onToggleShowAll}>
            {t(showAll ? "analysis.nearAtm" : "analysis.allStrikes")}
          </button>
        )}
      </div>
      <p className="mb-2 text-xs text-muted-foreground">{t("options.chain.pickerHint")}</p>
      {error && (
        <p role="alert" className="mb-2 rounded border border-danger/30 bg-danger/5 p-2 text-xs text-danger">
          {error}
        </p>
      )}
      {loading && <p role="status" className="text-xs text-muted-foreground">{t("options.chain.loading")}</p>}
      {!loading && !chain && !error && (
        <p className="text-sm text-muted-foreground">{t("options.chain.pickExpiry")}</p>
      )}
      {chain && rows.length === 0 && !loading && (
        <p className="text-sm text-muted-foreground">{t("options.chain.noData")}</p>
      )}
      {chain && visible.length > 0 && (
        <div className="overflow-x-auto">
          <table className="w-full text-sm">
            <thead>
              <tr className="text-xs text-muted-foreground">
                <th className="pb-1.5 text-start font-medium">{t("options.chain.colCall")}</th>
                <th className="pb-1.5 text-center font-medium">{t("options.chain.colStrike")}</th>
                <th className="pb-1.5 text-end font-medium">{t("options.chain.colPut")}</th>
              </tr>
            </thead>
            <tbody>
              {visible.map((row) => (
                <tr key={row.strike}
                  className={cn("border-t border-border/40", focusedLeg?.strike === row.strike && "bg-primary/10")}>
                  <td className="py-1">{sideCell(row, "call")}</td>
                  <td className="px-1 py-1 text-center tabular-nums">
                    {fmtPrice(row.strike)}
                    {atmStrike === row.strike && (
                      <span className="ms-1 rounded bg-primary/15 px-1 py-0.5 text-[10px] text-primary">
                        {t("options.chain.atm")}
                      </span>
                    )}
                  </td>
                  <td className="py-1">{sideCell(row, "put")}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}
