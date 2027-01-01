import { createContext, useContext, useEffect, useRef, useState } from "react";
import { createBrowserRouter, Navigate, Outlet, RouterProvider } from "react-router-dom";
import { MeetingRemindersProvider } from "./context/MeetingRemindersContext";
import MeetingRemindersOverlay from "./components/MeetingRemindersOverlay";
import { CompareChecksProvider } from "./context/CompareChecksContext";
import CompareResultsWindow from "./components/CompareResultsWindow";
import { MeetingNotesProvider } from "./context/MeetingNotesContext";
import { NoteEmailProvider } from "./context/NoteEmailContext";
import MeetingNotesWindow from "./components/meetings/MeetingNotesWindow";
import NoteEmailComposerHost from "./components/meetings/NoteEmailComposer";
import { GefenOrganizedResultsProvider } from "./context/GefenOrganizedResultsContext";
import GefenOrganizedResultsWindow from "./components/GefenOrganizedResultsWindow";
import { CalendarSyncProvider } from "./context/CalendarSyncContext";
import CalendarSyncWindow from "./components/meetings/CalendarSyncWindow";
import { TasksProvider } from "./context/TasksContext";
import TaskPanel from "./components/tasks/TaskPanel";
import { CallNoteWindowsProvider } from "./context/CallNoteWindowsContext";
import CallNoteWindows from "./components/calls/CallNoteWindow";
import { GuideProvider } from "./context/GuideContext";
import GuideWindow from "./components/GuideWindow";
import ChatWidget from "./components/ChatWidget";
import NewVersionBanner from "./components/NewVersionBanner";
import SupportModeBanner from "./components/SupportModeBanner";
import RouteErrorScreen from "./components/RouteErrorScreen";
import { ErrorReportPopupHost } from "./components/ErrorReportPopup";
import axios from "axios";
import { supabase } from "./lib/supabase";
import { registerDeviceSession } from "./lib/deviceSession";
import { getTrustedDeviceToken } from "./lib/trustedDevice";
import LoginPage from "./pages/LoginPage";
import DashboardPage from "./pages/DashboardPage";
import SchoolPage from "./pages/SchoolPage";
import ClientPage from "./pages/ClientPage";
import AdminPage from "./pages/AdminPage";
import TermsPage from "./pages/TermsPage";
import PrivacyPage from "./pages/PrivacyPage";
import GuidePage from "./pages/GuidePage";
import ContactPage from "./pages/ContactPage";
import AccessibilityStatementPage from "./pages/AccessibilityStatementPage";
import NotificationsPage from "./pages/NotificationsPage";
import SetPasswordPage from "./pages/SetPasswordPage";
import RegisterPage from "./pages/RegisterPage";
import SuperAdminPage from "./pages/SuperAdminPage";
import UnsubscribePage from "./pages/UnsubscribePage";
import TaskOptOutPage from "./pages/TaskOptOutPage";
import ProfilePage from "./pages/ProfilePage";
import ConnectionsLimitPage from "./pages/ConnectionsLimitPage";
import AddSchoolPage from "./pages/AddSchoolPage";
import DirectoryPage from "./pages/DirectoryPage";
import MeetingUploadPage from "./pages/MeetingUploadPage";
import MeetingBookingPage from "./pages/MeetingBookingPage";

export const SessionContext = createContext(undefined);

// Returns false when session is absent OR access_token is within 60 seconds of expiry.
// Prevents PrivateRoute from rendering protected pages with an expired token while
// Supabase is still in the process of auto-refreshing (INITIAL_SESSION race condition).
function sessionIsValid(session) {
  if (!session?.access_token) return false;
  if (!session.expires_at) return true;
  return (session.expires_at - 60) > Math.floor(Date.now() / 1000);
}

function PrivateRoute({ children }) {
  const session = useContext(SessionContext);
  // Spinner while: (a) session unknown, or (b) session exists but token is expired
  // — case (b) happens when onAuthStateChange fires INITIAL_SESSION before auto-refresh completes
  if (session === undefined || (session !== null && !sessionIsValid(session))) return (
    <div className="min-h-screen flex items-center justify-center bg-scene"
         role="status" aria-label="טוען...">
      <div className="w-8 h-8 border-4 border-blue-500 border-t-transparent rounded-full animate-spin"
           aria-hidden="true" />
    </div>
  );
  return session ? children : <Navigate to="/login" replace />;
}

function AdminRoute({ children }) {
  const session = useContext(SessionContext);
  if (session === undefined || (session !== null && !sessionIsValid(session))) return null;
  if (!session) return <Navigate to="/login" replace />;
  return children;
}

const CHAT_WIDGET_ENABLED = false; // temporarily hidden from frontend while under improvement — flip to true to restore

function AppLayout() {
  return (
    <>
      <Outlet />
      <MeetingRemindersOverlay />
      <CompareResultsWindow />
      <MeetingNotesWindow />
      <NoteEmailComposerHost />
      <GefenOrganizedResultsWindow />
      <CalendarSyncWindow />
      <TaskPanel />
      <CallNoteWindows />
      <GuideWindow />
      {CHAT_WIDGET_ENABLED && <ChatWidget />}
      <NewVersionBanner />
      <SupportModeBanner />
      <ErrorReportPopupHost />
    </>
  );
}

const router = createBrowserRouter([
  {
    element: <AppLayout />,
    errorElement: <RouteErrorScreen />,
    children: [
      { path: "/login", element: <LoginPage /> },
      { path: "/register", element: <RegisterPage /> },
      { path: "/terms", element: <TermsPage /> },
      { path: "/privacy", element: <PrivacyPage /> },
      { path: "/guide", element: <GuidePage /> },
      { path: "/contact", element: <ContactPage /> },
      { path: "/accessibility", element: <AccessibilityStatementPage /> },
      { path: "/", element: <PrivateRoute><DashboardPage /></PrivateRoute> },
      { path: "/school/:schoolId", element: <PrivateRoute><SchoolPage /></PrivateRoute> },
      { path: "/client/:clientId", element: <PrivateRoute><ClientPage /></PrivateRoute> },
      { path: "/admin", element: <AdminRoute><AdminPage /></AdminRoute> },
      { path: "/school/new", element: <AdminRoute><AddSchoolPage /></AdminRoute> },
      { path: "/notifications", element: <PrivateRoute><NotificationsPage /></PrivateRoute> },
      { path: "/school-directory", element: <PrivateRoute><DirectoryPage /></PrivateRoute> },
      { path: "/profile", element: <PrivateRoute><ProfilePage /></PrivateRoute> },
      { path: "/connections-limit", element: <PrivateRoute><ConnectionsLimitPage /></PrivateRoute> },
      { path: "/super-admin", element: <PrivateRoute><SuperAdminPage /></PrivateRoute> },
      { path: "/set-password", element: <SetPasswordPage /> },
      { path: "/unsubscribe", element: <UnsubscribePage /> },
      { path: "/tasks/opt-out", element: <TaskOptOutPage /> },
      { path: "/upload/:token", element: <MeetingUploadPage /> },
      { path: "/check-upload/:token", element: <MeetingUploadPage kind="check" /> },
      { path: "/book/:token", element: <MeetingBookingPage /> },
      { path: "*", element: <Navigate to="/" replace /> },
    ],
  },
]);

export default function App() {
  const [session, setSession] = useState(undefined);
  const keepAliveRef = useRef(null);

  useEffect(() => {
    supabase.auth.getSession().then(({ data: { session } }) => {
      setSession(session ?? null);
    });
    const { data: { subscription } } = supabase.auth.onAuthStateChange((_event, newSession) => {
      setSession(newSession ?? null);
      if (newSession) {
        if (!keepAliveRef.current) {
          keepAliveRef.current = setInterval(() => {
            axios.get("/health", { timeout: 5000 }).catch(() => {});
          }, 9 * 60 * 1000); // every 9 minutes — keeps Render dyno warm
        }
        if (_event === "SIGNED_IN" || _event === "INITIAL_SESSION" || _event === "MFA_CHALLENGE_VERIFIED") {
          // Runs on every route including /login (this effect isn't gated by PrivateRoute), so
          // right after a password sign-in for an MFA-enrolled user — before the TOTP step-up —
          // this session is AAL1 with no trusted-device token yet. Calling any protected endpoint
          // here would 401 with mfa_challenge_required, and that 401 handler does a hard page
          // reload, which re-runs this exact effect and 401s again — an infinite reload loop that
          // also blows away LoginPage's own challenge-screen state every time. So: don't call it
          // until AAL2 is actually satisfied (or a trusted-device token already covers it) — the
          // post-login full reload (LoginPage does window.location.replace("/") after a successful
          // verify) re-fires this same handler once the session legitimately qualifies.
          supabase.auth.mfa.getAuthenticatorAssuranceLevel().then(({ data: aalData }) => {
            const mfaStepUpPending = aalData?.nextLevel === "aal2" && aalData?.currentLevel !== "aal2";
            if (mfaStepUpPending && !getTrustedDeviceToken()) return;
            registerDeviceSession().then(({ ok, limitReached }) => {
              if (!ok && limitReached && window.location.pathname !== "/connections-limit") {
                window.location.href = "/connections-limit";
              }
            });
          });
        }
      } else {
        clearInterval(keepAliveRef.current);
        keepAliveRef.current = null;
      }
    });
    return () => {
      subscription.unsubscribe();
      clearInterval(keepAliveRef.current);
    };
  }, []);

  return (
    <SessionContext.Provider value={session}>
      <MeetingRemindersProvider>
        <CompareChecksProvider>
          <MeetingNotesProvider>
          <NoteEmailProvider>
            <GefenOrganizedResultsProvider>
              <CalendarSyncProvider>
                <TasksProvider>
                  <CallNoteWindowsProvider>
                    <GuideProvider>
                      <RouterProvider router={router} />
                    </GuideProvider>
                  </CallNoteWindowsProvider>
                </TasksProvider>
              </CalendarSyncProvider>
            </GefenOrganizedResultsProvider>
          </NoteEmailProvider>
          </MeetingNotesProvider>
        </CompareChecksProvider>
      </MeetingRemindersProvider>
    </SessionContext.Provider>
  );
}
