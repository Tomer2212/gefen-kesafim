// Cloudflare Turnstile ("אני לא רובוט") for the Supabase auth calls that accept a
// captchaToken: signInWithPassword and resetPasswordForEmail. Supabase verifies the token
// itself once "CAPTCHA protection" is enabled in its dashboard; until then it ignores it.
// No site key configured → every helper is a no-op and the auth calls behave as before.

export const TURNSTILE_SITE_KEY = (import.meta.env.VITE_TURNSTILE_SITE_KEY || "").trim();

const SCRIPT_URL = "https://challenges.cloudflare.com/turnstile/v0/api.js?render=explicit";
// Long enough for a user who is shown the checkbox to answer it.
const TOKEN_TIMEOUT_MS = 120000;

let scriptPromise = null;

export function loadTurnstile() {
  if (!TURNSTILE_SITE_KEY) return Promise.resolve(null);
  if (window.turnstile) return Promise.resolve(window.turnstile);
  if (scriptPromise) return scriptPromise;
  scriptPromise = new Promise((resolve, reject) => {
    const script = document.createElement("script");
    script.src = SCRIPT_URL;
    script.async = true;
    script.onload = () => (window.turnstile ? resolve(window.turnstile) : reject(new Error("captcha_unavailable")));
    script.onerror = () => {
      scriptPromise = null; // allow a retry on the next attempt
      script.remove();
      reject(new Error("captcha_unavailable"));
    };
    document.head.appendChild(script);
  });
  return scriptPromise;
}

// Renders a widget inside `container` (shown only if Cloudflare needs the user to click),
// resolves with a fresh single-use token, then removes the widget. Resolves undefined when
// no site key is configured.
export async function getCaptchaToken(container) {
  if (!TURNSTILE_SITE_KEY) return undefined;
  const turnstile = await loadTurnstile();
  if (!container) throw new Error("captcha_unavailable");
  return new Promise((resolve, reject) => {
    let widgetId = null;
    let settled = false;
    const finish = (fn, value) => {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      try { if (widgetId !== null) turnstile.remove(widgetId); } catch { /* already gone */ }
      fn(value);
    };
    const timer = setTimeout(() => finish(reject, new Error("captcha_timeout")), TOKEN_TIMEOUT_MS);
    try {
      widgetId = turnstile.render(container, {
        sitekey: TURNSTILE_SITE_KEY,
        language: "he",
        appearance: "interaction-only",
        callback: (token) => finish(resolve, token),
        "error-callback": () => finish(reject, new Error("captcha_failed")),
        "expired-callback": () => finish(reject, new Error("captcha_failed")),
        "timeout-callback": () => finish(reject, new Error("captcha_timeout")),
      });
    } catch {
      finish(reject, new Error("captcha_unavailable"));
    }
  });
}

// Supabase answers a missing/invalid token with a message mentioning "captcha".
export function isCaptchaError(err) {
  return /captcha/i.test(err?.message || "");
}

export const CAPTCHA_ERROR_MESSAGE =
  "בדיקת האבטחה (\"אני לא רובוט\") לא הצליחה. רענן את הדף ונסה שוב.";
