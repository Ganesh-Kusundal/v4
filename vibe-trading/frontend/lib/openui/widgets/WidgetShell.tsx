import type { ReactNode } from "react";
import type { SourceBinding } from "@openuidev/react-lang";
import { AlertCircle } from "lucide-react";
import { cn } from "@/lib/utils";
import {
  isSyntheticMarketRow,
  provenanceLabel,
  SYNTHETIC_SOURCE,
  UNAVAILABLE_SOURCE,
} from "../../../../shared/format.ts";

export interface WidgetShellProps {
  title: string;
  subtitle?: string;
  source?: string | null;
  loading?: boolean;
  error?: string | null;
  unavailableReason?: string | null;
  children?: ReactNode;
  className?: string;
  sourceBinding?: SourceBinding;
}

function badgeToneClass(source: string): string {
  if (source === UNAVAILABLE_SOURCE) {
    return "border-border/70 bg-muted/60 text-muted-foreground";
  }
  if (source === SYNTHETIC_SOURCE || isSyntheticMarketRow({ source })) {
    return "border-warning/40 bg-warning/10 text-warning";
  }
  return "border-primary/30 bg-primary/10 text-primary";
}

export function WidgetShell({
  title,
  subtitle,
  source,
  loading = false,
  error,
  unavailableReason,
  children,
  className,
  sourceBinding,
}: WidgetShellProps) {
  const normalizedSource = typeof source === "string" && source.trim() ? source.trim() : null;
  const errorText = typeof error === "string" && error.trim() ? error.trim() : null;
  const reasonText =
    typeof unavailableReason === "string" && unavailableReason.trim()
      ? unavailableReason.trim()
      : null;
  const isUnavailable =
    normalizedSource === UNAVAILABLE_SOURCE || Boolean(errorText) || Boolean(reasonText);

  return (
    <section
      {...(sourceBinding ?? {})}
      aria-busy={loading || undefined}
      className={cn(
        "rounded-xl border border-border/70 bg-card text-card-foreground shadow-sm overflow-hidden",
        className,
      )}
    >
      <header className="flex flex-wrap items-start justify-between gap-2 border-b border-border/60 bg-muted/20 px-4 py-2.5">
        <div className="min-w-0">
          <h3 className="truncate text-sm font-semibold text-foreground">{title}</h3>
          {subtitle ? (
            <p className="mt-0.5 truncate text-xs text-muted-foreground">{subtitle}</p>
          ) : null}
        </div>
        {normalizedSource ? (
          <span
            className={cn(
              "inline-flex shrink-0 items-center rounded-md border px-2 py-0.5 font-mono text-[10px] font-medium",
              badgeToneClass(normalizedSource),
            )}
          >
            {provenanceLabel(normalizedSource)}
          </span>
        ) : null}
      </header>

      <div className="p-4">
        {loading ? (
          <div className="space-y-2.5" role="status" aria-label="Loading widget">
            <div className="h-4 w-1/3 animate-pulse rounded bg-muted/50" />
            <div className="h-52 w-full animate-pulse rounded-lg bg-muted/40" />
          </div>
        ) : isUnavailable ? (
          <div
            role="status"
            className="flex min-h-[140px] flex-col items-center justify-center gap-2 rounded-lg border border-dashed border-border/70 bg-muted/20 px-4 py-6 text-center"
          >
            <AlertCircle className="h-5 w-5 text-muted-foreground" aria-hidden="true" />
            <p className="text-xs font-medium text-foreground">Data unavailable</p>
            <p className="max-w-md text-xs text-muted-foreground">
              {errorText ?? reasonText ?? "No live or historical market data could be retrieved."}
            </p>
          </div>
        ) : (
          children
        )}
      </div>
    </section>
  );
}
