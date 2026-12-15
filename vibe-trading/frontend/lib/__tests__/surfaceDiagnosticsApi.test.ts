import { afterEach, expect, it, vi } from "vitest";
import { api } from "../api";
import type { SurfaceDiagnosticsRequest } from "../surfaceDiagnostics";

const body: SurfaceDiagnosticsRequest = {
  observations: [{ strike: 100, time_to_expiry: 1, implied_volatility: 0.2 }],
  spot: 100,
  risk_free_rate: 0.03,
  dividend_yield: 0.01,
};

afterEach(() => vi.unstubAllGlobals());

it("posts the original observations to the core diagnostic endpoint with no stored key", async () => {
  vi.stubGlobal("localStorage", {
    getItem: vi.fn(() => "surface-test-key"),
    setItem: vi.fn(),
    removeItem: vi.fn(),
  });
  const result = {
    basis: "european_bsm_calls", scope: "observed_strikes_per_expiry",
    parameters: { spot: 100, risk_free_rate: 0.03, dividend_yield: 0.01, relative_price_tolerance: 1e-9 },
    checked: { vertical_spreads: 0, butterflies: 0 },
    slices: [{ time_to_expiry: 1, observations: 1, status: "insufficient_points", reason: null, tolerance: null, vertical_spreads: 0, butterflies: 0 }],
    total_findings: 0, limit: 20, findings: [],
  };
  const fetchMock = vi.fn().mockResolvedValue(new Response(JSON.stringify(result), {
    headers: { "content-type": "application/json" },
  }));
  vi.stubGlobal("fetch", fetchMock);

  await expect(api.diagnoseVolatilitySurface(body)).resolves.toEqual(result);

  expect(fetchMock).toHaveBeenCalledOnce();
  const [path, init] = fetchMock.mock.calls[0] as [string, RequestInit];
  expect(path).toBe("/api/options/volatility-surface/diagnostics");
  expect(init.method).toBe("POST");
  expect(init.body).toBe(JSON.stringify(body));
  expect(JSON.stringify(init.headers ?? {})).not.toContain("surface-test-key");
});

it("forwards an already aborted caller signal instead of creating an active request", async () => {
  const controller = new AbortController();
  controller.abort();
  const fetchMock = vi.fn((_path: string, options: RequestInit) => {
    expect(options.signal?.aborted).toBe(true);
    return Promise.reject(new DOMException("aborted", "AbortError"));
  });
  vi.stubGlobal("fetch", fetchMock);

  await expect(api.diagnoseVolatilitySurface(body, controller.signal)).rejects.toMatchObject({ name: "AbortError" });
});
