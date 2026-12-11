/**
 * Provenance for every quantitative payload crossing a service boundary.
 * A value without provenance is a bug: the UI renders `unavailable`
 * (with `reason`) instead of a default, and demo/synthetic data is
 * labeled via `source` rather than presented as measured.
 *
 * W4A T3 note: endpoint DTOs in `./generated/api.ts` carry `source`/`as_of`
 * inline per field; this module remains the shared vocabulary + label
 * mapping helpers (hand-written, like `format.ts`), not an endpoint type.
 */
export type ProvenanceSource =
  | "datalake"
  | "gateway"
  | "provider"
  | "catalog"
  | "user"
  | "computed"
  | "unavailable";

export interface Provenance {
  source: ProvenanceSource;
  /** ISO-8601 instant the data was read/computed, or null when unknown. */
  as_of: string | null;
  /** Why the value is unavailable or synthetic, when applicable. */
  reason?: string;
}

/**
 * Map a raw upstream source label (market-data series sources, gateway
 * labels, core source_by_symbol values) onto the Provenance vocabulary.
 * Unknown labels are preserved in `reason` under `provider` rather than
 * being silently upgraded to a trusted source.
 */
export function provenanceFromSourceLabel(
  label: string,
  asOf: string | null = null,
): Provenance {
  if (label === "unavailable") {
    return { source: "unavailable", as_of: asOf, reason: "no data source available" };
  }
  if (label === "local_sim") {
    return { source: "catalog", as_of: asOf, reason: "synthetic local_sim bars" };
  }
  if (label === "datalake") {
    return { source: "datalake", as_of: asOf };
  }
  if (label.startsWith("gateway")) {
    return { source: "gateway", as_of: asOf };
  }
  return { source: "provider", as_of: asOf, reason: label };
}
