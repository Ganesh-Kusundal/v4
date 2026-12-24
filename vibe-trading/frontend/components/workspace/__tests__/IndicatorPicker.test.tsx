import { fireEvent, render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import type { IndicatorCatalogueEntry } from "@/lib/api";
import { IndicatorPicker } from "../IndicatorPicker";

const catalogue = [
  { id: "vwap", name: "VWAP", placement: "overlay" },
  { id: "rsi", name: "RSI", placement: "pane" },
] as IndicatorCatalogueEntry[];

it("finds an indicator by name, adds it by its catalogue id and removes one by its instance", () => {
  const onAdd = vi.fn();
  const onRemove = vi.fn();
  render(
    <IndicatorPicker catalogue={catalogue} active={[{ instanceId: "a1", name: "VWAP" }]} onAdd={onAdd} onRemove={onRemove} />,
  );
  const search = screen.getByRole("searchbox", { name: "Add an indicator" });
  expect(search).toHaveFocus();

  fireEvent.change(search, { target: { value: " rs" } });
  expect(screen.queryByRole("button", { name: "VWAP" })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "RSI" }));
  expect(onAdd).toHaveBeenCalledExactlyOnceWith("rsi");

  fireEvent.click(screen.getByRole("button", { name: "Remove VWAP" }));
  expect(onRemove).toHaveBeenCalledExactlyOnceWith("a1");
  // The pressed button is about to go: focus must not fall out of the picker with it.
  expect(search).toHaveFocus();
});

it("says so when nothing matches the search", () => {
  render(<IndicatorPicker catalogue={catalogue} active={[]} onAdd={vi.fn()} onRemove={vi.fn()} />);
  expect(screen.queryByRole("status")).toBeNull();
  fireEvent.change(screen.getByRole("searchbox"), { target: { value: "zzz" } });
  expect(screen.getByRole("status")).toHaveTextContent("No indicator found");
});
