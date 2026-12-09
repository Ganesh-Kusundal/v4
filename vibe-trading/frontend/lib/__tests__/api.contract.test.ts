import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

async function loadApiModule() {
  vi.resetModules();
  return import("../api");
}

describe("contract validation at the api boundary", () => {
  beforeEach(() => {
    vi.stubGlobal("localStorage", {
      getItem: vi.fn(() => ""),
      setItem: vi.fn(),
      removeItem: vi.fn(),
    });
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    vi.resetModules();
  });

  it("a malformed run payload fails closed with contract_violation", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        new Response(JSON.stringify({ run_id: 42, metrics: "hot" }), {
          status: 200,
          headers: { "content-type": "application/json" },
        }),
      ),
    );
    const { api } = await loadApiModule();
    await expect(api.getRun("r1")).rejects.toMatchObject({ code: "contract_violation" });
  });

  it("a malformed runs list fails closed with contract_violation", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        new Response(JSON.stringify([{ run_id: "r1", status: "completed", created_at: 123 }]), {
          status: 200,
          headers: { "content-type": "application/json" },
        }),
      ),
    );
    const { api } = await loadApiModule();
    await expect(api.listRuns()).rejects.toMatchObject({ code: "contract_violation" });
  });

  it("well-formed runs list and portfolio envelope pass through", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify([
            {
              run_id: "r1",
              status: "completed",
              created_at: "2026-01-01T00:00:00.000Z",
              total_return: 0.12,
              sharpe: 1.4,
              codes: ["RELIANCE"],
            },
          ]),
          { status: 200, headers: { "content-type": "application/json" } },
        ),
      )
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ status: "ok", snapshot: null }), {
          status: 200,
          headers: { "content-type": "application/json" },
        }),
      );
    vi.stubGlobal("fetch", fetchMock);
    const { api } = await loadApiModule();
    const runs = await api.listRuns();
    expect(runs[0]?.run_id).toBe("r1");
    const portfolio = await api.getPortfolio();
    expect(portfolio.snapshot).toBeNull();
  });
});
