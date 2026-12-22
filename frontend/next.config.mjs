/** Security headers for every page.
 *
 * connect-src allows only this origin plus the exact API origin
 * from NEXT_PUBLIC_API_URL (and loopback API ports in dev), so an
 * injected script cannot send data to an arbitrary host.
 * script-src keeps 'unsafe-inline' because Next.js injects inline
 * bootstrap scripts; there is no HTML-injection sink in the app
 * (no dangerouslySetInnerHTML), and connect-src limits exfiltration
 * if a sink ever appears. See docs/security.md.
 */
const isProd = process.env.NODE_ENV === "production";
let apiOrigin = "";
try {
  if (process.env.NEXT_PUBLIC_API_URL) {
    apiOrigin = new URL(process.env.NEXT_PUBLIC_API_URL).origin;
  }
} catch {
  apiOrigin = "";
}
const connectSrc = [
  "'self'",
  apiOrigin,
  ...(isProd ? [] : ["http://localhost:*", "http://127.0.0.1:*"]),
]
  .filter(Boolean)
  .join(" ");

const securityHeaders = [
  {
    key: "Content-Security-Policy",
    value: [
      "default-src 'self'",
      "script-src 'self' 'unsafe-inline'",
      "style-src 'self' 'unsafe-inline'",
      "img-src 'self' data: blob:",
      "font-src 'self' data:",
      `connect-src ${connectSrc}`,
      "worker-src 'self'",
      "manifest-src 'self'",
      "object-src 'none'",
      "base-uri 'self'",
      "form-action 'self'",
      "frame-ancestors 'none'",
    ].join("; "),
  },
  { key: "X-Content-Type-Options", value: "nosniff" },
  { key: "X-Frame-Options", value: "DENY" },
  { key: "Referrer-Policy", value: "no-referrer" },
  {
    key: "Permissions-Policy",
    value: "camera=(), microphone=(), geolocation=(), payment=()",
  },
  ...(isProd
    ? [
        {
          key: "Strict-Transport-Security",
          value: "max-age=31536000; includeSubDomains",
        },
      ]
    : []),
];

export default {
  async headers() {
    return [{ source: "/:path*", headers: securityHeaders }];
  },
};
