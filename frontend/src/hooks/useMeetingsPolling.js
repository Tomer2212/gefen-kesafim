import { usePolling } from "./usePolling";

const POLL_INTERVAL_MS = 20000;

/**
 * Periodically re-runs refetchFn while enabled — paused while the tab is hidden and slowed down
 * while nobody uses the screen, re-fetched at once on return (see usePolling.js).
 */
export function useMeetingsPolling(refetchFn, enabled, deps = []) {
  usePolling(refetchFn, POLL_INTERVAL_MS, enabled, deps);
}
