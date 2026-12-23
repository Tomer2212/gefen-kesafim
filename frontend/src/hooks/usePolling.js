import { useEffect, useRef } from "react";

// Shared rule for every screen that re-asks the server on a timer (2026-12-23 — tabs left open at
// night and on weekends were most of the requests, ~13K/hour with nobody working):
//  - a hidden tab asks nothing; coming back asks at once (when a tick is due);
//  - a visible tab with no mouse/keyboard/touch for IDLE_AFTER_MS asks only every idleMs
//    (default IDLE_INTERVAL_MS); the first movement asks at once and the normal pace returns.
// The app shows no desktop notifications, so a popup polled into a hidden tab is never seen
// before the user returns to it anyway.

export const IDLE_AFTER_MS = 30 * 60 * 1000;
export const IDLE_INTERVAL_MS = 5 * 60 * 1000;
const ACTIVITY_EVENTS = ["mousemove", "mousedown", "keydown", "wheel", "touchstart", "pointerdown"];

let lastActivity = Date.now();
let listening = false;
const wakeListeners = new Set();

function isIdle() {
  return Date.now() - lastActivity > IDLE_AFTER_MS;
}

function onActivity() {
  const wasIdle = isIdle();
  lastActivity = Date.now();
  if (wasIdle) wakeListeners.forEach(fn => fn());
}

function ensureActivityListeners() {
  if (listening || typeof window === "undefined") return;
  listening = true;
  for (const ev of ACTIVITY_EVENTS) window.addEventListener(ev, onActivity, { passive: true, capture: true });
}

/**
 * Runs fn every intervalMs under the rule above; returns a stop function. Does not run fn
 * right away — callers load once themselves, as before.
 */
export function startPolling(fn, intervalMs, { idleMs = IDLE_INTERVAL_MS } = {}) {
  ensureActivityListeners();
  let timer = null;
  let lastRun = Date.now();
  let stopped = false;

  const run = () => {
    lastRun = Date.now();
    fn();
  };
  const schedule = () => {
    clearTimeout(timer);
    timer = null;
    if (stopped || document.visibilityState !== "visible") return;
    const delay = isIdle() ? Math.max(intervalMs, idleMs) : intervalMs;
    timer = setTimeout(() => { run(); schedule(); }, delay);
  };
  const resume = () => {
    // After the tab's other visibilitychange handlers (Sidebar refreshes the session first).
    setTimeout(() => {
      if (stopped) return;
      if (document.visibilityState === "visible" && Date.now() - lastRun >= intervalMs) run();
      schedule();
    }, 0);
  };

  document.addEventListener("visibilitychange", resume);
  wakeListeners.add(resume);
  schedule();
  return () => {
    stopped = true;
    clearTimeout(timer);
    document.removeEventListener("visibilitychange", resume);
    wakeListeners.delete(resume);
  };
}

/** Hook form of startPolling: polls while `enabled`, restarting when deps change. */
export function usePolling(fn, intervalMs, enabled = true, deps = [], options) {
  const saved = useRef(fn);
  saved.current = fn;
  useEffect(() => {
    if (!enabled) return undefined;
    return startPolling(() => saved.current(), intervalMs, options);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [enabled, intervalMs, ...deps]);
}
