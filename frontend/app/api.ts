/** Shared API helper.
 *
 * Every backend call goes through here so that:
 * - the session cookie is always sent (credentials: "include"; the
 *   session itself lives in an HttpOnly cookie, never in web storage),
 * - state-changing requests carry X-Requested-With: fetch, which the
 *   backend requires in auth mode as a CSRF check.
 */

// In production without NEXT_PUBLIC_API_URL, use same-origin
// relative calls (reverse proxy). Never silently fall back to
// plaintext http://localhost:8000 in a production build: whatever
// listens there would receive credentials.
export const API_BASE = (
  process.env.NEXT_PUBLIC_API_URL ??
  (process.env.NODE_ENV === "production" ? "" : "http://localhost:8000")
).replace(/\/+$/, "");

/** Fired when a non-auth API call returns 401 (session expired). */
export const UNAUTHORIZED_EVENT = "study-agent:unauthorized";

export class ApiError extends Error {
  status: number;
  constructor(message: string, status: number) {
    super(message);
    this.name = "ApiError";
    this.status = status;
  }
}

function buildUrl(path: string): string {
  // Only single-slash relative paths, so a stray value can never turn
  // into a request to another origin.
  if (
    !path.startsWith("/") ||
    path.startsWith("//") ||
    path.includes("\\") ||
    /[\u0000-\u0020]/.test(path)
  ) {
    throw new Error("API path must start with a single slash.");
  }
  return `${API_BASE}${path}`;
}

export async function apiFetch(
  path: string,
  init: RequestInit = {},
): Promise<Response> {
  const headers = new Headers(init.headers);
  if (!headers.has("X-Requested-With")) {
    headers.set("X-Requested-With", "fetch");
  }
  // Content-Type is left to the caller: forcing it would break
  // FormData / binary bodies, where the browser must set it.
  const res = await fetch(buildUrl(path), {
    ...init,
    headers,
    credentials: "include",
  });
  if (
    res.status === 401 &&
    !path.startsWith("/auth/") &&
    typeof window !== "undefined"
  ) {
    window.dispatchEvent(new Event(UNAUTHORIZED_EVENT));
  }
  return res;
}

export interface ApiJsonInit extends Omit<RequestInit, "body"> {
  body?: RequestInit["body"];
  /** Value to JSON-stringify with Content-Type: application/json. */
  json?: unknown;
}

/** apiFetch + JSON parsing. Throws ApiError on a non-2xx response.
 * The error message is generic on purpose: server detail strings are
 * not shown to the user, so they cannot leak account existence etc. */
export async function apiJson<T = unknown>(
  path: string,
  init: ApiJsonInit = {},
): Promise<T> {
  const { json, headers: initHeaders, body: initBody, ...rest } = init;
  const headers = new Headers(initHeaders);
  if (!headers.has("Accept")) headers.set("Accept", "application/json");
  let body: RequestInit["body"] = initBody;
  if (json !== undefined) {
    if (!headers.has("Content-Type")) {
      headers.set("Content-Type", "application/json");
    }
    body = JSON.stringify(json);
  }
  const res = await apiFetch(path, { ...rest, headers, body });
  if (!res.ok) {
    // Drain the body so the connection can be reused; do not surface it.
    await res.text().catch(() => undefined);
    throw new ApiError(`Request failed (${res.status}).`, res.status);
  }
  if (res.status === 204 || res.status === 205) return null as T;
  const text = await res.text();
  if (!text) return null as T;
  try {
    return JSON.parse(text) as T;
  } catch {
    return text as T;
  }
}

/** Validate a Google OAuth URL before navigating to it, so a bad or
 * tampered response can never send the user to an arbitrary site. */
function safeGoogleConnectUrl(raw: unknown): string | null {
  if (typeof raw !== "string" || raw.trim() === "") return null;
  try {
    const base =
      API_BASE ||
      (typeof window !== "undefined" ? window.location.origin : "");
    if (!base) return null;
    const url = new URL(raw, base);
    if (url.username || url.password) return null;
    const apiOrigin = new URL(base).origin;
    if (url.origin === apiOrigin) return url.toString();
    const googleHost =
      url.hostname === "accounts.google.com" ||
      url.hostname === "oauth2.googleapis.com";
    if (url.protocol === "https:" && googleHost && url.port === "") {
      return url.toString();
    }
    return null;
  } catch {
    return null;
  }
}

/** GET /google/connect may return { url } JSON or redirect straight to
 * Google. Returns a validated URL to navigate to. */
export async function resolveGoogleConnectUrl(): Promise<string> {
  const res = await apiFetch("/google/auth/start", {
    method: "POST",
    cache: "no-store",
    redirect: "manual",
  });
  if (res.type === "opaqueredirect") {
    // The backend returns { authorization_url } JSON. A redirect
    // we cannot inspect is never followed blindly.
    throw new ApiError("Unsafe redirect.", res.status);
  }
  if (res.status >= 300 && res.status < 400) {
    const safe = safeGoogleConnectUrl(res.headers.get("location"));
    if (!safe) throw new ApiError("Unsafe redirect.", res.status);
    return safe;
  }
  if (!res.ok) {
    await res.text().catch(() => undefined);
    throw new ApiError(`Request failed (${res.status}).`, res.status);
  }
  const data: unknown = await res.json().catch(() => null);
  const raw =
    data && typeof data === "object"
      ? ((data as Record<string, unknown>).url ??
        (data as Record<string, unknown>).authorization_url ??
        (data as Record<string, unknown>).auth_url)
      : null;
  const safe = safeGoogleConnectUrl(raw);
  if (!safe) throw new ApiError("Invalid connect URL.", res.status);
  return safe;
}
