import { Suspense, lazy, useCallback, useEffect, useState } from "react";
import { api } from "./api";
import { AuthProvider, useAuth } from "./context/AuthContext";
import { SpoilerProvider } from "./context/SpoilerContext";
import { CinequeueDashboard } from "./pages/CinequeueDashboard";
import { recordEvent } from "./utils/authPerformanceMonitor";

const AdminDashboard = lazy(() => import("./pages/AdminDashboard").then((m) => ({ default: m.AdminDashboard })));
const AdminLogin = lazy(() => import("./pages/AdminLogin").then((m) => ({ default: m.AdminLogin })));
const UserLogin = lazy(() => import("./pages/UserLogin").then((m) => ({ default: m.UserLogin })));
const AuthDiagnosticsPanel = lazy(() =>
  import("./components/AuthDiagnosticsPanel").then((m) => ({ default: m.AuthDiagnosticsPanel }))
);

function CinequeueApp() {
  const {
    user,
    isAdmin: contextIsAdmin,
    authInitialized,
    error: authError,
    loginWithGoogle,
    logout,
    authorizationReady,
    profile,
    sessionReady,
    idToken,
    localOwnerId
  } = useAuth();

  // Admin Portal state variables (for traditional cookie login fallback)
  const [adminUsername, setAdminUsername] = useState<string | null>(null);
  const [showAdminLogin, setShowAdminLogin] = useState(false);
  const [showUserLogin, setShowUserLogin] = useState(false);
  const [adminError, setAdminError] = useState<string | null>(null);
  const [adminLoading, setAdminLoading] = useState(false);

  // Admin Dashboard data variables
  const [approvals, setApprovals] = useState<any[]>([]);
  const [loginLogs, setLoginLogs] = useState<any[]>([]);

  // Once a cloud session is established, the "Sign in to sync" screen has done its job.
  // Leaving the flag set would bounce the user back to UserLogin on any transient session reset.
  useEffect(() => {
    if (sessionReady) setShowUserLogin(false);
  }, [sessionReady]);

  const activeAdminName = adminUsername || (contextIsAdmin && (profile?.email || user?.email) ? (profile?.email || user?.email) : null);

  const loadAdminData = useCallback(async (signal?: AbortSignal) => {
    recordEvent("admin_requests_started", "start");
    try {
      const reqs = await api.adminRequests(idToken || undefined, signal);
      if (signal?.aborted) return;
      setApprovals(reqs.approvals);
      const logs = await api.adminLoginLogs(undefined, idToken || undefined, signal);
      if (signal?.aborted) return;
      setLoginLogs(logs.logs);
      recordEvent("admin_requests_completed", "success");
    } catch (err: any) {
      if (err.name === "AbortError" || signal?.aborted) {
        return;
      }
      recordEvent("admin_requests_completed", "failure", { error: err.message });
      console.error("Failed to load admin data:", err);
    }
  }, [idToken]);

  useEffect(() => {
    const isGoogleAdmin = authInitialized && sessionReady && authorizationReady && contextIsAdmin;
    const isTraditionalAdmin = !!adminUsername;
    const hasAdminSession = isTraditionalAdmin || isGoogleAdmin;

    if (!hasAdminSession) {
      setApprovals([]);
      setLoginLogs([]);
      if (activeAdminName) {
        recordEvent("admin_requests_skipped", "skipped", {
          reason: "not_fully_authorized",
          authInitialized,
          sessionReady,
          authorizationReady,
          contextIsAdmin
        });
      }
      return;
    }

    const controller = new AbortController();
    void loadAdminData(controller.signal);

    return () => {
      controller.abort();
    };
  }, [adminUsername, authInitialized, sessionReady, authorizationReady, contextIsAdmin, activeAdminName, loadAdminData]);

  // Admin action handlers
  const handleAdminLogin = async (usernameInput: string, passwordInput: string) => {
    setAdminLoading(true);
    setAdminError(null);
    try {
      const csrfRes = await api.csrf();
      await api.adminLogin(usernameInput, passwordInput, csrfRes.csrf_token);
      setAdminUsername(usernameInput);
      setShowAdminLogin(false);
    } catch (err) {
      setAdminError(err instanceof Error ? err.message : "Admin login failed.");
    } finally {
      setAdminLoading(false);
    }
  };

  const handleAdminLogout = async () => {
    try {
      const csrfRes = await api.csrf();
      await api.adminLogout(csrfRes.csrf_token);
      await logout();
    } catch (err) {
      console.error("Logout failed:", err);
    } finally {
      setAdminUsername(null);
    }
  };

  const handleApprove = async (email: string) => {
    try {
      const csrfRes = await api.csrf();
      await api.adminApprove(email, csrfRes.csrf_token, idToken || undefined);
      await loadAdminData();
    } catch (err) {
      alert(err instanceof Error ? err.message : "Failed to approve user.");
    }
  };

  const handleDeny = async (email: string) => {
    try {
      const csrfRes = await api.csrf();
      await api.adminDeny(email, csrfRes.csrf_token, idToken || undefined);
      await loadAdminData();
    } catch (err) {
      alert(err instanceof Error ? err.message : "Failed to revoke/deny user.");
    }
  };

  const handleInvite = async (email: string) => {
    try {
      const csrfRes = await api.csrf();
      const res = await api.adminInvite(email, csrfRes.csrf_token, idToken || undefined);
      await loadAdminData();
      return res;
    } catch (err) {
      alert(err instanceof Error ? err.message : "Failed to invite user.");
      throw err;
    }
  };

  // 1. Render Admin Dashboard if Admin is logged in
  if (adminUsername || (activeAdminName && sessionReady && authorizationReady && user?.uid === localOwnerId)) {
    return (
      <Suspense fallback={null}>
        <AdminDashboard
          adminUsername={activeAdminName!}
          approvals={approvals}
          loginLogs={loginLogs}
          authToken={idToken || undefined}
          onLogout={handleAdminLogout}
          onApprove={handleApprove}
          onDeny={handleDeny}
          onInvite={handleInvite}
        />
      </Suspense>
    );
  }

  // Cloud sign-in is optional; it never gates the local workspace.
  if (showAdminLogin || (showUserLogin && !sessionReady)) {
    if (showAdminLogin) {
      return (
        <Suspense fallback={null}>
          <AdminLogin
            onLogin={handleAdminLogin}
            onCancel={() => {
              setShowAdminLogin(false);
              setAdminError(null);
            }}
            loading={adminLoading}
            error={adminError}
          />
        </Suspense>
      );
    }

    return (
      <Suspense fallback={null}>
        <UserLogin
          authError={authError}
          onLoginWithGoogle={loginWithGoogle}
          onAdminToggle={() => {
            setShowAdminLogin(true);
            setAdminError(null);
          }}
          onContinueLocal={() => setShowUserLogin(false)}
        />
      </Suspense>
    );
  }

  // 3. Render Main Cinequeue Watchlist App
  return (
    <SpoilerProvider key={localOwnerId} ownerId={localOwnerId} isCloudActive={Boolean(user && sessionReady)}>
      <CinequeueDashboard key={localOwnerId} onSignIn={() => setShowUserLogin(true)} />
    </SpoilerProvider>
  );
}

export default function App() {
  return (
    <AuthProvider>
      <CinequeueApp />
      <Suspense fallback={null}>
        <AuthDiagnosticsPanel />
      </Suspense>
    </AuthProvider>
  );
}
