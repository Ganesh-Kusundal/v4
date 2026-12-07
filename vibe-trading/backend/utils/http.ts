import type { NextFunction, Request, Response } from "express";

/**
 * Returns true when a request looks like a browser top-level HTML navigation
 * so shared SPA paths (such as /runs/:id or /correlation) pass through to Vite/index.html.
 */
export function isHtmlNav(req: Request): boolean {
  const accept = req.headers.accept ?? "";
  return accept.includes("text/html") && !accept.includes("application/json");
}

/**
 * Wraps async Express 4 route handlers so rejected promises are forwarded to next(err).
 */
export function asyncHandler(
  fn: (req: Request, res: Response, next: NextFunction) => Promise<unknown>,
) {
  return (req: Request, res: Response, next: NextFunction) => {
    void fn(req, res, next).catch(next);
  };
}
