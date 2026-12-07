import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";
import { ExtraEtfImport } from "../ExtraEtfImport";
import { api } from "@/lib/api";
import i18n from "@/i18n";

vi.mock("@/lib/api", async () => {
  const actual = await vi.importActual<typeof import("@/lib/api")>("@/lib/api");
  return { ...actual, api: { ...actual.api, importExtraEtf: vi.fn(), proposePortfolioRebalance: vi.fn() } };
});
beforeEach(async () => { vi.clearAllMocks(); await i18n.changeLanguage("en"); });

it("imports with the file's mtime and user-confirmed count and freshness", async () => {
  vi.mocked(api.importExtraEtf).mockResolvedValue({ status: "ok", import: { id: "extraetf-a" } });
  const reload = vi.fn().mockResolvedValue(undefined);
  render(<ExtraEtfImport onImported={reload} />);
  const file = new File(["original CSV"], "holdings.csv", { type: "text/csv", lastModified: 1791800000000 });
  Object.defineProperty(file, "text", { value: async () => "original CSV" });
  fireEvent.change(screen.getByLabelText("Investments CSV"), { target: { files: [file] } });
  fireEvent.change(screen.getByLabelText("Account label"), { target: { value: "My export" } });
  fireEvent.change(screen.getByLabelText(/Expected holdings count/), { target: { value: "27" } });
  fireEvent.change(screen.getByLabelText(/Maximum file age/), { target: { value: "3" } });
  fireEvent.submit(screen.getByRole("button", { name: "Import file" }).closest("form")!);
  await waitFor(() => expect(reload).toHaveBeenCalledOnce());
  expect(api.importExtraEtf).toHaveBeenCalledWith({ csv_text: "original CSV", label: "My export", source_mtime: new Date(file.lastModified).toISOString(), expected_positions: 27, max_age_days: 3 });
  expect(screen.getByRole("status")).toHaveTextContent("then save and refresh");
});

// The "pins a proposal to the shown snapshot" case was deleted: it fed an
// IBKR/Longbridge-style USD/EUR snapshot (`totals: { usd: 1000 }`,
// `combined_holdings`, `market_value_usd`) and asserted UI the gateway
// portfolio round removed. Per the plan owner, it is not satisfied with fake
// data. The live rebalance behaviour is value-only drift over the INR snapshot
// and is covered by the backend route tests (portfolioRoutes.test.ts).
