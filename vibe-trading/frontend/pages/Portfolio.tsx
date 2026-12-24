import { useEffect, useState, useRef, type ReactNode } from "react";
import {
  AlertTriangle,
  CheckCircle2,
  Download,
  Loader2,
  RefreshCw,
  Search,
  ShieldCheck,
  WalletCards,
  WifiOff,
} from "lucide-react";
import {
  api,
  type PortfolioAccount,
  type PortfolioPosition,
  type PortfolioSnapshot,
} from "@/lib/api";
import { formatInrCurrency } from "../../shared/format.ts";
import i18n from "@/i18n";

const BROKER_COLORS: Record<string, string> = {
  UPSTOX: "#4f6edb",
  DHAN: "#f05a47",
  KOTAK: "#8b6fd6",
  ICICIDIRECT: "#ef8354",
  ALPACA: "#45a67d",
  BINANCE: "#f3ba2f",
};

/** What the header may claim about the account; any other mode claims nothing. */
const MODE_COPY: Record<string, { label: string; blurb: string } | undefined> = {
  paper: { label: "Paper account", blurb: "Simulated holdings, F&O positions and cash. No real money is involved." },
  live: { label: "Live account", blurb: "Your holdings and F&O positions, read from the broker." },
};

/** Locale used by the Intl number formatters on this page (i18n singleton;
 *  components re-render on language change through `useThemeDark`/state). */
function uiLocale(): string {
  return i18n.language || "en";
}

/** INR money with Indian digit grouping; unknown prices render "—", never 0. */
function inr(value: number | null | undefined, decimals = 2): string {
  if (value == null || !Number.isFinite(value)) return "—";
  return formatInrCurrency(value, decimals);
}

function signedInr(value: number | null | undefined): string {
  if (value == null || !Number.isFinite(value)) return "—";
  return `${value > 0 ? "+" : value < 0 ? "-" : ""}${formatInrCurrency(Math.abs(value), 2)}`;
}

function quantity(value: number | null | undefined) {
  if (value == null || !Number.isFinite(value)) return "—";
  return new Intl.NumberFormat(uiLocale(), { maximumFractionDigits: 8 }).format(value);
}

function price(value: number | null | undefined) {
  if (value == null || !Number.isFinite(value)) return "—";
  return new Intl.NumberFormat(uiLocale(), {
    minimumFractionDigits: value >= 1 ? 2 : 4,
    maximumFractionDigits: value >= 100 ? 2 : value >= 1 ? 4 : 8,
  }).format(value);
}

function pct(value: number | null | undefined) {
  if (value == null || !Number.isFinite(value)) return "—";
  return `${value > 0 ? "+" : ""}${value.toFixed(2)}%`;
}

function dateTime(value: string | null | undefined) {
  return value ? new Date(value).toLocaleString(uiLocale()) : "—";
}

/**
 * The session's portfolio, read from `/api/portfolio`. It is a paper or a live
 * account depending on the backend's mode, and the header says which.
 *
 * There is no sample data to fall back to: when the gateway could not be
 * reached every broker renders as an unavailable section with a Retry button,
 * and an unpriced row shows "—" for price, value and P&L. Quantity is signed
 * (negative = short) and F&O positions are kept visually apart from holdings.
 */
export function Portfolio() {
  const [snapshot, setSnapshot] = useState<PortfolioSnapshot | null>(null);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [query, setQuery] = useState("");

  async function load() {
    setLoading(true);
    setError(null);
    try {
      const current = await api.getPortfolio();
      setSnapshot(current.snapshot);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Portfolio unavailable");
    } finally {
      setLoading(false);
    }
  }

  /** Forces a fresh gateway read; this is what the header Refresh and the per-broker Retry call. */
  async function refresh() {
    setRefreshing(true);
    setError(null);
    try {
      const result = await api.getPortfolio();
      setSnapshot(result.snapshot);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Refresh failed");
    } finally {
      setRefreshing(false);
    }
  }

  async function download() {
    try {
      const blob = await api.downloadPortfolioCsv();
      const url = URL.createObjectURL(blob);
      const anchor = document.createElement("a");
      anchor.href = url;
      anchor.download = `portfolio-${new Date().toISOString().slice(0, 10)}.csv`;
      anchor.click();
      URL.revokeObjectURL(url);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Export failed");
    }
  }

  useEffect(() => { void load(); }, []);

  const needle = query.trim().toLowerCase();
  const matchesQuery = (row: PortfolioPosition) =>
    !needle || [row.broker, row.symbol, row.name, row.instrument, row.market].join(" ").toLowerCase().includes(needle);

  const rows = snapshot?.positions ?? [];
  const holdingCount = rows.filter((row) => row.position_kind !== "position").length;
  const fnoCount = rows.filter((row) => row.position_kind === "position").length;
  const modeCopy = MODE_COPY[snapshot?.mode ?? ""];
  const failedAccounts = (snapshot?.accounts ?? []).filter((account) => account.status === "error");

  return (
    <div className="min-h-screen p-4 sm:p-6 lg:p-8">
      <div className="mx-auto flex w-full max-w-[1500px] flex-col gap-6">
        <header className="flex flex-col gap-4 border-b pb-6 xl:flex-row xl:items-end xl:justify-between">
          <div>
            {modeCopy ? (
              <div className="mb-3 inline-flex items-center gap-2 rounded-full border bg-card px-3 py-1 text-xs text-muted-foreground">
                <ShieldCheck className="h-3.5 w-3.5 text-positive" />
                {modeCopy.label}
              </div>
            ) : null}
            <h1 className="text-3xl font-semibold tracking-tight">Portfolio</h1>
            <p className="mt-2 text-sm text-muted-foreground">
              {modeCopy?.blurb ?? "Holdings and F&O positions."} All values are in INR.
            </p>
          </div>
          <div className="flex flex-wrap gap-2">
            <button onClick={() => void download()} disabled={!snapshot} className="inline-flex items-center gap-2 rounded-md border bg-card px-4 py-2 text-sm disabled:opacity-50">
              <Download className="h-4 w-4" />Export CSV
            </button>
            <button onClick={() => void refresh()} disabled={refreshing} className="inline-flex items-center gap-2 rounded-md bg-primary px-4 py-2 text-sm font-medium text-primary-foreground disabled:opacity-50">
              {refreshing ? <Loader2 className="h-4 w-4 animate-spin" /> : <RefreshCw className="h-4 w-4" />}
              {refreshing ? "Refreshing" : "Refresh"}
            </button>
          </div>
        </header>

        {error ? <div className="flex items-start gap-2 rounded-lg border border-danger/30 bg-danger/5 p-4 text-sm text-danger"><AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" />{error}</div> : null}
        {loading ? <div className="flex h-56 items-center justify-center"><Loader2 className="h-6 w-6 animate-spin text-muted-foreground" /></div> : null}

        {!loading && !snapshot ? (
          <section className="rounded-xl border border-dashed p-12 text-center">
            <WifiOff className="mx-auto h-8 w-8 text-muted-foreground" />
            <h2 className="mt-4 font-medium">The portfolio could not be loaded</h2>
            <p className="mt-2 text-sm text-muted-foreground">The gateway is read on demand; nothing is shown until it answers.</p>
            <button onClick={() => void refresh()} className="mt-5 inline-flex items-center gap-2 rounded-md bg-primary px-4 py-2 text-sm font-medium text-primary-foreground">
              <RefreshCw className="h-4 w-4" />Retry
            </button>
          </section>
        ) : null}

        {snapshot ? (
          <>
            <section className="grid gap-3 sm:grid-cols-2 xl:grid-cols-3">
              <Metric
                label="Total assets (INR)"
                value={inr(snapshot.totals.inr, 0)}
                note={`${holdingCount} holdings · ${fnoCount} F&O positions`}
                warningNote={failedAccounts.length ? `${failedAccounts.map((account) => account.broker).join(", ")} could not be read and are excluded from this total` : undefined}
                icon={<WalletCards className="h-4 w-4" />}
              />
              <Metric
                label="Brokers"
                value={`${snapshot.accounts.length - failedAccounts.length}/${snapshot.accounts.length || 0} read`}
                note={snapshot.complete ? "All configured brokers reported" : "Some brokers did not report"}
                tone={snapshot.complete ? "positive" : "warning"}
                icon={snapshot.complete ? <CheckCircle2 className="h-4 w-4" /> : <AlertTriangle className="h-4 w-4" />}
              />
              <Metric label="As of" value={dateTime(snapshot.created_at)} note="When this page last read the account" icon={<RefreshCw className="h-4 w-4" />} />
            </section>

            {snapshot.warnings.length ? (
              <section className="rounded-lg border border-warning/30 bg-warning/5 p-4 text-sm">
                <div className="mb-2 font-medium text-warning">Data notes</div>
                <div className="space-y-1.5">{snapshot.warnings.map((warning) => <div key={warning} className="flex gap-2"><AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-warning" /><span>{warning}</span></div>)}</div>
              </section>
            ) : null}

            <section>
              <div className="mb-3 flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
                <div><h2 className="font-semibold">Broker accounts</h2><p className="mt-1 text-xs text-muted-foreground">Holdings and open F&amp;O positions per account.</p></div>
                <div className="relative w-full sm:w-72"><Search className="absolute left-3 top-2.5 h-4 w-4 text-muted-foreground" /><input value={query} onChange={(event) => setQuery(event.target.value)} placeholder="Search symbol, name or broker" aria-label="Search positions" className="w-full rounded-md border bg-background py-2 pl-9 pr-3 text-sm" /></div>
              </div>
              <div className="flex flex-col gap-4">
                {snapshot.accounts.map((account) => (
                  <BrokerSection
                    key={account.broker}
                    account={account}
                    positions={(snapshot.positions ?? []).filter((row) => row.broker === account.broker && matchesQuery(row))}
                    totalInr={snapshot.totals.inr}
                    filtering={Boolean(needle)}
                    onRetry={() => void refresh()}
                    retryBusy={refreshing}
                  />
                ))}
                {!snapshot.accounts.length ? (
                  <div className="rounded-xl border border-dashed p-8 text-center text-sm text-muted-foreground">
                    No broker reported a portfolio. Check that the TradeX gateway is configured with at least one broker.
                  </div>
                ) : null}
              </div>
            </section>

          </>
        ) : null}
      </div>
    </div>
  );
}

/** Headline figure tile; `warningNote` is the amber caveat under the value. */
function Metric({ label, value, note, warningNote, icon, tone }: { label: string; value: string; note?: string; warningNote?: string; icon: ReactNode; tone?: "positive" | "danger" | "warning" }) {
  const toneClass = tone === "positive" ? "text-positive" : tone === "danger" ? "text-danger" : tone === "warning" ? "text-warning" : "";
  return <div className="rounded-xl border bg-card p-5">
    <div className="flex items-center justify-between text-xs text-muted-foreground"><span>{label}</span>{icon}</div>
    <div className={`mt-3 text-2xl font-semibold tracking-tight ${toneClass}`}>{value}</div>
    {note ? <div className="mt-1 truncate text-xs text-muted-foreground" title={note}>{note}</div> : null}
    {warningNote ? <div className="mt-1 flex items-start gap-1.5 text-xs text-warning"><AlertTriangle className="mt-0.5 h-3 w-3 shrink-0" /><span>{warningNote}</span></div> : null}
  </div>;
}

/**
 * One broker's section: header with the account line (available cash, margin
 * used, equity) and the holdings / F&O tables. An account the gateway could
 * not read shows an unavailable state with a Retry button — never rows.
 */
function BrokerSection({ account, positions, totalInr, filtering, onRetry, retryBusy }: {
  account: PortfolioAccount;
  positions: PortfolioPosition[];
  totalInr: number | null;
  filtering: boolean;
  onRetry: () => void;
  retryBusy: boolean;
}) {
  const failed = account.status === "error";
  const holdings = positions.filter((row) => row.position_kind !== "position");
  const fno = positions.filter((row) => row.position_kind === "position");
  return (
    <section className="overflow-hidden rounded-xl border bg-card">
      <div className="flex flex-col gap-2 border-b bg-muted/30 p-4 sm:flex-row sm:items-center sm:justify-between">
        <div className="flex items-center gap-3">
          <span className="h-2.5 w-2.5 rounded-full" style={{ backgroundColor: BROKER_COLORS[account.broker.toUpperCase()] ?? "#7c8493" }} />
          <div>
            <div className="font-semibold">{account.broker.toUpperCase()}</div>
            <div className="text-xs text-muted-foreground">{account.currency ?? "INR"} · {failed ? "not read" : `${positions.length} rows`}</div>
          </div>
        </div>
        {failed ? (
          <WifiOff className="h-4 w-4 text-danger" />
        ) : (
          <div className="flex flex-wrap items-center gap-x-5 gap-y-1 text-xs">
            <span className="text-muted-foreground">Available cash <span className="ml-1 font-mono tabular-nums text-foreground">{inr(account.broker_account?.balance, 0)}</span></span>
            <span className="text-muted-foreground">Margin used <span className="ml-1 font-mono tabular-nums text-foreground">{inr(account.broker_account?.margin, 0)}</span></span>
            <span className="text-muted-foreground">Equity <span className="ml-1 font-mono tabular-nums font-semibold text-foreground">{inr(account.total_inr ?? account.broker_account?.equity, 0)}</span></span>
          </div>
        )}
      </div>
      {failed ? (
        <div className="flex flex-col items-start gap-3 p-5 sm:flex-row sm:items-center sm:justify-between">
          <div>
            <p className="text-sm font-medium text-danger">Portfolio unavailable for this broker</p>
            <p className="mt-1 text-xs text-muted-foreground">
              {account.error ?? "The gateway could not read this broker."}
              
            </p>
          </div>
          <button onClick={onRetry} disabled={retryBusy} className="inline-flex shrink-0 items-center gap-1.5 rounded-md border px-3 py-1.5 text-xs disabled:opacity-50">
            {retryBusy ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <RefreshCw className="h-3.5 w-3.5" />}
            Retry
          </button>
        </div>
      ) : (
        <div className="flex flex-col gap-6 p-4">
          <PositionTable title="Holdings" rows={holdings} totalInr={totalInr} emptyText="No holdings" filtering={filtering} />
          <PositionTable title="F&O positions" rows={fno} totalInr={totalInr} emptyText="No open F&O positions" filtering={filtering} signed />
        </div>
      )}
    </section>
  );
}

/**
 * One table inside a broker section. A negative quantity always renders with
 * its minus sign and danger styling; with `signed` (F&O) it is additionally
 * called out with a SHORT badge.
 */
function PositionTable({ title, rows, totalInr, emptyText, filtering, signed = false }: {
  title: string;
  rows: PortfolioPosition[];
  /** Portfolio total the weight is a fraction of; null means nothing is known. */
  totalInr: number | null;
  emptyText: string;
  filtering: boolean;
  signed?: boolean;
}) {
  return (
    <div>
      <div className="mb-2 flex items-center gap-2">
        <h3 className={`text-sm font-semibold ${signed ? "text-warning" : ""}`}>{title}</h3>
        <span className="rounded-full bg-muted px-2 py-0.5 text-[11px] text-muted-foreground">{rows.length}</span>
      </div>
      {!rows.length ? (
        <p className={`rounded-lg border border-dashed px-4 py-3 text-sm text-muted-foreground ${signed ? "border-warning/30" : ""}`}>
          {filtering && rows.length === 0 ? "No rows match the search" : emptyText}
        </p>
      ) : (
        <div className="overflow-x-auto rounded-lg border">
          <table className="w-full min-w-[820px] text-sm">
            <thead className="bg-muted/40 text-left text-xs text-muted-foreground">
              <tr>
                <Th>Symbol</Th><Th>Quantity</Th><Th>Avg cost</Th><Th>LTP</Th><Th>Value</Th><Th>Unrealized P&L</Th><Th>Data</Th>
              </tr>
            </thead>
            <tbody className="divide-y">
              {rows.map((row, index) => {
                // The minus sign follows the number itself, not the `signed`
                // badge: a broker-reported negative holding quantity is a short
                // and must render as "-10", not "10". `signed` only decides
                // whether the LONG/SHORT badge is shown.
                const negative = row.quantity < 0;
                void totalInr;
                return (
                  <tr key={`${row.instrument ?? row.symbol}-${row.position_kind}-${index}`} className="hover:bg-muted/20">
                    <Td>
                      <div className="font-medium" dir="ltr">{row.symbol}</div>
                      <div className="max-w-56 truncate text-xs text-muted-foreground" title={row.name}>{row.name}</div>
                      {row.instrument ? <div className="text-xs text-muted-foreground" dir="ltr">{row.instrument}</div> : null}
                    </Td>
                    <Td>
                      <span className={`font-mono tabular-nums ${negative ? "text-danger" : ""}`}>
                        {negative ? "-" : ""}{quantity(Math.abs(row.quantity))}
                      </span>
                      {signed ? <span className={`ml-2 rounded px-1.5 py-0.5 text-[10px] font-semibold ${negative ? "bg-danger/10 text-danger" : "bg-positive/10 text-positive"}`}>{negative ? "SHORT" : "LONG"}</span> : null}
                    </Td>
                    <Td>{price(row.cost_price)}</Td>
                    <Td>{row.priced ? price(row.market_price) : "—"}</Td>
                    <Td>{row.priced ? inr(row.market_value) : "—"}</Td>
                    <Td>
                      <span className={`font-mono tabular-nums ${row.unrealized_pnl == null ? "text-muted-foreground" : row.unrealized_pnl >= 0 ? "text-positive" : "text-danger"}`}>
                        {signedInr(row.unrealized_pnl)}{row.pnl_pct != null ? ` · ${pct(row.pnl_pct)}` : ""}
                      </span>
                    </Td>
                    <Td>{row.priced ? <span className="rounded-full bg-positive/10 px-2 py-1 text-xs text-positive">Priced</span> : <span className="rounded-full bg-muted px-2 py-1 text-xs text-muted-foreground">Unpriced</span>}</Td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

function Th({ children }: { children: ReactNode }) { return <th className="whitespace-nowrap px-4 py-3 font-medium">{children}</th>; }
function Td({ children }: { children: ReactNode }) { return <td className="px-4 py-3">{children}</td>; }
