"use client";

/** Auth state from GET /auth/status.
 *
 * The session is an HttpOnly cookie set by the backend. Nothing about
 * the session (token, password, email) is stored in web storage here.
 *
 * Local mode: when the backend says auth is not required, the app is
 * used as before and no login screen is shown. When /auth/status
 * cannot be reached (backend down, or an older backend without the
 * endpoint), we also do not redirect: locking the user into a login
 * screen that cannot work would be worse, and it prevents loops.
 */

import {
  createContext,
  ReactNode,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { usePathname, useRouter } from "next/navigation";
import { apiFetch, ApiError, apiJson, UNAUTHORIZED_EVENT } from "./api";
import { usePreferences } from "./i18n";
import { unsubscribeFromPush } from "./push";

export interface AuthUser {
  id: string;
  email: string;
}

export interface AuthStatus {
  authRequired: boolean;
  authenticated: boolean;
  user: AuthUser | null;
}

interface AuthContextValue {
  /** null until the first status check finishes (or it failed). */
  status: AuthStatus | null;
  user: AuthUser | null;
  loading: boolean;
  /** True when the status check itself failed (backend unreachable). */
  statusError: boolean;
  refresh: () => Promise<AuthStatus | null>;
  logout: () => Promise<void>;
}

const AuthContext = createContext<AuthContextValue | null>(null);

function parseStatus(raw: unknown): AuthStatus {
  const obj =
    raw && typeof raw === "object" ? (raw as Record<string, unknown>) : {};
  let user: AuthUser | null = null;
  if (obj.user && typeof obj.user === "object") {
    const u = obj.user as Record<string, unknown>;
    if (typeof u.email === "string" && u.email !== "") {
      user = {
        id: typeof u.id === "string" || typeof u.id === "number" ? String(u.id) : "",
        email: u.email,
      };
    }
  }
  // Trust the authenticated flag even if user is missing, so a
  // slightly different response shape cannot cause a login loop.
  const authenticated = obj.authenticated === true;
  return {
    authRequired: obj.auth_required === true,
    authenticated,
    user: authenticated ? user : null,
  };
}

export function AuthProvider({ children }: { children: ReactNode }) {
  const { t } = usePreferences();
  const router = useRouter();
  const pathname = usePathname();
  const [status, setStatus] = useState<AuthStatus | null>(null);
  const [loading, setLoading] = useState(true);
  const [statusError, setStatusError] = useState(false);
  const [logoutFailed, setLogoutFailed] = useState(false);
  const isProd = process.env.NODE_ENV === "production";
  const requestId = useRef(0);

  const refresh = useCallback(async (): Promise<AuthStatus | null> => {
    const id = ++requestId.current;
    try {
      const raw = await apiJson<unknown>("/auth/status", {
        cache: "no-store",
      });
      const parsed = parseStatus(raw);
      if (id === requestId.current) {
        setStatus(parsed);
        setStatusError(false);
      }
      return parsed;
    } catch (err) {
      // 404/405/501: backend without auth endpoints = local mode.
      // Development only: in production a missing /auth/status is
      // a deployment error and must fail closed, not leak
      // local-mode behavior.
      if (
        !isProd &&
        err instanceof ApiError &&
        (err.status === 404 || err.status === 405 || err.status === 501)
      ) {
        const local: AuthStatus = {
          authRequired: false,
          authenticated: false,
          user: null,
        };
        if (id === requestId.current) {
          setStatus(local);
          setStatusError(false);
        }
        return local;
      }
      if (id === requestId.current) setStatusError(true);
      return null;
    } finally {
      if (id === requestId.current) setLoading(false);
    }
  }, []);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  // A 401 from any other API call means the session expired: re-check
  // status, which then redirects to /login if auth is required.
  useEffect(() => {
    const onUnauthorized = () => void refresh();
    window.addEventListener(UNAUTHORIZED_EVENT, onUnauthorized);
    return () => window.removeEventListener(UNAUTHORIZED_EVENT, onUnauthorized);
  }, [refresh]);

  useEffect(() => {
    if (loading || !status) return;
    if (status.authRequired && !status.authenticated && pathname !== "/login") {
      router.replace("/login");
    }
  }, [loading, status, pathname, router]);

  const logout = useCallback(async () => {
    // Detach this device's push subscription while still signed in,
    // so the next user of a shared device does not inherit it.
    await unsubscribeFromPush().catch(() => undefined);
    try {
      const res = await apiFetch("/auth/logout", { method: "POST" });
      // Never pretend logout worked when the server did not
      // confirm it: the session cookie may still be valid.
      setLogoutFailed(!res.ok);
    } catch {
      setLogoutFailed(true);
    }
    // Drop the cached app shell too; nothing user-specific should
    // remain on a shared device after logout.
    if (typeof caches !== "undefined") {
      const keys = await caches.keys().catch(() => [] as string[]);
      await Promise.all(keys.map((key) => caches.delete(key))).catch(
        () => undefined,
      );
    }
    const next = await refresh();
    if (next?.authRequired && !next.authenticated && pathname !== "/login") {
      router.replace("/login");
    }
  }, [pathname, refresh, router]);

  const value = useMemo<AuthContextValue>(
    () => ({
      status,
      user: status?.user ?? null,
      loading,
      statusError,
      refresh,
      logout,
    }),
    [status, loading, statusError, refresh, logout],
  );

  // Do not render pages (or fire their API calls) until we know
  // whether sign-in is required, or while redirecting to /login.
  // If the status check failed outright, pages still render: the
  // backend is the real boundary, and local mode must keep working.
  const mustLogin =
    status !== null && status.authRequired && !status.authenticated;
  const statusUnknown = isProd && status === null && statusError;
  const gated =
    loading ||
    (mustLogin && pathname !== "/login") ||
    (statusUnknown && pathname !== "/login");

  return (
    <AuthContext.Provider value={value}>
      {logoutFailed && (
        <p className="todo-error" role="alert">
          {t("auth.networkError")}
        </p>
      )}
      {gated ? (
        <main>
          <p className="todo-message">
            {statusUnknown ? t("auth.networkError") : t("auth.checking")}
          </p>
          {statusUnknown && (
            <button
              type="button"
              className="btn"
              onClick={() => void refresh()}
            >
              {t("auth.retry")}
            </button>
          )}
        </main>
      ) : (
        children
      )}
    </AuthContext.Provider>
  );
}

export function useAuth(): AuthContextValue {
  const context = useContext(AuthContext);
  if (!context) throw new Error("AuthProvider is missing");
  return context;
}
