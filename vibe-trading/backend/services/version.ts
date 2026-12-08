import fs from "node:fs";

/** Single source for the BFF version string: vibe-trading/package.json. */
export const APP_VERSION: string = (() => {
  try {
    const pkg = JSON.parse(
      fs.readFileSync(new URL("../../package.json", import.meta.url), "utf-8"),
    ) as { version?: unknown };
    return typeof pkg.version === "string" && pkg.version ? pkg.version : "unknown";
  } catch {
    return "unknown";
  }
})();
