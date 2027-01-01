import { useEffect, useRef, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { initialUrlHash, supabase } from "../lib/supabase";
import { getCaptchaToken, isCaptchaError, CAPTCHA_ERROR_MESSAGE } from "../lib/turnstile";
import axios from "axios";
import logoImg from "../assets/logo.png";

// An expired / already-used link: the person asks for a new one right here (Supabase's own
// recovery email, Turnstile-protected and rate-limited by Supabase) instead of being stuck.
// The answer never says whether the address is registered.
function ExpiredLinkScreen() {
  const captchaRef = useRef(null);
  const [resendEmail, setResendEmail] = useState("");
  const [sending, setSending] = useState(false);
  const [sent, setSent] = useState(false);
  const [resendError, setResendError] = useState("");

  async function requestNewLink(e) {
    e.preventDefault();
    setResendError("");
    setSending(true);
    try {
      let captchaToken;
      try {
        captchaToken = await getCaptchaToken(captchaRef.current);
      } catch {
        setResendError(CAPTCHA_ERROR_MESSAGE);
        return;
      }
      const { error: resetErr } = await supabase.auth.resetPasswordForEmail(resendEmail.trim(), {
        redirectTo: window.location.origin + "/set-password",
        captchaToken,
      });
      if (resetErr) {
        setResendError(isCaptchaError(resetErr) ? CAPTCHA_ERROR_MESSAGE : "לא הצלחנו לשלוח כרגע. נסה שוב בעוד כמה דקות.");
        return;
      }
      setSent(true);
    } catch {
      setResendError("לא הצלחנו לשלוח כרגע. נסה שוב בעוד כמה דקות.");
    } finally {
      setSending(false);
    }
  }

  return (
    <div className="bg-scene min-h-screen flex items-center justify-center p-4" dir="rtl">
      <div className="glass-card rounded-3xl px-8 py-10 w-full max-w-sm text-center">
        <div
          className="w-14 h-14 rounded-2xl flex items-center justify-center mx-auto mb-6"
          style={{ background: "rgba(239,68,68,0.1)" }}
        >
          <svg aria-hidden="true" width="28" height="28" viewBox="0 0 24 24" fill="none"
            stroke="#ef4444" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
            <circle cx="12" cy="12" r="10"/>
            <line x1="12" y1="8" x2="12" y2="12"/>
            <line x1="12" y1="16" x2="12.01" y2="16"/>
          </svg>
        </div>
        <h1 className="text-xl font-bold text-slate-800 mb-2">הקישור כבר לא בתוקף</h1>
        {sent ? (
          <p role="status" className="text-sm text-slate-600 leading-relaxed">
            אם הכתובת רשומה במערכת, נשלח אליה עכשיו מייל עם קישור חדש.<br />
            לא הגיע תוך כמה דקות? כדאי לבדוק גם בתיקיית הספאם.
          </p>
        ) : (
          <>
            <p className="text-sm text-slate-500 leading-relaxed mb-6">
              הקישור פג תוקף (הוא תקף ל-24 שעות) או שכבר נעשה בו שימוש.<br />
              אפשר לקבל קישור חדש למייל:
            </p>
            <form onSubmit={requestNewLink} className="flex flex-col gap-3 text-right">
              <label htmlFor="resend-link-email" className="text-xs text-slate-500" style={{ fontWeight: 600 }}>
                כתובת המייל שלך
              </label>
              <input
                id="resend-link-email"
                className="input-field"
                type="email"
                dir="ltr"
                required
                value={resendEmail}
                onChange={e => setResendEmail(e.target.value)}
              />
              <div ref={captchaRef} />
              {resendError && <p role="alert" className="text-red-600 text-sm">{resendError}</p>}
              <button type="submit" disabled={sending} className="btn-blue py-2.5 text-sm">
                {sending ? "שולח..." : "שלחו לי קישור חדש"}
              </button>
            </form>
          </>
        )}
        <p className="text-xs text-slate-400 mt-6">
          כבר בחרת סיסמה? <Link to="/login" className="text-blue-600 underline">לכניסה למערכת</Link>
        </p>
      </div>
    </div>
  );
}

// Links we send (backend/invite_emails.py) carry ?token_hash=…&type=invite|recovery: the form is
// shown at once and the one-time token is spent only when "אישור" is pressed — an email scanner
// that opens the link first can't burn it. Older links (#access_token…) still work below.
const TOKEN_TYPES = new Set(["invite", "recovery"]);

export default function SetPasswordPage() {
  const navigate = useNavigate();
  const [tokenLink] = useState(() => {
    const q = new URLSearchParams(window.location.search);
    const token_hash = q.get("token_hash");
    const type = q.get("type");
    return token_hash && TOKEN_TYPES.has(type) ? { token_hash, type } : null;
  });
  const verifiedRef = useRef(false);
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  const [showPassword, setShowPassword] = useState(false);
  const [showConfirm, setShowConfirm] = useState(false);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);
  const [checking, setChecking] = useState(!tokenLink);
  const [isRecovery, setIsRecovery] = useState(false);
  const [isPending, setIsPending] = useState(false);
  const [linkExpired, setLinkExpired] = useState(false);
  const [succeeded, setSucceeded] = useState(false);

  useEffect(() => {
    if (tokenLink) return undefined;
    let handled = false;
    const hash = initialUrlHash || window.location.hash;
    // Arrived from an invite link: always ask for a password, whatever the profile says — an
    // owner once had status 'active' by mistake and was let in with no password (2026-08).
    const cameFromInvite = /(^|[#&])type=invite(&|$)/.test(hash);

    async function handleSession(session) {
      if (handled) return;
      handled = true;
      setEmail(session.user.email || "");
      try {
        const res = await axios.get("/schools/users/me");
        if (res.data.status === "active" && !cameFromInvite) {
          navigate("/", { replace: true });
        } else {
          if (res.data.status === "pending") setIsPending(true);
          setChecking(false);
        }
      } catch {
        navigate("/login", { replace: true });
      }
    }

    // Detect expired/invalid token from URL hash before setting up auth listener
    const hashParams = new URLSearchParams(hash.substring(1));
    if (hashParams.get("error")) {
      // Token may have been consumed on a prior visit — check if the session is still alive
      supabase.auth.getSession().then(({ data: { session } }) => {
        if (session) {
          handleSession(session);
        } else {
          setLinkExpired(true);
          setChecking(false);
        }
      });
      return undefined;
    }

    const { data: { subscription } } = supabase.auth.onAuthStateChange(async (event, session) => {
      if (handled) return;
      if (event === "PASSWORD_RECOVERY") {
        // User clicked a recovery link — could be forgot-password OR resent invite
        handled = true;
        setEmail(session.user.email || "");
        setIsRecovery(true);
        // Check if still pending (resent invite) vs active (forgot password).
        // Retry briefly — a transient failure here must not silently downgrade a
        // resent-invite into the forgot-password path (which skips setup-complete).
        for (let attempt = 0; attempt < 2; attempt++) {
          try {
            const res = await axios.get("/schools/users/me");
            if (res.data.status === "pending") setIsPending(true);
            break;
          } catch {
            if (attempt === 0) await new Promise(r => setTimeout(r, 600));
            /* else: non-fatal — handleSubmit still calls setup-complete anyway */
          }
        }
        setChecking(false);
      } else if (event === "SIGNED_IN" || (event === "INITIAL_SESSION" && session)) {
        handleSession(session);
      } else if (event === "SIGNED_OUT") {
        handled = true;
        navigate("/login", { replace: true });
      }
      // INITIAL_SESSION with null = invite hash still being exchanged → wait
    });

    // Fallback: if no auth event within 6 seconds, redirect to login
    const timeout = setTimeout(() => {
      if (!handled) {
        handled = true;
        navigate("/login", { replace: true });
      }
    }, 6000);

    return () => {
      subscription.unsubscribe();
      clearTimeout(timeout);
    };
  }, [navigate, tokenLink]);

  async function handleSubmit(e) {
    e.preventDefault();
    setError("");
    if (password.length < 8) {
      setError("הסיסמה חייבת להכיל לפחות 8 תווים");
      return;
    }
    if (password !== confirm) {
      setError("הסיסמאות אינן תואמות");
      return;
    }
    setLoading(true);
    try {
      let pendingSetup = isPending;
      if (tokenLink && !verifiedRef.current) {
        const { data, error: verifyError } = await supabase.auth.verifyOtp(tokenLink);
        // No answer from the server (status 0 / 5xx) says nothing about the link — keep the
        // form and let them press again, instead of "the link expired".
        if (verifyError && (!verifyError.status || verifyError.status >= 500)) {
          setError("בעיית תקשורת — בדוק את החיבור לאינטרנט ולחץ שוב על \"אישור\".");
          return;
        }
        if (verifyError || !data?.session) {
          setLinkExpired(true);
          return;
        }
        verifiedRef.current = true;
        setEmail(data.session.user?.email || "");
        try {
          const me = await axios.get("/schools/users/me");
          pendingSetup = me.data.status === "pending";
        } catch {
          pendingSetup = true; // setup-complete below is idempotent either way
        }
        setIsPending(pendingSetup);
      }
      const { error: updateError } = await supabase.auth.updateUser({ password });
      if (updateError) {
        setError("שגיאה בהגדרת הסיסמה. נסה שנית.");
        return;
      }
      // Always mark setup complete — idempotent (a no-op for an already-active
      // user). This guarantees the pending→active flip even if the isPending
      // pre-check above misfired on a transient error.
      try {
        await axios.post("/schools/users/me/setup-complete");
      } catch {
        // Retry once — this is the call that flips pending→active.
        try { await axios.post("/schools/users/me/setup-complete"); } catch { /* give up quietly */ }
      }
      const forgotPassword = tokenLink ? !pendingSetup : (isRecovery && !isPending);
      if (forgotPassword) {
        // Forgot-password flow — user is already registered, go to dashboard
        window.location.replace("/");
      } else {
        // Invite flow (original or resent) — sign out, show welcome
        await supabase.auth.signOut();
        setSucceeded(true);
      }
    } catch {
      setError("שגיאה. אנא נסה שנית.");
    } finally {
      setLoading(false);
    }
  }

  if (linkExpired) {
    return <ExpiredLinkScreen />;
  }

  if (checking) {
    return (
      <div className="bg-scene min-h-screen flex items-center justify-center" dir="rtl">
        <div role="status" aria-label="טוען">
          <div aria-hidden="true" className="spinner w-8 h-8" />
        </div>
      </div>
    );
  }

  if (succeeded) {
    return (
      <div dir="rtl" className="bg-scene min-h-screen flex items-center justify-center p-4">
        <div className="w-full max-w-sm anim-fade-up">
          <div className="glass-card rounded-3xl px-8 py-10 text-center">
            <div
              className="w-16 h-16 rounded-2xl flex items-center justify-center mx-auto mb-6"
              style={{ background: "linear-gradient(135deg, #10b981 0%, #059669 100%)", boxShadow: "0 8px 24px rgba(16,185,129,0.35)" }}
            >
              <svg aria-hidden="true" width="32" height="32" viewBox="0 0 24 24" fill="none"
                stroke="white" strokeWidth="2.5" strokeLinecap="round" strokeLinejoin="round">
                <polyline points="20 6 9 17 4 12"/>
              </svg>
            </div>
            <h1 className="text-2xl mb-2" style={{ color: "#10b981", fontWeight: 800 }}>
              ברוכים הבאים!
            </h1>
            <p className="text-sm text-slate-500 leading-relaxed mb-8">
              ההרשמה הושלמה בהצלחה.<br />
              כעת ניתן להיכנס למערכת גפן AI.
            </p>
            <Link
              to="/login"
              className="btn-blue block py-3 text-base text-center"
              style={{ textDecoration: "none" }}
            >
              כניסה למערכת
            </Link>
          </div>
          <p className="text-center text-xs text-slate-400 mt-6">
            מערכת חכמה לניהול תקציב הגפן
          </p>
        </div>
      </div>
    );
  }

  return (
    <div dir="rtl" className="bg-scene min-h-screen flex items-center justify-center p-4">
      <div className="w-full max-w-sm anim-fade-up">

        <div className="glass-card rounded-3xl px-8 py-10">

          {/* Logo */}
          <div className="flex justify-center mb-6">
            <img src={logoImg} alt="גפן AI לוגו" className="h-[12.96rem] w-auto object-contain" />
          </div>

          <h1 className="text-center text-2xl mb-1" style={{ color: "#0070F3", fontWeight: 800 }}>
            {isRecovery && !isPending ? "איפוס סיסמה" : "ברוכים הבאים!"}
          </h1>
          <p className="text-center text-sm text-black mb-8 font-medium">
            {isRecovery && !isPending ? "בחר סיסמה חדשה לחשבונך" : "נא לבחור סיסמה כדי להשלים את הרישום"}
          </p>

          <form onSubmit={handleSubmit} className="flex flex-col gap-4">

            {/* Email — read-only (unknown until a ?token_hash link is used) */}
            {email && <div className="flex flex-col gap-1.5">
              <label htmlFor="setup-email" className="text-xs font-600 text-slate-500 text-right" style={{ fontWeight: 600 }}>
                אימייל
              </label>
              <input
                id="setup-email"
                className="input-field bg-slate-50 text-slate-400 cursor-not-allowed"
                type="email"
                value={email}
                readOnly
                dir="ltr"
              />
            </div>}

            {/* Password */}
            <div className="flex flex-col gap-1.5">
              <label htmlFor="setup-password" className="text-xs font-600 text-slate-500 text-right" style={{ fontWeight: 600 }}>
                סיסמה
              </label>
              <div className="relative">
                <input
                  id="setup-password"
                  className="input-field w-full pl-10"
                  type={showPassword ? "text" : "password"}
                  placeholder="לפחות 8 תווים"
                  value={password}
                  onChange={e => setPassword(e.target.value)}
                  required
                  autoFocus
                />
                <button
                  type="button"
                  onClick={() => setShowPassword(v => !v)}
                  className="absolute left-3 top-1/2 -translate-y-1/2 text-slate-400 hover:text-slate-600"
                  aria-label={showPassword ? "הסתר סיסמה" : "הצג סיסמה"}
                >
                  {showPassword ? (
                    <svg aria-hidden="true" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
                      <path d="M17.94 17.94A10.07 10.07 0 0 1 12 20c-7 0-11-8-11-8a18.45 18.45 0 0 1 5.06-5.94"/>
                      <path d="M9.9 4.24A9.12 9.12 0 0 1 12 4c7 0 11 8 11 8a18.5 18.5 0 0 1-2.16 3.19"/>
                      <line x1="1" y1="1" x2="23" y2="23"/>
                    </svg>
                  ) : (
                    <svg aria-hidden="true" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
                      <path d="M1 12s4-8 11-8 11 8 11 8-4 8-11 8-11-8-11-8z"/>
                      <circle cx="12" cy="12" r="3"/>
                    </svg>
                  )}
                </button>
              </div>
            </div>

            {/* Confirm password */}
            <div className="flex flex-col gap-1.5">
              <label htmlFor="setup-confirm" className="text-xs font-600 text-slate-500 text-right" style={{ fontWeight: 600 }}>
                אימות סיסמה
              </label>
              <div className="relative">
                <input
                  id="setup-confirm"
                  className="input-field w-full pl-10"
                  type={showConfirm ? "text" : "password"}
                  placeholder="הכנס שוב את הסיסמה"
                  value={confirm}
                  onChange={e => setConfirm(e.target.value)}
                  required
                />
                <button
                  type="button"
                  onClick={() => setShowConfirm(v => !v)}
                  className="absolute left-3 top-1/2 -translate-y-1/2 text-slate-400 hover:text-slate-600"
                  aria-label={showConfirm ? "הסתר אימות סיסמה" : "הצג אימות סיסמה"}
                >
                  {showConfirm ? (
                    <svg aria-hidden="true" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
                      <path d="M17.94 17.94A10.07 10.07 0 0 1 12 20c-7 0-11-8-11-8a18.45 18.45 0 0 1 5.06-5.94"/>
                      <path d="M9.9 4.24A9.12 9.12 0 0 1 12 4c7 0 11 8 11 8a18.5 18.5 0 0 1-2.16 3.19"/>
                      <line x1="1" y1="1" x2="23" y2="23"/>
                    </svg>
                  ) : (
                    <svg aria-hidden="true" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
                      <path d="M1 12s4-8 11-8 11 8 11 8-4 8-11 8-11-8-11-8z"/>
                      <circle cx="12" cy="12" r="3"/>
                    </svg>
                  )}
                </button>
              </div>
            </div>

            {error && (
              <div role="alert" className="flex items-center gap-2 bg-red-50 border border-red-200 rounded-xl px-4 py-2.5">
                <svg aria-hidden="true" width="16" height="16" viewBox="0 0 16 16" fill="none" className="flex-shrink-0">
                  <circle cx="8" cy="8" r="7" stroke="#ef4444" strokeWidth="1.5"/>
                  <path d="M8 4.5v4M8 10.5v.5" stroke="#ef4444" strokeWidth="1.5" strokeLinecap="round"/>
                </svg>
                <p className="text-red-600 text-sm">{error}</p>
              </div>
            )}

            <button
              type="submit"
              disabled={loading}
              className="btn-blue mt-2 py-3 text-base"
            >
              {loading ? (
                <span className="flex items-center justify-center gap-2">
                  <span aria-hidden="true" className="w-4 h-4 border-2 border-white/30 border-t-white rounded-full inline-block" style={{ animation: "spin-smooth 0.7s linear infinite" }} />
                  שומר...
                </span>
              ) : "אישור"}
            </button>
          </form>
        </div>

        <p className="text-center text-xs text-slate-400 mt-6">
          מערכת חכמה לניהול תקציב הגפן
        </p>
      </div>
    </div>
  );
}
