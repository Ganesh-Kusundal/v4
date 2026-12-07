import { AlertTriangle, Home, RefreshCw } from "lucide-react";
import { isRouteErrorResponse, Link, useRouteError } from "react-router";

function isDynamicImportError(error: unknown): boolean {
  const message =
    error instanceof Error
      ? error.message
      : typeof error === "string"
        ? error
        : "";
  return /failed to fetch dynamically imported module|importing a module script failed|error loading dynamically imported module|chunkloaderror/i.test(
    message,
  );
}

export function RouteErrorBoundary() {
  const error = useRouteError();
  const isChunkError = isDynamicImportError(error);

  let title = "Something went wrong";
  let description =
    "An unexpected error occurred while rendering this view. Reloading the page usually restores the workspace.";

  if (isRouteErrorResponse(error)) {
    title = error.status === 404 ? "Page not found" : `Request error (${error.status})`;
    description =
      error.status === 404
        ? "The route you requested does not exist in this workspace."
        : error.statusText || description;
  } else if (isChunkError) {
    title = "Updated module needs a quick reload";
    description =
      "A page module changed while your session was open. Reload to load the latest version of this view.";
  } else if (error instanceof Error && error.message) {
    description = error.message;
  }

  return (
    <div className="flex min-h-[60vh] items-center justify-center px-4 py-12">
      <div className="w-full max-w-md rounded-xl border border-border/80 bg-card p-6 shadow-sm">
        <div className="flex items-start gap-3">
          <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg border border-warning/30 bg-warning/10 text-warning">
            <AlertTriangle className="h-4 w-4" aria-hidden="true" />
          </div>
          <div className="min-w-0 space-y-1">
            <h1 className="text-base font-semibold tracking-tight text-foreground">{title}</h1>
            <p className="text-xs leading-relaxed text-muted-foreground">{description}</p>
          </div>
        </div>

        <div className="mt-5 flex flex-wrap items-center gap-2">
          <button
            type="button"
            onClick={() => window.location.reload()}
            className="inline-flex items-center gap-1.5 rounded-md bg-primary px-3 py-1.5 text-xs font-medium text-primary-foreground transition-opacity hover:opacity-90 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/40"
          >
            <RefreshCw className="h-3.5 w-3.5" aria-hidden="true" />
            <span>Reload Page</span>
          </button>
          <Link
            to="/"
            className="inline-flex items-center gap-1.5 rounded-md border border-border bg-background px-3 py-1.5 text-xs font-medium text-foreground transition-colors hover:bg-muted focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/40"
          >
            <Home className="h-3.5 w-3.5" aria-hidden="true" />
            <span>Market Overview</span>
          </Link>
        </div>
      </div>
    </div>
  );
}
