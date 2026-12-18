import { fireEvent, render, screen } from "@testing-library/react";
import type { OptionsChainData, OptionsContractRow } from "@/lib/options";
import { OptionChainPicker } from "../OptionChainPicker";

const { t } = vi.hoisted(() => ({
  t: (key: string, vars?: Record<string, unknown>) =>
    vars && vars.strike !== undefined ? `${key}:${vars.strike}` : key,
}));
vi.mock("react-i18next", () => ({ useTranslation: () => ({ t }) }));

function contract(strike: number, side: "call" | "put"): OptionsContractRow {
  return {
    contract_symbol: `${side}-${strike}`,
    strike,
    last_price: side === "call" ? 120.5 : 95,
    bid: null,
    ask: null,
    volume: null,
    open_interest: null,
    implied_volatility: 0.14,
    delta: side === "call" ? 0.55 : -0.45,
    in_the_money: false,
    expiration: 0,
  };
}

function chain(strikes: number[], atm: number | null): OptionsChainData {
  return {
    ticker: "NIFTY",
    underlying_price: 100,
    atm_strike: atm,
    expiration: 0,
    expirations: [],
    calls_count: strikes.length,
    puts_count: strikes.length,
    calls: strikes.map((strike) => contract(strike, "call")),
    puts: strikes.map((strike) => contract(strike, "put")),
  };
}

const noop = () => {};

function renderPicker(overrides: Partial<Parameters<typeof OptionChainPicker>[0]> = {}) {
  return render(
    <OptionChainPicker
      chain={chain([90, 100, 110], 100)}
      loading={false}
      error={null}
      showAll={false}
      focusedLeg={null}
      onPick={noop}
      onAddLeg={noop}
      onToggleShowAll={noop}
      {...overrides}
    />,
  );
}

it("merges calls and puts by strike and marks the server ATM strike", () => {
  renderPicker();
  expect(screen.getAllByRole("row")).toHaveLength(4);
  expect(screen.getByText("options.chain.atm").closest("td")).toHaveTextContent("100");
});

it("does not invent an ATM badge when the server sends none", () => {
  renderPicker({ chain: chain([90, 100, 110], null) });
  expect(screen.queryByText("options.chain.atm")).not.toBeInTheDocument();
});

it("picks strike, side and premium from the clicked chain cell and adds via +", () => {
  const onPick = vi.fn();
  const onAddLeg = vi.fn();
  renderPicker({ chain: chain([100], 100), onPick, onAddLeg });
  fireEvent.click(screen.getByRole("button", { name: "options.chain.pickCall:100" }));
  expect(onPick).toHaveBeenCalledWith({ option_type: "call", strike: 100, premium: 120.5 });
  fireEvent.click(screen.getByRole("button", { name: "options.chain.pickPut:100" }));
  expect(onPick).toHaveBeenLastCalledWith({ option_type: "put", strike: 100, premium: 95 });
  fireEvent.click(screen.getByRole("button", { name: "options.chain.addPut:100" }));
  expect(onAddLeg).toHaveBeenCalledWith({ option_type: "put", strike: 100, premium: 95 });
});

it("keeps a seven-strike window around the ATM unless show-all is on", () => {
  const strikes = [70, 80, 90, 100, 110, 120, 130, 140, 150, 160];
  const { rerender } = renderPicker({ chain: chain(strikes, 110) });
  expect(screen.getAllByRole("row")).toHaveLength(8);
  expect(screen.getByRole("button", { name: "options.chain.pickCall:80" })).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "options.chain.pickCall:70" })).not.toBeInTheDocument();
  rerender(
    <OptionChainPicker
      chain={chain(strikes, 110)}
      loading={false}
      error={null}
      showAll
      focusedLeg={null}
      onPick={noop}
      onAddLeg={noop}
      onToggleShowAll={noop}
    />,
  );
  expect(screen.getAllByRole("row")).toHaveLength(11);
});

it("shows the expiry hint, the no-data message and the error verbatim", () => {
  const { rerender } = renderPicker({ chain: null });
  expect(screen.getByText("options.chain.pickExpiry")).toBeInTheDocument();
  rerender(
    <OptionChainPicker chain={chain([], null)} loading={false} error={null} showAll={false}
      focusedLeg={null} onPick={noop} onAddLeg={noop} onToggleShowAll={noop} />,
  );
  expect(screen.getByText("options.chain.noData")).toBeInTheDocument();
  rerender(
    <OptionChainPicker chain={null} loading={false} error="offline" showAll={false}
      focusedLeg={null} onPick={noop} onAddLeg={noop} onToggleShowAll={noop} />,
  );
  expect(screen.getByRole("alert")).toHaveTextContent("offline");
});
