import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { AlphaZoo } from "../AlphaZoo";
import { clearAnalysisState } from "@/hooks/useAnalysisState";

const mock = vi.hoisted(() => ({
  listAlphas: vi.fn(),
  getAlphaReadiness: vi.fn(),
}));

vi.mock("@/hooks/useChartLifecycle", () => ({ useChartLifecycle: vi.fn() }));
vi.mock("@/lib/api", () => ({ api: mock }));

beforeEach(() => {
  clearAnalysisState("alpha-bench:alpha101:alpha101_001");
  vi.clearAllMocks();
  mock.getAlphaReadiness.mockResolvedValue({
    universes: { csi300: { ready: false, reason: "no_lake_coverage" } },
    zoo_counts: { alpha101: 1 },
  });
  mock.listAlphas.mockResolvedValue({
    status: "ok",
    alphas: [
      {
        id: "alpha101_001",
        zoo: "alpha101",
        theme: ["momentum"],
        universe: ["equity_us"],
        nickname: "Test alpha",
        decay_horizon: 3,
      },
    ],
    total: 1,
    returned: 1,
    truncated: false,
  });
});

const page = (path: string) =>
  render(
    <MemoryRouter initialEntries={[path]}>
      <AlphaZoo />
    </MemoryRouter>,
  );

it("bench route shows the not-computed notice instead of fabricated results", async () => {
  page("/alpha-zoo/bench?zoo=alpha101&alpha_id=alpha101_001&universe=sp500");
  expect(
    await screen.findByRole("heading", { name: "Benchmarks are not computed in this build" }),
  ).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Run benchmark" })).not.toBeInTheDocument();
});

it("compare route shows the not-computed notice", async () => {
  page("/alpha-zoo/compare?ids=alpha101_001");
  expect(
    await screen.findByRole("heading", { name: "Benchmarks are not computed in this build" }),
  ).toBeInTheDocument();
});

it("browse route still lists the catalogue without bench actions", async () => {
  page("/alpha-zoo");
  expect(await screen.findByText("alpha101_001")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Run benchmark" })).not.toBeInTheDocument();
  expect(screen.queryByRole("link", { name: /Compare/ })).not.toBeInTheDocument();
});
