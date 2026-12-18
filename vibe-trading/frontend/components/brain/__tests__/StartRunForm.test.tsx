import { fireEvent, render, screen, within } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";
import { StartRunForm } from "../StartRunForm";

const apiMock = vi.hoisted(() => ({ getBrainMenu: vi.fn() }));
vi.mock("@/lib/api", async () => {
  const actual = await vi.importActual<typeof import("@/lib/api")>("@/lib/api");
  return { ...actual, api: apiMock };
});

beforeEach(() => {
  vi.clearAllMocks();
  apiMock.getBrainMenu.mockResolvedValue({ menu: {}, grids: { sma_cross: {}, bracket_breakout: {} } });
});

async function openForm(onSubmit = vi.fn()) {
  render(<StartRunForm disabled={false} onSubmit={onSubmit} />);
  const toggle = screen.getByRole("button", { name: "New run" });
  expect(toggle).toHaveAttribute("aria-expanded", "false");
  expect(screen.queryByRole("form", { name: "Start a run" })).toBeNull();
  fireEvent.click(toggle);
  const form = await screen.findByRole("form", { name: "Start a run" });
  await within(form).findByRole("option", { name: "Breakout" });
  return { form, onSubmit };
}

const fill = (form: HTMLElement, values: { symbols?: string; from?: string; to?: string }) => {
  if (values.symbols != null) fireEvent.change(within(form).getByRole("textbox", { name: /symbols/i }), { target: { value: values.symbols } });
  if (values.from != null) fireEvent.change(within(form).getByLabelText("From"), { target: { value: values.from } });
  if (values.to != null) fireEvent.change(within(form).getByLabelText("To"), { target: { value: values.to } });
};

it("New run opens the form, which hands over the start_run payload with the menu's strategies", async () => {
  const { form, onSubmit } = await openForm();
  fireEvent.change(within(form).getByRole("combobox", { name: "Strategy" }), { target: { value: "bracket_breakout" } });
  fill(form, { symbols: "infy", from: "2025-01-01", to: "2025-06-30" });
  fireEvent.click(within(form).getByRole("button", { name: "Start run" }));
  expect(onSubmit).toHaveBeenCalledWith({
    strategy_id: "bracket_breakout", symbols: ["INFY"], start: "2025-01-01", end: "2025-06-30", timeframe: "5m", proposer: "neighbour",
  });
});

it("refuses symbols that parse to nothing and an end before the start", async () => {
  const { form, onSubmit } = await openForm();
  fill(form, { symbols: " , ,", from: "2025-01-01", to: "2025-06-30" });
  fireEvent.click(within(form).getByRole("button", { name: "Start run" }));
  expect(within(form).getByRole("alert")).toHaveTextContent("Enter at least one symbol.");

  fill(form, { symbols: "TCS", from: "2025-06-30", to: "2025-01-01" });
  fireEvent.click(within(form).getByRole("button", { name: "Start run" }));
  expect(within(form).getByRole("alert")).toHaveTextContent("The end date must be on or after the start date.");
  expect(onSubmit).not.toHaveBeenCalled();

  fill(form, { to: "2025-06-30" });
  fireEvent.click(within(form).getByRole("button", { name: "Start run" }));
  expect(onSubmit).toHaveBeenCalledTimes(1);
  expect(within(form).queryByRole("alert")).toBeNull();
});
