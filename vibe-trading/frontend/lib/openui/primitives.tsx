import React from "react";
import {
  defineComponent,
  reactive,
  useIsStreaming,
  useStateField,
} from "@openuidev/react-lang";
import { z } from "zod/v4";

const GAP_CLASSES: Record<"sm" | "md" | "lg", string> = {
  sm: "gap-2",
  md: "gap-3",
  lg: "gap-4",
};

const BADGE_TONE_CLASSES: Record<
  "neutral" | "positive" | "negative" | "warning",
  string
> = {
  neutral: "bg-muted/60 text-muted-foreground border-border/60",
  positive: "bg-success/10 text-success border-success/30",
  negative: "bg-danger/10 text-danger border-danger/30",
  warning: "bg-warning/10 text-warning border-warning/30",
};

function coerceGap(gap: unknown): string {
  if (gap === "sm" || gap === "md" || gap === "lg") {
    return GAP_CLASSES[gap];
  }
  return GAP_CLASSES.md;
}

function coerceArray<T = unknown>(value: unknown): T[] {
  if (Array.isArray(value)) return value as T[];
  if (value === undefined || value === null) return [];
  return [value as T];
}

function coerceString(value: unknown, fallback = ""): string {
  if (typeof value === "string") return value;
  if (typeof value === "number" || typeof value === "boolean") {
    return String(value);
  }
  return fallback;
}

function coerceFiniteNumber(value: unknown, fallback: number): number {
  if (typeof value === "number" && Number.isFinite(value)) return value;
  if (typeof value === "string") {
    const trimmed = value.trim();
    if (trimmed.length > 0) {
      const parsed = Number(trimmed);
      if (Number.isFinite(parsed)) return parsed;
    }
  }
  return fallback;
}

export const Col = defineComponent({
  name: "Col",
  props: z.object({
    children: z.array(z.any()),
    gap: z.enum(["sm", "md", "lg"]).optional(),
  }),
  description:
    "Vertical stack layout arranging child components in a column with configurable gap.",
  component: ({ props, renderNode, bindSource }) => {
    const items = coerceArray(props?.children);
    return (
      <div
        {...bindSource?.()}
        className={`flex flex-col ${coerceGap(props?.gap)}`}
      >
        {items.map((c, i) => (
          <React.Fragment key={i}>{renderNode(c)}</React.Fragment>
        ))}
      </div>
    );
  },
});

export const Row = defineComponent({
  name: "Row",
  props: z.object({
    children: z.array(z.any()),
    gap: z.enum(["sm", "md", "lg"]).optional(),
  }),
  description:
    "Responsive horizontal grid placing child components side-by-side on wider viewports.",
  component: ({ props, renderNode, bindSource }) => {
    const items = coerceArray(props?.children);
    return (
      <div
        {...bindSource?.()}
        className={`grid grid-cols-1 sm:grid-cols-2 ${coerceGap(props?.gap)}`}
      >
        {items.map((c, i) => (
          <div key={i} className="min-w-0">
            {renderNode(c)}
          </div>
        ))}
      </div>
    );
  },
});

export const Card = defineComponent({
  name: "Card",
  props: z.object({
    title: z.string(),
    children: z.array(z.any()),
    subtitle: z.string().optional(),
  }),
  description:
    "Titled card surface grouping related widgets, tables, or metrics.",
  component: ({ props, renderNode, bindSource }) => {
    const title = coerceString(props?.title);
    const subtitle = coerceString(props?.subtitle);
    const items = coerceArray(props?.children);

    return (
      <div
        {...bindSource?.()}
        className="rounded-xl border border-border/60 bg-card p-3.5 shadow-sm flex flex-col gap-2.5"
      >
        {(title || subtitle) && (
          <div className="flex flex-col gap-0.5">
            {title && (
              <h3
                {...bindSource?.("title")}
                className="text-sm font-semibold text-foreground leading-snug"
              >
                {title}
              </h3>
            )}
            {subtitle && (
              <p
                {...bindSource?.("subtitle")}
                className="text-xs text-muted-foreground"
              >
                {subtitle}
              </p>
            )}
          </div>
        )}
        <div className="flex flex-col gap-2.5">
          {items.map((c, i) => (
            <React.Fragment key={i}>{renderNode(c)}</React.Fragment>
          ))}
        </div>
      </div>
    );
  },
});

export const Badge = defineComponent({
  name: "Badge",
  props: z.object({
    label: z.string(),
    tone: z.enum(["neutral", "positive", "negative", "warning"]).optional(),
  }),
  description:
    "Compact status pill displaying a short label with semantic color tone.",
  component: ({ props, bindSource }) => {
    const label = coerceString(props?.label);
    const rawTone = props?.tone;
    const tone =
      rawTone === "positive" ||
      rawTone === "negative" ||
      rawTone === "warning" ||
      rawTone === "neutral"
        ? rawTone
        : "neutral";

    return (
      <span
        {...bindSource?.()}
        className={`inline-flex items-center rounded-full border px-2 py-0.5 text-xs font-medium leading-tight ${BADGE_TONE_CLASSES[tone]}`}
      >
        {label}
      </span>
    );
  },
});

export const Slider = defineComponent({
  name: "Slider",
  props: z.object({
    value: reactive(z.number()),
    min: z.number(),
    max: z.number(),
    step: z.number(),
    label: z.string(),
    unit: z.string().optional(),
  }),
  description:
    "Interactive numeric range slider bound to a reactive $state variable.",
  component: ({ props, bindSource }) => {
    const field = useStateField("value", props?.value);
    const isStreaming = useIsStreaming();

    const rawMin = coerceFiniteNumber(props?.min, 0);
    const rawMax = coerceFiniteNumber(props?.max, Math.max(rawMin + 100, 100));
    const min = Math.min(rawMin, rawMax);
    const max = Math.max(rawMin, rawMax);
    const rawStep = coerceFiniteNumber(props?.step, 1);
    const step = rawStep > 0 ? rawStep : 1;
    const label = coerceString(props?.label, "Value");
    const unit = coerceString(props?.unit);

    const currentValue = coerceFiniteNumber(field.value, min);
    const clampedValue = Math.min(max, Math.max(min, currentValue));
    const unitSuffix = unit
      ? unit.startsWith("%")
        ? unit
        : ` ${unit}`
      : "";

    return (
      <div {...bindSource?.()} className="flex flex-col gap-1.5">
        <div className="flex items-center justify-between gap-2 text-xs">
          <span
            {...bindSource?.("label")}
            className="font-medium text-foreground"
          >
            {label}
          </span>
          <span
            {...bindSource?.("value")}
            className="font-mono tabular-nums font-semibold text-foreground"
          >
            {clampedValue}
            {unitSuffix}
          </span>
        </div>
        <input
          type="range"
          min={min}
          max={max}
          step={step}
          value={clampedValue}
          disabled={isStreaming}
          aria-label={label}
          onChange={(e) => {
            const next = Number(e.target.value);
            if (Number.isFinite(next)) {
              field.setValue(next);
            }
          }}
          className="w-full accent-primary cursor-pointer disabled:cursor-not-allowed disabled:opacity-60"
        />
      </div>
    );
  },
});

export const Table = defineComponent({
  name: "Table",
  props: z.object({
    columns: z.array(z.string()),
    rows: z.array(z.array(z.union([z.string(), z.number()]))),
    caption: z.string().optional(),
  }),
  description:
    "Responsive data table displaying header columns, tabular rows, and an optional caption.",
  component: ({ props, bindSource }) => {
    const columns = coerceArray(props?.columns).map((col) => coerceString(col));
    const rows = coerceArray(props?.rows).map((row) => coerceArray(row));
    const caption = coerceString(props?.caption);

    return (
      <div
        {...bindSource?.()}
        className="overflow-x-auto rounded-lg border border-border/50"
      >
        <table className="w-full border-collapse font-sans">
          {caption && (
            <caption
              {...bindSource?.("caption")}
              className="caption-top border-b border-border/50 px-3 py-1.5 text-left text-xs text-muted-foreground"
            >
              {caption}
            </caption>
          )}
          {columns.length > 0 && (
            <thead>
              <tr className="bg-muted/30">
                {columns.map((col, idx) => (
                  <th
                    key={idx}
                    className="border border-border/50 px-3 py-1.5 text-left text-xs font-medium text-foreground whitespace-nowrap"
                  >
                    {col}
                  </th>
                ))}
              </tr>
            </thead>
          )}
          <tbody>
            {rows.map((cells, rowIdx) => (
              <tr key={rowIdx} className="even:bg-muted/30">
                {cells.map((cell, cellIdx) => (
                  <td
                    key={cellIdx}
                    className={`border border-border/50 px-3 py-1.5 text-xs text-foreground ${
                      typeof cell === "number" ? "font-mono tabular-nums" : ""
                    }`}
                  >
                    {coerceString(cell)}
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    );
  },
});
