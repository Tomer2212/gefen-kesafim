import axios from "axios";
import html2canvas from "html2canvas-pro";

// Automatic error reports to support (backend error_reports.py, decided 2026-12-31): a real
// failure the user hits — a screen crash, a request that failed for good (5xx / no answer, after
// main.jsx's retries), a code error in the browser, a check that failed — is sent with what
// support needs to act without asking the user: the last actions, the console, the screen, the
// browser. A business refusal (400/403/409 …) is never reported.
// Nothing here may throw into the app: every entry point swallows its own failure.

const CONSOLE_MAX = 100;
const ACTIONS_MAX = 30;
const REQUESTS_MAX = 20;
const USER_ACTION_WINDOW_MS = 10_000;     // a failure this soon after a click/keypress = the user saw it
const SAME_ERROR_EVERY_MS = 5 * 60_000;   // the same error is sent once per 5 minutes per tab
const POPUP_EVERY_MS = 10 * 60_000;
const POPUP_KEY = "gefen_error_popup_at";
const SCREENSHOT_TIMEOUT_MS = 6000;
const SCREENSHOT_SETTLE_MS = 800;
const SCREENSHOT_MAX_NODES = 15000;

const consoleBuf = [];
const actions = [];
const requests = [];
const lastSent = new Map();
const popupListeners = new Set();
let lastUserAction = 0;
let hasSession = false;
let installed = false;

// ---------------------------------------------------------------------------
// Small helpers
// ---------------------------------------------------------------------------

const SECRET_RE = [
  [/(Bearer\s+)[A-Za-z0-9._~+/=-]+/gi, "$1[הוסתר]"],
  [/eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}/g, "[הוסתר]"],
  [/((?:password|token|secret|api[-_]?key)["']?\s*[:=]\s*["']?)[^\s"'&,}]+/gi, "$1[הוסתר]"],
];

function redact(text) {
  let out = String(text ?? "");
  for (const [re, to] of SECRET_RE) out = out.replace(re, to);
  return out;
}

function clip(text, max) {
  const s = String(text ?? "");
  return s.length > max ? s.slice(0, max) + "…" : s;
}

function stringify(value) {
  if (value instanceof Error) return `${value.name}: ${value.message}${value.stack ? "\n" + value.stack.split("\n").slice(1, 4).join("\n") : ""}`;
  if (typeof value === "string") return value;
  try {
    const seen = new WeakSet();
    return JSON.stringify(value, (k, v) => {
      if (typeof v === "object" && v !== null) {
        if (seen.has(v)) return "[circular]";
        seen.add(v);
      }
      return v;
    });
  } catch {
    return String(value);
  }
}

function push(buf, item, max) {
  buf.push(item);
  if (buf.length > max) buf.splice(0, buf.length - max);
}

function elementText(el) {
  if (!el) return "";
  const label = el.getAttribute?.("aria-label") || el.getAttribute?.("title");
  const text = label || el.innerText || el.value || el.getAttribute?.("placeholder") || "";
  return clip(String(text).replace(/\s+/g, " ").trim(), 60);
}

function fieldLabel(el) {
  const label = el.labels?.[0]?.innerText || el.getAttribute?.("aria-label") || el.getAttribute?.("placeholder") || el.name || el.id;
  return clip(String(label || "שדה").replace(/\s+/g, " ").trim(), 50);
}

const ROUTE_LABELS = [
  [/^\/school\/new/, "הוספת בית ספר"],
  [/^\/school\//, "כרטיס בית ספר"],
  [/^\/client\//, "כרטיס מחוז/בעלות"],
  [/^\/admin/, "ניהול"],
  [/^\/profile/, "אזור אישי"],
  [/^\/super-admin/, "ניהול מערכת"],
  [/^\/notifications/, "התראות"],
  [/^\/school-directory/, "מאגר בתי ספר"],
  [/^\/guide/, "מדריך"],
  [/^\/contact/, "צור קשר"],
  [/^\/login/, "כניסה"],
  [/^\/$/, "דף הבית"],
];

export function routeLabel(loc = window.location) {
  const found = ROUTE_LABELS.find(([re]) => re.test(loc.pathname));
  const tab = new URLSearchParams(loc.search).get("tab");
  return `${found ? found[1] : loc.pathname}${tab ? ` → ${tab}` : ""}`;
}

const UUID_RE = /[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/i;

function schoolIdFromUrl() {
  const m = window.location.pathname.match(/^\/(?:school|client)\/([^/]+)/);
  return m && UUID_RE.test(m[1]) ? m[1] : null;
}

function apiPath(config) {
  try {
    const url = new URL(config?.url || "", config?.baseURL || window.location.origin);
    return url.pathname;
  } catch {
    return String(config?.url || "").split("?")[0];
  }
}

function browserInfo() {
  const ua = navigator.userAgent;
  const pick = (re, name) => { const m = ua.match(re); return m ? `${name} ${m[1]}` : null; };
  const browser = pick(/Edg\/([\d.]+)/, "Edge") || pick(/OPR\/([\d.]+)/, "Opera") || pick(/Firefox\/([\d.]+)/, "Firefox")
    || pick(/Chrome\/([\d.]+)/, "Chrome") || pick(/Version\/([\d.]+).*Safari/, "Safari") || ua.slice(0, 80);
  const os = /Windows NT 10/.test(ua) ? "Windows 10/11" : /Windows NT 6\.1/.test(ua) ? "Windows 7"
    : /Windows/.test(ua) ? "Windows" : /Android ([\d.]+)/.test(ua) ? `Android ${ua.match(/Android ([\d.]+)/)[1]}`
    : /iPhone|iPad/.test(ua) ? "iOS" : /Mac OS X/.test(ua) ? "macOS" : /Linux/.test(ua) ? "Linux" : "—";
  return { browser, os };
}

function openDialogs() {
  try {
    return [...document.querySelectorAll('[role="dialog"],[role="alertdialog"]')]
      .filter(d => !d.closest("[data-error-popup]"))
      .map(d => {
        const id = d.getAttribute("aria-labelledby");
        const title = (id && document.getElementById(id)?.innerText) || d.getAttribute("aria-label")
          || d.querySelector("h1,h2,h3")?.innerText || "חלון";
        return clip(title.replace(/\s+/g, " ").trim(), 60);
      })
      .slice(0, 5);
  } catch {
    return [];
  }
}

async function isStaleVersion() {
  if (import.meta.env.DEV) return false;
  try {
    const ctrl = new AbortController();
    const t = setTimeout(() => ctrl.abort(), 2000);
    const res = await fetch(`/version.json?t=${Date.now()}`, { cache: "no-store", signal: ctrl.signal });
    clearTimeout(t);
    const { version } = await res.json();
    return Boolean(version && version !== __APP_VERSION__);
  } catch {
    return null;
  }
}

async function buildContext(extra) {
  const { browser, os } = browserInfo();
  return {
    browser, os,
    screen: `${window.screen?.width}x${window.screen?.height}, חלון ${window.innerWidth}x${window.innerHeight}, זום ${Math.round((window.devicePixelRatio || 1) * 100)}%`,
    app_version: typeof __APP_VERSION__ !== "undefined" ? __APP_VERSION__ : null,
    stale_version: await isStaleVersion(),
    online: navigator.onLine,
    open_dialogs: openDialogs(),
    ...extra,
  };
}

function breadcrumbs() {
  return [...actions, ...requests].sort((a, b) => a.t - b.t).slice(-(ACTIONS_MAX + REQUESTS_MAX));
}

async function captureScreenshot() {
  try {
    // The failing request is reported before its caller has shown its error message — wait for
    // the screen the user actually sees.
    await new Promise((resolve) => setTimeout(resolve, SCREENSHOT_SETTLE_MS));
    // html2canvas clones the whole page on the main thread — on a very large screen that freezes
    // the tab for seconds, right after the user hit an error. The rest of the report still goes.
    if (document.getElementsByTagName("*").length > SCREENSHOT_MAX_NODES) return null;
    const shot = html2canvas(document.body, {
      x: window.scrollX, y: window.scrollY, width: window.innerWidth, height: window.innerHeight,
      scale: Math.min(1, 1440 / Math.max(1, window.innerWidth)), logging: false, useCORS: true,
      ignoreElements: (el) => el?.dataset?.errorPopup === "1",
    });
    const timeout = new Promise((resolve) => setTimeout(() => resolve(null), SCREENSHOT_TIMEOUT_MS));
    const canvas = await Promise.race([shot, timeout]);
    if (!canvas) return null;
    return await new Promise((resolve) => canvas.toBlob(resolve, "image/jpeg", 0.7));
  } catch {
    return null;
  }
}

function canShowPopup() {
  try {
    const last = Number(localStorage.getItem(POPUP_KEY) || 0);
    return Date.now() - last > POPUP_EVERY_MS;
  } catch {
    return true;
  }
}

export function markPopupShown() {
  try { localStorage.setItem(POPUP_KEY, String(Date.now())); } catch { /* private window */ }
}

// ---------------------------------------------------------------------------
// Sending
// ---------------------------------------------------------------------------

/** Sends one report. Resolves {report_id, show_popup} — or null when nothing was sent. */
async function send(report, { screenshot = false, popup = true } = {}) {
  try {
    if (!hasSession) return null;
    const key = [report.kind, report.http?.method, report.http?.path, report.http?.status, clip(report.message, 120)].join("|");
    if (!report.correlation_key) {
      const prev = lastSent.get(key);
      if (prev && Date.now() - prev < SAME_ERROR_EVERY_MS) return null;
    }
    lastSent.set(key, Date.now());
    const shot = screenshot && report.user_visible ? await captureScreenshot() : null;
    const payload = {
      ...report,
      message: clip(redact(report.message), 4000),
      stack: report.stack ? clip(redact(report.stack), 8000) : undefined,
      url: window.location.href.split("#")[0],
      route_label: routeLabel(),
      school_id: report.school_id || schoolIdFromUrl(),
      console: consoleBuf.slice(),
      breadcrumbs: breadcrumbs(),
      context: await buildContext(report.context || {}),
    };
    const form = new FormData();
    form.append("payload", JSON.stringify(payload));
    if (shot) form.append("screenshot", shot, "screenshot.jpg");
    const { data } = await axios.post("/support-errors/report", form, { _errorReport: true, timeout: 20000 });
    if (popup && data?.report_id && data.show_popup && report.user_visible && canShowPopup()) {
      markPopupShown();
      popupListeners.forEach(fn => { try { fn({ reportId: data.report_id, kind: report.kind }); } catch { /* listener */ } });
    }
    return data || null;
  } catch {
    return null;
  }
}

/** The popup host (App's ErrorReportPopupHost) listens here. Returns an unsubscribe function. */
export function onErrorPopup(fn) {
  popupListeners.add(fn);
  return () => popupListeners.delete(fn);
}

function userJustActed() {
  return Date.now() - lastUserAction < USER_ACTION_WINDOW_MS;
}

// ---------------------------------------------------------------------------
// Entry points
// ---------------------------------------------------------------------------

export function setReporterSession(active) {
  hasSession = Boolean(active);
}

/** axios request interceptor: stamps the start time. */
export function noteRequestStart(config) {
  try { config._startedAt = performance.now(); } catch { /* ignore */ }
  return config;
}

function noteRequest(config, status) {
  if (!config || config._errorReport) return;
  const ms = config._startedAt ? Math.round(performance.now() - config._startedAt) : null;
  push(requests, {
    t: Date.now(), type: "req",
    text: `${(config.method || "get").toUpperCase()} ${apiPath(config)} → ${status ?? "אין תשובה"}${ms != null ? ` (${ms}ms)` : ""}`,
  }, REQUESTS_MAX);
}

/** axios response interceptor, success side. */
export function noteResponse(res) {
  try { noteRequest(res?.config, res?.status); } catch { /* ignore */ }
  return res;
}

function requestBodySummary(config) {
  const data = config?.data;
  if (!data) return undefined;
  if (typeof FormData !== "undefined" && data instanceof FormData) {
    const parts = [];
    for (const [k, v] of data.entries()) parts.push(v instanceof File ? `${k}=קובץ "${v.name}" (${Math.round(v.size / 1024)}KB)` : `${k}=${clip(v, 200)}`);
    return clip(redact(parts.join(", ")), 2000);
  }
  return clip(redact(typeof data === "string" ? data : stringify(data)), 2000);
}

/** axios response interceptor, failure side — called only once main.jsx's retries are over. */
export function reportHttpFailure(err) {
  try {
    const config = err?.config;
    if (!config || config._errorReport || axios.isCancel?.(err)) return;
    const status = err.response?.status;
    noteRequest(config, status);
    if (status === 401) return;
    let kind;
    if (err.response) {
      if (status < 500) return;                       // a business answer, not a fault
      kind = "http";
    } else if (err.code === "ECONNABORTED") {
      kind = "timeout";
    } else {
      if (navigator.onLine === false) return;         // the user's own connection dropped
      kind = "network";
    }
    const visible = userJustActed();
    if (kind === "timeout" && !visible) return;       // a slow background poll
    const data = err.response?.data;
    const requestId = err.response?.headers?.["x-request-id"] || (data && typeof data === "object" ? data.request_id : null);
    let params;
    try { params = config.params ? clip(redact(stringify(config.params)), 500) : undefined; } catch { params = undefined; }
    err.__gefenReported = true;
    send({
      kind, user_visible: visible,
      correlation_key: requestId ? `req:${requestId}` : undefined,
      message: err.message,
      http: {
        method: (config.method || "get").toUpperCase(), path: apiPath(config), params, status,
        duration_ms: config._startedAt ? Math.round(performance.now() - config._startedAt) : undefined,
        detail: data ? clip(redact(typeof data === "string" ? data.slice(0, 300) : stringify(data.detail ?? data)), 1500) : undefined,
        request_body: requestBodySummary(config), request_id: requestId || undefined,
        surface: config.headers?.["X-Client-Surface"],
      },
    }, { screenshot: true });
  } catch { /* never */ }
}

/** RouteErrorScreen: the whole screen crashed. Resolves {report_id, show_popup} or null. */
export function reportCrash(error) {
  try {
    push(actions, { t: Date.now(), type: "error", text: `קריסת מסך: ${clip(error?.message || error, 120)}` }, ACTIONS_MAX);
    return send({
      kind: "crash", user_visible: true,
      message: error?.message || String(error?.statusText || error || "קריסת מסך"),
      stack: error?.stack, context: { shown_message: "משהו השתבש בטעינת העמוד" },
    }, { popup: false });
  } catch {
    return Promise.resolve(null);
  }
}

/** A check the user ran ended with a fault (or was cut off) — the server has its side too. */
export function reportCheckFailure({ runId, schoolId, interrupted, message }) {
  try {
    send({
      kind: interrupted ? "check_interrupted" : "check_failed", user_visible: true,
      correlation_key: runId ? `run:${runId}` : undefined, school_id: schoolId,
      message, context: { shown_message: message },
    }, { screenshot: true });
  } catch { /* never */ }
}

function isOurError(filename, stack) {
  const origin = window.location.origin;
  const text = `${filename || ""}\n${stack || ""}`;
  if (/(chrome|moz|safari)-extension:\/\//.test(text)) return false;
  if (filename && !filename.startsWith(origin)) return false;
  return !stack || stack.includes(origin) || !/https?:\/\//.test(stack);
}

function onWindowError(event) {
  try {
    const { message, filename, error } = event;
    if (!message || /ResizeObserver loop|^Script error\.?$/.test(message)) return;
    if (!isOurError(filename, error?.stack)) return;
    const visible = userJustActed();
    push(actions, { t: Date.now(), type: "error", text: clip(message, 120) }, ACTIONS_MAX);
    send({ kind: "js", user_visible: visible, message, stack: error?.stack }, { screenshot: true });
  } catch { /* never */ }
}

function onRejection(event) {
  try {
    const reason = event.reason;
    if (!reason || reason.isAxiosError || reason.__gefenReported || axios.isCancel?.(reason)) return;
    if (!(reason instanceof Error)) return;
    if (!isOurError(null, reason.stack)) return;
    const visible = userJustActed();
    push(actions, { t: Date.now(), type: "error", text: clip(reason.message, 120) }, ACTIONS_MAX);
    send({ kind: "js", user_visible: visible, message: `${reason.name}: ${reason.message}`, stack: reason.stack }, { screenshot: true });
  } catch { /* never */ }
}

function onClick(e) {
  lastUserAction = Date.now();
  try {
    const el = e.target?.closest?.('button,a,[role="button"],[role="tab"],[role="menuitem"],[role="option"],[role="switch"],summary,label,select,input[type="checkbox"],input[type="radio"]');
    if (!el || el.closest("[data-error-popup]")) return;
    const text = elementText(el);
    const href = el.tagName === "A" ? ` (${el.getAttribute("href") || ""})` : "";
    push(actions, { t: Date.now(), type: "click", text: `לחיצה על "${text || el.tagName.toLowerCase()}"${href}` }, ACTIONS_MAX);
  } catch { /* ignore */ }
}

let lastField = null;
function onFocusIn(e) {
  try {
    const el = e.target;
    if (!el || !/^(INPUT|TEXTAREA|SELECT)$/.test(el.tagName) && !el.isContentEditable) return;
    if (el.closest("[data-error-popup]") || el === lastField) return;
    if (["checkbox", "radio", "button", "submit"].includes(el.type)) return;
    lastField = el;
    push(actions, { t: Date.now(), type: "input", text: `שדה "${fieldLabel(el)}"` }, ACTIONS_MAX);
  } catch { /* ignore */ }
}

let lastUrl = "";
function noteNavigation() {
  try {
    const url = window.location.pathname + window.location.search;
    if (url === lastUrl) return;
    lastUrl = url;
    push(actions, { t: Date.now(), type: "nav", text: `מעבר אל ${routeLabel()} (${clip(url, 120)})` }, ACTIONS_MAX);
  } catch { /* ignore */ }
}

function wrapConsole() {
  for (const level of ["error", "warn", "info", "log"]) {
    const original = console[level];
    if (typeof original !== "function") continue;
    console[level] = (...args) => {
      try {
        push(consoleBuf, { t: Date.now(), level, text: clip(redact(args.map(stringify).join(" ")), 1000) }, CONSOLE_MAX);
      } catch { /* ignore */ }
      return original.apply(console, args);
    };
  }
}

/** Called once from main.jsx, before the app renders. */
export function installErrorReporter() {
  if (installed || typeof window === "undefined") return;
  installed = true;
  try {
    wrapConsole();
    window.addEventListener("error", onWindowError);
    window.addEventListener("unhandledrejection", onRejection);
    window.addEventListener("click", onClick, { capture: true, passive: true });
    window.addEventListener("keydown", () => { lastUserAction = Date.now(); }, { capture: true, passive: true });
    window.addEventListener("focusin", onFocusIn, { capture: true, passive: true });
    for (const fn of ["pushState", "replaceState"]) {
      const original = history[fn];
      history[fn] = function patched(...args) {
        const out = original.apply(this, args);
        noteNavigation();
        return out;
      };
    }
    window.addEventListener("popstate", noteNavigation);
    noteNavigation();
  } catch { /* never */ }
}

/** The user's description of the error (+ files) — the second email. */
export async function sendErrorNote(reportId, text, files) {
  const form = new FormData();
  form.append("text", text || "");
  for (const f of files || []) form.append("files", f, f.name);
  await axios.post(`/support-errors/${reportId}/note`, form, { _errorReport: true, timeout: 60000 });
}
