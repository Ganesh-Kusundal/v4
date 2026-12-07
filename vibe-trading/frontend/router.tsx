import { Suspense, lazy, type ComponentType } from "react";
import { createBrowserRouter, useLocation } from "react-router";
import { RouteErrorBoundary } from "@/components/common/RouteErrorBoundary";
import { Layout } from "@/components/layout/Layout";
import { isExperimentalTabsEnabled } from "@/components/layout/navigation";

const CHUNK_RELOAD_KEY = "vt-chunk-reload-path";

function isDynamicImportFailure(err: unknown): boolean {
  const msg = err instanceof Error ? err.message : String(err ?? "");
  return /failed to fetch dynamically imported module|importing a module script failed|error loading dynamically imported module|chunkloaderror/i.test(
    msg,
  );
}

/**
 * Wraps React.lazy with an automatic retry and single guarded reload when a
 * stale Vite dev/build chunk URL fails to fetch after a server restart or deploy.
 */
function lazyWithRetry<T extends ComponentType>(
  importer: () => Promise<{ default: T }>,
) {
  return lazy(async () => {
    try {
      const mod = await importer();
      try {
        window.sessionStorage.removeItem(CHUNK_RELOAD_KEY);
      } catch {
        // Ignore storage errors in restricted iframes.
      }
      return mod;
    } catch (firstErr) {
      if (!isDynamicImportFailure(firstErr)) {
        throw firstErr;
      }

      await new Promise((resolve) => window.setTimeout(resolve, 250));

      try {
        const mod = await importer();
        try {
          window.sessionStorage.removeItem(CHUNK_RELOAD_KEY);
        } catch {
          // Ignore storage errors in restricted iframes.
        }
        return mod;
      } catch (secondErr) {
        if (isDynamicImportFailure(secondErr)) {
          try {
            const currentPath = window.location.pathname;
            if (window.sessionStorage.getItem(CHUNK_RELOAD_KEY) !== currentPath) {
              window.sessionStorage.setItem(CHUNK_RELOAD_KEY, currentPath);
              window.location.reload();
              return new Promise<never>(() => {});
            }
          } catch {
            // Fall through to RouteErrorBoundary when sessionStorage is unavailable.
          }
        }
        throw secondErr;
      }
    }
  });
}

const Dashboard = lazyWithRetry(() =>
  import("@/pages/Dashboard").then((m) => ({ default: m.Dashboard })),
);
const BacktestingLab = lazyWithRetry(() =>
  import("@/pages/BacktestingLab").then((m) => ({ default: m.BacktestingLab })),
);
const IntradayEdge = lazyWithRetry(() =>
  import("@/pages/IntradayEdge").then((m) => ({ default: m.IntradayEdge })),
);
const Home = lazyWithRetry(() => import("@/pages/Home").then((m) => ({ default: m.Home })));
const Agent = lazyWithRetry(() => import("@/pages/Agent").then((m) => ({ default: m.Agent })));
const RunDetail = lazyWithRetry(() =>
  import("@/pages/RunDetail").then((m) => ({ default: m.RunDetail })),
);
const Compare = lazyWithRetry(() =>
  import("@/pages/Compare").then((m) => ({ default: m.Compare })),
);
const HistoryStorage = lazyWithRetry(() =>
  import("@/components/settings/HistoryStorageSettings").then((m) => ({
    default: m.HistoryStorageSettings,
  })),
);
const Settings = lazyWithRetry(() =>
  import("@/pages/Settings").then((m) => ({ default: m.Settings })),
);
const Runtime = lazyWithRetry(() =>
  import("@/pages/Runtime").then((m) => ({ default: m.Runtime })),
);
const Scheduled = lazyWithRetry(() =>
  import("@/pages/Scheduled").then((m) => ({ default: m.Scheduled })),
);
const Reports = lazyWithRetry(() =>
  import("@/pages/Reports").then((m) => ({ default: m.Reports })),
);
const ResearchArtifacts = lazyWithRetry(() =>
  import("@/pages/ResearchArtifacts").then((m) => ({ default: m.ResearchArtifacts })),
);
const ResearchLab = lazyWithRetry(() =>
  import("@/pages/ResearchLab").then((m) => ({ default: m.ResearchLab })),
);
const PaperTrading = lazyWithRetry(() =>
  import("@/pages/PaperTrading").then((m) => ({ default: m.PaperTrading })),
);
const Portfolio = lazyWithRetry(() =>
  import("@/pages/Portfolio").then((m) => ({ default: m.Portfolio })),
);
const Correlation = lazyWithRetry(() =>
  import("@/pages/Correlation").then((m) => ({ default: m.Correlation })),
);
const AlphaZoo = lazyWithRetry(() =>
  import("@/pages/AlphaZoo").then((m) => ({ default: m.AlphaZoo })),
);
const OptionsLab = lazyWithRetry(() =>
  import("@/pages/OptionsLab").then((m) => ({ default: m.OptionsLab })),
);
const PixelOffice = lazyWithRetry(() =>
  import("@/pages/PixelOffice").then((m) => ({ default: m.PixelOffice })),
);

function ExperimentalGate({ Component, name }: { Component: ComponentType; name: string }) {
  const { search } = useLocation();
  if (!isExperimentalTabsEnabled(search)) {
    return (
      <div className="mx-auto max-w-xl p-8 text-sm">
        <div className="rounded-lg border border-border bg-card p-6 space-y-2">
          <h1 className="text-base font-semibold">{name} is disabled by default</h1>
          <p className="text-muted-foreground">
            This experimental surface is quarantined. Pass <code>?experimental=1</code> in the URL or set{" "}
            <code>VITE_ENABLE_EXPERIMENTAL_TABS=true</code> to enable it.
          </p>
        </div>
      </div>
    );
  }
  return <Component />;
}

function PageLoader() {
  return (
    <div className="flex h-[60vh] items-center justify-center text-muted-foreground">
      Loading…
    </div>
  );
}

function wrap(Component: ComponentType) {
  return (
    <Suspense fallback={<PageLoader />}>
      <Component />
    </Suspense>
  );
}

export const router = createBrowserRouter([
  {
    element: <Layout />,
    errorElement: <RouteErrorBoundary />,
    children: [
      {
        errorElement: <RouteErrorBoundary />,
        children: [
          { path: "/", element: wrap(Dashboard) },
          { path: "/dashboard", element: wrap(Dashboard) },
          { path: "/about", element: wrap(Home) },
          { path: "/agent", element: wrap(Agent) },
          { path: "/pixel-office", element: <Suspense fallback={<PageLoader />}><ExperimentalGate Component={PixelOffice} name="Pixel Office" /></Suspense> },
          { path: "/runtime", element: wrap(Runtime) },
          { path: "/scheduled", element: wrap(Scheduled) },
          { path: "/reports", element: wrap(Reports) },
          { path: "/research-artifacts", element: wrap(ResearchArtifacts) },
          { path: "/research-lab", element: wrap(ResearchLab) },
          { path: "/backtesting-lab", element: wrap(BacktestingLab) },
          { path: "/intraday-edge", element: wrap(IntradayEdge) },
          { path: "/paper-trading", element: wrap(PaperTrading) },
          { path: "/portfolio", element: wrap(Portfolio) },
          { path: "/settings", element: wrap(Settings) },
          { path: "/history-storage", element: wrap(HistoryStorage) },
          { path: "/runs/:runId", element: wrap(RunDetail) },
          { path: "/compare", element: wrap(Compare) },
          { path: "/correlation", element: wrap(Correlation) },
          { path: "/options", element: wrap(OptionsLab) },
          { path: "/alpha-zoo", element: wrap(AlphaZoo) },
          { path: "/alpha-zoo/bench", element: wrap(AlphaZoo) },
          { path: "/alpha-zoo/compare", element: wrap(AlphaZoo) },
          { path: "/alpha-zoo/:alphaId", element: wrap(AlphaZoo) },
        ],
      },
    ],
  },
]);
