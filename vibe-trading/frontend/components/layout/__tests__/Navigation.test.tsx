import { fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import i18n from "@/i18n";
import { SidebarNavigation } from "../SidebarNavigation";
import { PageHelp } from "../PageHelp";

beforeAll(async () => { await i18n.changeLanguage("en"); });

function renderNavigation(path = "/", collapsed = false) {
  return render(<MemoryRouter initialEntries={[path]}><SidebarNavigation collapsed={collapsed} /><PageHelp /></MemoryRouter>);
}

it("keeps core features directly reachable and hides experimental tabs by default", () => {
  renderNavigation();
  expect(within(screen.getByRole("region", { name: "Everyday research" })).getAllByRole("link").map((link) => link.getAttribute("href")))
    .toEqual(["/workspace", "/", "/agent", "/reports", "/research-artifacts", "/portfolio"]);
  expect(within(screen.getByRole("region", { name: "Specialized analysis" })).getAllByRole("link").map((link) => link.getAttribute("href")))
    .toEqual(["/intraday-edge", "/backtesting-lab", "/tick-lab", "/momentum", "/order-flow", "/options", "/correlation"]);
  expect(within(screen.getByRole("region", { name: "Automation & setup" })).getAllByRole("link").map((link) => link.getAttribute("href")))
    .toEqual(["/runtime", "/settings"]);
  expect(screen.getByRole("link", { name: "Market Overview" })).toHaveAttribute("aria-current", "page");
});

it("retains labels and help in a compact sidebar", () => {
  renderNavigation("/options", true);
  const link = screen.getByRole("link", { name: "Options analysis" });
  expect(link).toHaveAttribute("aria-current", "page");
  expect(screen.getByRole("navigation").querySelectorAll('[aria-current="page"]')).toHaveLength(1);
});

it("explains the backtest prerequisite and the separate location of chat-generated documents", () => {
  renderNavigation("/reports");
  fireEvent.click(screen.getByText("How to use Backtest reports"));
  expect(screen.getByText(/Download PDFs and other chat-generated documents/)).toBeVisible();
  expect(screen.getByRole("link", { name: "Start with the research assistant" })).toHaveAttribute("href", "/agent");
});

it("resets page help on navigation", () => {
  renderNavigation("/reports");
  fireEvent.click(screen.getByText("How to use Backtest reports"));
  fireEvent.click(screen.getByRole("link", { name: "Trading status" }));
  expect(screen.queryByText("How to use Backtest reports")).not.toBeInTheDocument();
});

it("opens a labeled feature menu in compact mode and returns focus on Escape", () => {
  renderNavigation("/", true);
  const trigger = screen.getByRole("button", { name: "Browse features" });
  fireEvent.click(trigger);
  const menu = screen.getByRole("navigation", { name: "Browse features" });
  expect(within(menu).getByText("Options analysis")).toBeVisible();
  expect(within(menu).getByText("Trading status")).toBeVisible();
  expect(within(menu).getAllByRole("link")).toHaveLength(15);
  fireEvent.keyDown(document, { key: "Escape" });
  expect(screen.queryByRole("navigation", { name: "Browse features" })).not.toBeInTheDocument();
  expect(trigger).toHaveFocus();
});

it("closes the feature menu after selecting a destination", () => {
  renderNavigation("/", true);
  fireEvent.click(screen.getByRole("button", { name: "Browse features" }));
  const menu = screen.getByRole("navigation", { name: "Browse features" });
  fireEvent.click(within(menu).getByRole("link", { name: "Backtest reports" }));
  expect(screen.queryByRole("navigation", { name: "Browse features" })).not.toBeInTheDocument();
  expect(screen.getByText("How to use Backtest reports")).toBeInTheDocument();
});

it("opens the workspace from the menu, with no page help", () => {
  renderNavigation("/workspace");
  expect(screen.getByRole("link", { name: "Workspace" })).toHaveAttribute("aria-current", "page");
  expect(screen.queryByText(/How to use/)).not.toBeInTheDocument();
});
