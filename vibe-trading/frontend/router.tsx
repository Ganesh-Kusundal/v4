import { Suspense, lazy, type ComponentType } from "react";
import { createBrowserRouter } from "react-router";
import { RouteErrorBoundary } from "@/components/common/RouteErrorBoundary";
import { Layout } from "@/components/layout/Layout";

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
const Settings = lazyWithRetry(() =>
  import("@/pages/Settings").then((m) => ({ default: m.Settings })),
);
const Runtime = lazyWithRetry(() =>
  import("@/pages/Runtime").then((m) => ({ default: m.Runtime })),
);
const Reports = lazyWithRetry(() =>
  import("@/pages/Reports").then((m) => ({ default: m.Reports })),
);
const ResearchArtifacts = lazyWithRetry(() =>
  import("@/pages/ResearchArtifacts").then((m) => ({ default: m.ResearchArtifacts })),
);
const Portfolio = lazyWithRetry(() =>
  import("@/pages/Portfolio").then((m) => ({ default: m.Portfolio })),
);
const Correlation = lazyWithRetry(() =>
  import("@/pages/Correlation").then((m) => ({ default: m.Correlation })),
);
const OptionsLab = lazyWithRetry(() =>
  import("@/pages/OptionsLab").then((m) => ({ default: m.OptionsLab })),
);

const TickLab = lazyWithRetry(() =>
  import("@/pages/TickLab").then((m) => ({ default: m.TickLab })),
);

const Momentum = lazyWithRetry(() =>
  import("@/pages/Momentum").then((m) => ({ default: m.Momentum })),
);

/** Order Flow is a separate app (public/orderflow); the menu entry leaves this one. */
function OrderFlowRedirect() {
  window.location.replace("/orderflow/index.html");
  return null;
}

const Workspace = lazyWithRetry(() =>
  import("@/pages/Workspace").then((m) => ({ default: m.Workspace })),
);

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
          { path: "/workspace", element: wrap(Workspace) },
          { path: "/about", element: wrap(Home) },
          { path: "/agent", element: wrap(Agent) },
          { path: "/runtime", element: wrap(Runtime) },
          { path: "/reports", element: wrap(Reports) },
          { path: "/research-artifacts", element: wrap(ResearchArtifacts) },
          { path: "/backtesting-lab", element: wrap(BacktestingLab) },
          { path: "/tick-lab", element: wrap(TickLab) },
          { path: "/momentum", element: wrap(Momentum) },
          { path: "/order-flow", element: <OrderFlowRedirect /> },
          { path: "/intraday-edge", element: wrap(IntradayEdge) },
          { path: "/portfolio", element: wrap(Portfolio) },
          { path: "/settings", element: wrap(Settings) },
          { path: "/runs/:runId", element: wrap(RunDetail) },
          { path: "/compare", element: wrap(Compare) },
          { path: "/correlation", element: wrap(Correlation) },
          { path: "/options", element: wrap(OptionsLab) },
        ],
      },
    ],
  },
]);
