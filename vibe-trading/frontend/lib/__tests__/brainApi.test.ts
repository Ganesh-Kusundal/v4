import { afterEach, expect, it, vi } from "vitest";
import { api } from "../api";

afterEach(() => vi.unstubAllGlobals());

it("discard sends a proposal id with slashes as one encoded path segment", async () => {
  const fetchMock = vi.fn().mockResolvedValue(new Response(JSON.stringify({ proposal_id: "run-1/c0/p1", status: "discarded" }), {
    headers: { "content-type": "application/json" },
  }));
  vi.stubGlobal("fetch", fetchMock);

  await expect(api.discardBrainProposal("run-1/c0/p1")).resolves.toEqual({ proposal_id: "run-1/c0/p1", status: "discarded" });

  const [path, init] = fetchMock.mock.calls[0] as [string, RequestInit];
  // The route is /proposals/{proposal_id:path}/discard and decodes the segment back.
  expect(path).toBe("/api/brain/proposals/run-1%2Fc0%2Fp1/discard");
  expect(init.method).toBe("POST");
});
