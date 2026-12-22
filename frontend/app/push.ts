/** Web Push subscription helpers.
 *
 * Only the push endpoint and its public keys are sent to the backend.
 * Notification payloads are generic (see public/sw.js): no assignment
 * titles or other personal data are put in a push message.
 */

import { apiFetch, ApiError, apiJson } from "./api";

export interface PushStatus {
  configured: boolean;
  subscribed: boolean;
}

export function isPushSupported(): boolean {
  return (
    typeof window !== "undefined" &&
    "serviceWorker" in navigator &&
    "PushManager" in window &&
    "Notification" in window
  );
}

export async function getPushStatus(): Promise<PushStatus> {
  try {
    const data = await apiJson<Record<string, unknown> | null>("/push/status", {
      cache: "no-store",
    });
    return {
      configured: Boolean(data?.configured),
      subscribed: Boolean(data?.subscribed),
    };
  } catch (err) {
    // Backend without push endpoints: treat as not configured.
    if (err instanceof ApiError && err.status === 404) {
      return { configured: false, subscribed: false };
    }
    throw err;
  }
}

function urlBase64ToUint8Array(base64Url: string): Uint8Array<ArrayBuffer> {
  const cleaned = base64Url.trim().replace(/^["']|["']$/g, "").replace(/\s+/g, "");
  const padding = "=".repeat((4 - (cleaned.length % 4)) % 4);
  const base64 = (cleaned + padding).replace(/-/g, "+").replace(/_/g, "/");
  const binary = window.atob(base64);
  const bytes = new Uint8Array(new ArrayBuffer(binary.length));
  for (let i = 0; i < binary.length; i++) bytes[i] = binary.charCodeAt(i);
  // A VAPID public key is an uncompressed P-256 point: 65 bytes, 0x04 first.
  if (bytes.length !== 65 || bytes[0] !== 0x04) {
    throw new Error("Invalid VAPID public key.");
  }
  return bytes;
}

async function fetchVapidPublicKey(): Promise<string> {
  const res = await apiFetch("/push/status", { cache: "no-store" });
  if (!res.ok) {
    await res.text().catch(() => undefined);
    throw new ApiError(`Request failed (${res.status}).`, res.status);
  }
  const text = (await res.text()).trim();
  if (text.startsWith("{")) {
    const data = JSON.parse(text) as Record<string, unknown>;
    const candidate =
      data.public_key ?? data.vapid_public_key ?? data.key ?? data.publicKey;
    if (typeof candidate !== "string" || candidate.trim() === "") {
      throw new Error("VAPID public key missing in response.");
    }
    return candidate.trim();
  }
  if (text === "") throw new Error("VAPID public key missing in response.");
  return text;
}

function sameKey(a: ArrayBuffer | null, b: Uint8Array): boolean {
  if (!a) return false;
  const other = new Uint8Array(a);
  return other.length === b.length && other.every((value, i) => value === b[i]);
}

/** Ask permission, subscribe in the browser, register with backend.
 * Throws with a short machine-readable message on failure:
 * "unsupported" | "denied" | other Error from the API layer. */
export async function subscribeToPush(): Promise<void> {
  if (!isPushSupported()) throw new Error("unsupported");
  const permission = await Notification.requestPermission();
  if (permission !== "granted") throw new Error("denied");

  await navigator.serviceWorker.register("/sw.js", { scope: "/" });
  const registration = await navigator.serviceWorker.ready;
  const applicationServerKey = urlBase64ToUint8Array(await fetchVapidPublicKey());

  let subscription = await registration.pushManager.getSubscription();
  if (
    subscription &&
    !sameKey(subscription.options.applicationServerKey, applicationServerKey)
  ) {
    // Server key changed: the old subscription cannot be reused.
    await subscription.unsubscribe();
    subscription = null;
  }
  if (!subscription) {
    subscription = await registration.pushManager.subscribe({
      userVisibleOnly: true,
      applicationServerKey,
    });
  }

  const json = subscription.toJSON();
  const p256dh = json.keys?.p256dh;
  const auth = json.keys?.auth;
  if (!json.endpoint || !p256dh || !auth) {
    throw new Error("Incomplete push subscription.");
  }
  try {
    await apiJson("/push/subscriptions", {
      method: "POST",
      json: { endpoint: json.endpoint, keys: { p256dh, auth } },
    });
  } catch (err) {
    // Do not leave a browser subscription the server does not know.
    await subscription.unsubscribe().catch(() => undefined);
    throw err;
  }
}

export async function unsubscribeFromPush(): Promise<void> {
  let serverError: unknown = null;
  let subscription: PushSubscription | null = null;
  if (isPushSupported()) {
    const registration = await navigator.serviceWorker.getRegistration("/");
    subscription = (await registration?.pushManager.getSubscription()) ?? null;
  }
  try {
    if (subscription) {
      await apiJson("/push/subscriptions/delete", {
        method: "POST",
        json: { endpoint: subscription.endpoint },
      });
    }
  } catch (err) {
    if (!(err instanceof ApiError && err.status === 404)) serverError = err;
  }
  await subscription?.unsubscribe().catch(() => undefined);
  if (serverError) throw serverError;
}
