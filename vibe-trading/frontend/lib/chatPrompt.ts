// Match the interactive request schema in sessions_routes.py.
export const MAX_MESSAGE_CHARS = 100_000;

/** Python validates Unicode code points; JS string.length counts UTF-16 units. */
export function promptExceedsLimit(prompt: string, limit: number): boolean {
  let count = 0;
  for (const _character of prompt) {
    if (++count > limit) return true;
  }
  return false;
}
