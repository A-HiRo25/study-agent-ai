// App shell offline support + Web Push.
//
// Security rules:
// - API responses are never cached. That includes every auth, Google,
//   and push endpoint, whether the API is on another origin or proxied
//   under this origin.
// - Push notifications are always generic. Payload contents are not
//   shown, so personal data can never appear on a lock screen even if
//   a payload contained some by mistake. Only a same-origin path is
//   taken from the payload, to open the right page on click.
const CACHE = "study-agent-shell-v2";
const SHELL = ["/", "/todos", "/calendar", "/timer", "/notifications", "/settings", "/login"];
// Same-origin paths that must always go to the network untouched.
const NEVER_CACHE_PREFIXES = [
  "/auth/",
  "/google/",
  "/push/",
  "/api/",
  "/settings/",
  "/export",
  "/import",
  "/integrations/",
];

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches
      .open(CACHE)
      .then((cache) =>
        cache.addAll(
          SHELL.map(
            (path) => new Request(path, { credentials: "omit", cache: "reload" }),
          ),
        ),
      )
      .catch(() => undefined)
  );
  self.skipWaiting();
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys().then((keys) =>
      Promise.all(keys.filter((key) => key !== CACHE).map((key) => caches.delete(key)))
    )
  );
  self.clients.claim();
});

self.addEventListener("fetch", (event) => {
  const url = new URL(event.request.url);
  if (event.request.method !== "GET" || url.origin !== self.location.origin) return;
  if (NEVER_CACHE_PREFIXES.some((prefix) => url.pathname.startsWith(prefix))) return;
  if (url.pathname.startsWith("/_next/static/")) {
    // Hashed build files: cache first.
    event.respondWith(
      caches.match(event.request).then(
        (cached) =>
          cached ||
          fetch(event.request).then((response) => {
            if (response.ok && response.type === "basic") {
              const copy = response.clone();
              caches.open(CACHE).then((cache) => cache.put(event.request, copy));
            }
            return response;
          })
      )
    );
    return;
  }
  if (event.request.mode === "navigate") {
    // Pages: network first, cached shell when offline.
    event.respondWith(
      fetch(event.request).catch(() =>
        caches.match(url.pathname).then((cached) => cached || caches.match("/"))
      )
    );
  }
});

function toSameOriginPath(raw) {
  // Reject backslashes and control characters: "/\\evil.com" would
  // otherwise resolve to another origin in the URL parser.
  if (typeof raw !== "string" || /[\\\u0000-\u0020]/.test(raw)) return "/";
  try {
    const url = new URL(raw, self.location.origin);
    if (url.origin !== self.location.origin) return "/";
    return url.pathname + url.search + url.hash;
  } catch {
    return "/";
  }
}

function safeTargetPath(event) {
  try {
    if (!event.data) return "/";
    const payload = event.data.json();
    const raw =
      (payload && (payload.url || (payload.data && payload.data.url))) || "/";
    return toSameOriginPath(raw);
  } catch {
    // Non-JSON payload: ignore it completely.
    return "/";
  }
}

self.addEventListener("push", (event) => {
  const target = safeTargetPath(event);
  event.waitUntil(
    self.registration.showNotification("study-agent-ai", {
      body: "新しい通知があります。アプリを開いて確認してください。 / You have a new notification.",
      icon: "/icon-192.png",
      badge: "/icon-192.png",
      tag: "study-agent-notification",
      renotify: true,
      data: { url: target },
    })
  );
});

self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  const raw =
    event.notification.data && typeof event.notification.data.url === "string"
      ? event.notification.data.url
      : "/";
  const path = toSameOriginPath(raw);
  const targetUrl = new URL(path, self.location.origin).href;
  event.waitUntil(
    self.clients
      .matchAll({ type: "window", includeUncontrolled: true })
      .then(async (clientList) => {
        for (const client of clientList) {
          if (new URL(client.url).origin === self.location.origin && "focus" in client) {
            if ("navigate" in client) {
              try {
                await client.navigate(targetUrl);
              } catch {
                // Keep the existing page if navigation is not allowed.
              }
            }
            return client.focus();
          }
        }
        if (self.clients.openWindow) return self.clients.openWindow(targetUrl);
        return undefined;
      })
  );
});
