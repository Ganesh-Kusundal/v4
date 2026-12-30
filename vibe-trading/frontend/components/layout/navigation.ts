import { Activity, BarChart3, BookOpen, Bot, CandlestickChart, FileText, FlaskConical, Layers, LayoutDashboard, PanelsTopLeft, Settings, SlidersHorizontal, Target, WalletCards, type LucideIcon } from "lucide-react";

export type NavigationItemId =
  | "workspace"
  | "dashboard"
  | "agent"
  | "reports"
  | "researchArtifacts"
  | "portfolio"
  | "intradayEdge"
  | "backtestingLab"
  | "tickLab"
  | "momentum"
  | "orderFlow"
  | "optionsLab"
  | "correlation"
  | "runtime"
  | "settings";

export interface NavigationItemDef {
  id: NavigationItemId;
  to: string;
  icon: LucideIcon;
  experimental?: boolean;
}

export interface NavigationGroupDef {
  id: "research" | "analysis" | "automation";
  items: readonly NavigationItemDef[];
}

export const NAVIGATION_GROUPS: readonly NavigationGroupDef[] = [
  {
    id: "research",
    items: [
      { id: "workspace", to: "/workspace", icon: PanelsTopLeft },
      { id: "dashboard", to: "/", icon: LayoutDashboard },
      { id: "agent", to: "/agent", icon: Bot },
      { id: "reports", to: "/reports", icon: FileText },
      { id: "researchArtifacts", to: "/research-artifacts", icon: BookOpen },
      { id: "portfolio", to: "/portfolio", icon: WalletCards },
    ],
  },
  {
    id: "analysis",
    items: [
      { id: "intradayEdge", to: "/intraday-edge", icon: Target },
      { id: "backtestingLab", to: "/backtesting-lab", icon: SlidersHorizontal },
      { id: "tickLab", to: "/tick-lab", icon: FlaskConical },
      { id: "momentum", to: "/momentum", icon: Activity },
      { id: "orderFlow", to: "/order-flow", icon: Layers },
      { id: "optionsLab", to: "/options", icon: CandlestickChart },
      { id: "correlation", to: "/correlation", icon: BarChart3 },
    ],
  },
  {
    id: "automation",
    items: [
      { id: "runtime", to: "/runtime", icon: Activity },
      { id: "settings", to: "/settings", icon: Settings },
    ],
  },
];

export type NavigationItem = NavigationItemDef;

export function isExperimentalTabsEnabled(search?: string): boolean {
  if (import.meta.env?.VITE_ENABLE_EXPERIMENTAL_TABS === "true") return true;
  const qs = search ?? (typeof window !== "undefined" ? window.location.search : "");
  return new URLSearchParams(qs).get("experimental") === "1";
}

export function getVisibleNavigationGroups(experimentalEnabled = isExperimentalTabsEnabled()): NavigationGroupDef[] {
  return NAVIGATION_GROUPS.map((group) => ({
    id: group.id,
    items: experimentalEnabled ? group.items : group.items.filter((item) => !item.experimental),
  })).filter((group) => group.items.length > 0);
}

export function isNavigationActive(to: string, pathname: string): boolean {
  return to === "/" ? pathname === "/" || pathname === "/dashboard"
    : pathname === to || pathname.startsWith(`${to}/`);
}
