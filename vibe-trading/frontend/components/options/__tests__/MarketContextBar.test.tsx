import { fireEvent, render, screen } from "@testing-library/react";
import { MarketContextBar } from "../MarketContextBar";

const { t } = vi.hoisted(() => ({ t: (key: string) => key }));
vi.mock("react-i18next", () => ({ useTranslation: () => ({ t }) }));

function props(overrides: Partial<Parameters<typeof MarketContextBar>[0]> = {}) {
  return {
    underlying: "NIFTY",
    expiryDate: "2026-12-24",
    spot: 25000,
    expiryDays: 6,
    source: "live" as const,
    manual: false,
    loading: false,
    error: null as string | null,
    onLoad: vi.fn(),
    onExpiryChange: vi.fn(),
    onSpotChange: vi.fn(),
    onExpiryDaysChange: vi.fn(),
    ...overrides,
  };
}

it("submits the typed underlying upper-cased on Load chain", () => {
  const p = props();
  render(<MarketContextBar {...p} />);
  fireEvent.change(screen.getByLabelText("options.context.underlying"), { target: { value: " banknifty " } });
  fireEvent.click(screen.getByRole("button", { name: "options.context.load" }));
  expect(p.onLoad).toHaveBeenCalledWith("BANKNIFTY");
});

it("locks spot and days to expiry when the chain supplies them", () => {
  render(<MarketContextBar {...props()} />);
  expect(screen.getByLabelText("options.context.spot")).toHaveAttribute("readonly");
  expect(screen.getByLabelText("options.context.daysToExpiry")).toHaveAttribute("readonly");
});

it("lets manual mode edit spot and days to expiry and shows the hint", () => {
  const p = props({ source: "manual", manual: true, spot: 100, expiryDays: 30 });
  render(<MarketContextBar {...p} />);
  const spot = screen.getByLabelText("options.context.spot");
  expect(spot).not.toHaveAttribute("readonly");
  fireEvent.change(spot, { target: { value: "105" } });
  expect(p.onSpotChange).toHaveBeenCalledWith(105);
  fireEvent.change(screen.getByLabelText("options.context.daysToExpiry"), { target: { value: "12" } });
  expect(p.onExpiryDaysChange).toHaveBeenCalledWith(12);
  expect(screen.getByText("options.context.manualHint")).toBeInTheDocument();
});

it("forwards the expiry date, the source badge, loading and errors", () => {
  const p = props({ loading: true, error: "offline", source: "core" });
  render(<MarketContextBar {...p} />);
  fireEvent.change(screen.getByLabelText("options.context.expiry"), { target: { value: "2026-12-31" } });
  expect(p.onExpiryChange).toHaveBeenCalledWith("2026-12-31");
  expect(screen.getByText("options.context.source.core")).toBeInTheDocument();
  expect(screen.getByText("options.context.loading")).toBeInTheDocument();
  expect(screen.getByRole("alert")).toHaveTextContent("offline");
});
