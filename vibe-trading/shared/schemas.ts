import { z } from "zod";

/**
 * Boundary contracts for upstream (Python core / gateway) payloads the BFF
 * consumes. Schemas are deliberately passthrough: they pin the
 * load-bearing field shapes the BFF arithmetic depends on and let unknown
 * fields flow, so additive core changes don't break the BFF — but a
 * wrong-typed load-bearing field fails closed (typed unavailable) instead
 * of leaking undefined/NaN into metrics.
 *
 * W4A T3 decision: the compile-time types are superseded by the generated
 * client (`./generated/api.ts`, from `interfaces/contracts/schema.json`),
 * but these runtime zod validators stay hand-written — openapi-typescript
 * emits types only, and dropping runtime validation would leak malformed
 * upstream fields into BFF arithmetic. W4E (4b) rewires consumption.
 */

export const simulatePortfolioResultSchema = z
  .object({
    equity_curve: z.array(
      z
        .object({
          time: z.string(),
          equity: z.number(),
          drawdown: z.number(),
        })
        .passthrough(),
    ),
    daily_rets: z.array(z.number()).optional(),
    source_by_symbol: z.record(z.string(), z.string()).optional(),
  })
  .passthrough();

export type SimulatePortfolioResult = z.infer<typeof simulatePortfolioResultSchema>;

export const gatewayHealthSchema = z
  .object({
    status: z.string().optional(),
    ready: z.boolean().optional(),
    brokers: z.array(z.record(z.string(), z.unknown())).optional(),
    feed: z.record(z.string(), z.unknown()).optional(),
  })
  .passthrough();

export type GatewayHealthPayload = z.infer<typeof gatewayHealthSchema>;

/**
 * Frontend-facing payload contracts (BFF → UI). Passthrough by design:
 * these pin the load-bearing fields components render, so a malformed
 * payload fails closed at the api boundary instead of reaching components
 * as undefined/NaN. Full-fidelity payloads (run detail bodies, portfolio
 * snapshots) keep their existing TS types; only their envelope/load-
 * bearing fields are schema-checked here.
 */
export const runListItemSchema = z
  .object({
    run_id: z.string(),
    status: z.string(),
    created_at: z.string(),
    prompt: z.string().optional(),
    total_return: z.number().nullable().optional(),
    sharpe: z.number().nullable().optional(),
    codes: z.array(z.string()).optional(),
    start_date: z.string().optional(),
    end_date: z.string().optional(),
  })
  .passthrough();

export const runListSchema = z.array(runListItemSchema);

export const runPreviewSchema = z
  .object({
    metrics: z.record(z.string(), z.unknown()).nullable(),
    equity_curve: z.array(
      z
        .object({ time: z.string(), equity: z.number(), drawdown: z.number() })
        .passthrough(),
    ),
    report_worthy: z.boolean(),
  })
  .passthrough();

export const runDataSchema = z
  .object({
    run_id: z.string(),
    metrics: z.record(z.string(), z.unknown()).nullable().optional(),
    equity_curve: z
      .array(
        z
          .object({ time: z.string(), equity: z.number(), drawdown: z.number() })
          .passthrough(),
      )
      .optional(),
  })
  .passthrough();

export const portfolioSnapshotEnvelopeSchema = z
  .object({
    status: z.string(),
    snapshot: z.record(z.string(), z.unknown()).nullable(),
  })
  .passthrough();
