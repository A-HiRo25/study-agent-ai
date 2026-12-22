# Security

This file describes the security design.
It also lists what is not covered yet.
Short sentences are used on purpose.

## Modes

There are two modes.

Local single-user mode is the default.
It applies when no account exists.
It also needs `AUTH_REQUIRED` unset.
There is no login in this mode.
Anyone who can reach the port has full access.
Use it on localhost only.
Docker Compose binds to `127.0.0.1` for this reason.
In local mode the `Host` header must be loopback.
`ALLOWED_HOSTS` can allow other host names.
This blocks DNS rebinding attacks on the local API.

Account mode starts with the first account.
It also starts with `AUTH_REQUIRED=1`.
Every API then needs a session cookie.
Only `/health`, `/auth/*`, and token endpoints are exempt.
Deleting the last account does not reopen local mode.

Boolean settings accept `1/0/true/false/yes/no/on/off`.
A wrong value fails at startup.
It never silently turns a setting off.

## Passwords and sessions

Passwords are hashed with Argon2id.
The settings are m=19 MiB, t=2, p=1.
That is the OWASP floor.
Passwords must be at least 12 characters.
Common and simple passwords are rejected.
Login uses a dummy hash for unknown emails.
Timing does not reveal if an account exists.
Registration still returns a different status for a taken email.
There is no email verification, so this cannot be hidden fully.
Registration is rate limited.

Failed logins are counted per IP and email pair.
Backoff grows after 5 failures in 15 minutes.
A per-email ceiling also applies across IPs.
This can lock the owner out for a short time.
That is the trade-off against password guessing.

Sessions are random 256-bit tokens.
Only the SHA-256 hash is stored.
The cookie is HttpOnly and SameSite=Lax.
Idle expiry is 7 days.
Absolute expiry is 30 days.
Login and password change issue a fresh session.
Password change revokes all other sessions.
Logout-all revokes every session.
Concurrent Argon2id work is capped.
A flood gets 503 instead of stalling every worker.

Each user has a separate SQLite database file.
The first account inherits the legacy database once.
The legacy file is then emptied.
Integration tokens are mapped to their owner.
A token only ever opens its owner's database.

## Encryption at rest and key management

Secrets are encrypted with AES-256-GCM.
This covers provider API keys.
It covers the Cloudflare gateway token.
It covers webhook secrets.
It covers Google OAuth tokens and the PKCE verifier.
It covers Web Push endpoints and keys.
Each value is bound to its purpose.
Ciphertext cannot be swapped between columns.
Plain-text values from old versions are re-encrypted on first use.
Secrets are never returned in full.
Only a masked form is shown.
Secrets are never in JSON export.
Secrets are never in logs or audit details.

The key comes from `APP_ENCRYPTION_KEY`.
It is base64 for exactly 32 bytes.
Generate one with a password manager or `openssl rand -base64 32`.
Without it, a key file is created next to the database.
The file is `.encryption-key` with mode 0600.
Losing the key makes stored secrets unrecoverable.
Back up the key with the database.
Store the backup separately if you can.
Anyone with both the key file and the database can read secrets.
Encryption protects a leaked database file alone.
It does not protect a fully compromised host.
Set `APP_ENCRYPTION_KEY` for any hosted deployment.
Keep it in a secret manager, not in the repo.
Key rotation is not implemented yet.
See "Not covered yet" below.

Database files are created with mode 0600.
The users directory is mode 0700 where supported.

## CSRF, CORS, and headers

State-changing requests need `X-Requested-With: fetch`.
A cross-site form cannot set that header.
This applies in account mode and to all `/auth/*` mutations.
The `Origin` header is also checked when present.
`Referer` is the fallback when `Origin` is missing.
Allowed origins default to the local frontend.
Set `CORS_ALLOWED_ORIGINS` for a hosted frontend.
CORS allows credentials only for those origins.
Integration token endpoints need no session.
They always need a valid token.

The API sends a strict content security policy.
It also sends `nosniff`, frame denial, and no-referrer.
API responses are `Cache-Control: no-store`.
HSTS is sent on https.
HSTS is also sent when `COOKIE_SECURE=1`.
The session cookie is Secure on https.
It is also Secure by default for non-loopback hosts.
That covers TLS-terminating reverse proxies.
Plain http on a LAN needs explicit `COOKIE_SECURE=0`.
Do not use that on the public internet.

The frontend sends its own CSP.
`connect-src` allows only this origin and the API origin.
`script-src` still allows inline scripts.
Next.js needs them for its bootstrap code.
The app has no HTML injection sink.
There is no `dangerouslySetInnerHTML`.
Removing inline scripts needs per-request nonces.
That is future work.
Production builds send HSTS from the frontend too.
A production build without `NEXT_PUBLIC_API_URL` uses same-origin.
It never falls back to plaintext localhost.

The service worker never caches API responses.
The app shell is precached without credentials.
Push payloads are generic.
No personal data is shown on the lock screen.
Only a same-origin path is taken from a payload.
Logout and account deletion clear caches.
They also detach the push subscription.

## Rate limits and size limits

Rate limits are per IP and per bucket.
General, AI, .ics import, register, and login differ.
Connection tests have their own bucket.
Buckets are isolated from each other.
Flooding one cannot reset another.
Limits are in memory, per process.
Several workers each keep their own counts.
Login lockout also uses the database.
That part survives restarts and workers.
A shared limiter is future work.

Request bodies are capped per path.
Import and upload routes allow 25 MiB.
Ordinary JSON routes allow 4 MiB.
Unauthenticated auth routes allow 16 KiB.
Chunked bodies are counted too.
Buffering starts only after host, auth, and CSRF checks.
Duplicate security headers are rejected.
Key and routing bodies have smaller caps.
.ics import is capped at 5 MiB.
Validation errors never echo the sent value.
A key sent to the wrong endpoint is not reflected.

Slow upstreams have wall-clock budgets.
Webhook sending, push sending, and calendar sync all stop.
One user cannot block other users with these.
Locks for Google sync, refresh, and push are per user.

## SSRF

Webhook URLs must be https.
Credentials in the URL are rejected.
Localhost and `.local` names are rejected.
IP literals must be public.
Unicode dot lookalikes are normalized.
The host is IDNA-encoded before checks.
At send time the connection is pinned.
DNS is resolved once and every address is checked.
The TCP connection goes to a validated public IP.
TLS SNI and certificate checks keep the original host name.
A changed DNS answer cannot redirect the request.
Redirects are never followed.
Proxy environment variables are ignored.
Webhook bodies carry `id` and `sent_at`.
The signature covers both.
Receivers should reject old or repeated deliveries.
Changing a webhook URL rotates its secret.
Switching a connection to webhook-only kills its API token.
Connections are capped at 20 per user.

Web Push endpoints must be https on port 443.
By default only known push services are allowed.
Every DNS answer must be public.
The check runs again before each retry.
Redirects are refused.
A pinned connection is not possible through pywebpush.
A DNS rebinding window remains for push.
It is small with the default allowlist.
`PUSH_ENDPOINT_ALLOW_ANY=1` widens it.
Use an egress firewall with that setting.
Block private, loopback, and metadata ranges at the firewall.
That is recommended for every hosted deployment.
It is the second layer behind all checks above.

`ALLOW_INSECURE_WEBHOOKS=1` allows http and private targets.
It is a local development escape hatch.
Never set it on a deployed server.

LLM provider endpoints are fixed in code.
Users cannot enter a base URL.
A key only goes to its own provider.
The Cloudflare account ID is checked as 32 hex characters.
Gateway account and gateway IDs are charset-checked.
The gateway host is fixed: `gateway.ai.cloudflare.com`.
Redirects are refused for every provider.
Keys travel in unredirected headers.

Google endpoints are fixed Google hosts.
OAuth uses PKCE with S256.
State is random, hashed, single-use, and cookie-bound.
Required scopes are checked and fail closed.
Tokens are encrypted and revoked on disconnect.
Drive import needs a preview and a checksum match.
The downloaded bytes are checked against the checksum.

## Audit log

Security events are written to an audit log.
Examples are register, login, and password change.
Key set and delete are logged by provider name.
Gateway set and delete are logged.
Connection create, update, and delete are logged.
Field names are logged, never values.
Integration writes are logged.
Data export and import are logged.
Account deletion is logged.
IPs are stored as keyed hashes, never raw.
Secrets, passwords, and tokens are never logged.
Entries older than one year are deleted.
Audit failures never break the request.

## Data minimization and external destinations

Data leaves this app only through features you enable.
The full list is below.

- Gemini: `generativelanguage.googleapis.com`.
  Prompts can contain profile text and assignment titles.
  Syllabus text can be included for grade extraction.
- OpenRouter: `openrouter.ai`.
  Same prompt content as above.
- Groq, Cerebras, Mistral, Cohere, NVIDIA NIM.
  Hugging Face and Vercel AI Gateway.
  Cloudflare Workers AI: `api.cloudflare.com`.
  Each only receives prompts when its key is set.
  Each only receives prompts when routing selects it.
- Cloudflare AI Gateway: `gateway.ai.cloudflare.com`.
  Only when you configure a gateway.
  Gemini, OpenRouter, Groq, Cerebras, and Mistral can use it.
  Prompts and provider keys pass through Cloudflare.
  Gateway logs can contain prompts and answers.
  Check the gateway log setting before enabling it.
  Caching and rate limiting are Cloudflare-side settings.
  Other providers always go direct.
- Google: `accounts.google.com`, `oauth2.googleapis.com`.
  Also `www.googleapis.com` for Calendar and Drive.
  Calendar sync sends assignment titles and due dates.
  Drive backup sends the full JSON export.
  Scopes are `calendar.events` and `drive.file` only.
  Drive access covers only files this app created.
- Web Push services: Google, Mozilla, Microsoft, Apple.
  Payloads are a generic title and a count.
  No titles or personal data are included.
- Integration webhooks: URLs you register.
  Only enabled connections with the needed scope receive events.
  Focus proof text and abandon reasons are never sent.

Free tiers need care.
Some providers may train on free-tier data.
Human reviewers may read free-tier prompts.
The settings screen marks these providers.
Do not send personal data on a free key.
Use a paid key if that is not acceptable.
Never paste an API key into a chat or external site.
Paste keys only into this app's Settings.

The operator `GEMINI_API_KEY` is local-mode only.
In account mode it is not shared with users.
`ALLOW_SHARED_GEMINI_KEY=1` opts in for one operator.
The same rule applies to gateway environment variables.
`ALLOW_SHARED_AI_GATEWAY=1` is that opt-in.
An operator gateway would see user prompts in its logs.

## Account deletion

Deletion needs the account password.
It is rate limited like password change.
The user row, sessions, and token index are deleted.
The per-user database file is deleted.
Push is detached and caches are cleared first.
Google tokens inside the database die with the file.
Revoke access in the Google account too, to be safe.
Audit entries keep only the user id and hashed IP.
Backups are not deleted by the app.
Delete old backups yourself.

## Production deployment checklist

These settings are required for a hosted deployment.

- `AUTH_REQUIRED=1`
- `COOKIE_SECURE=1`
- https in front of both frontend and backend
- `APP_ENCRYPTION_KEY` set from a secret manager
- `CORS_ALLOWED_ORIGINS` set to the real frontend origin
- `ALLOWED_HOSTS` set to the real backend host name
- `NEXT_PUBLIC_API_URL` set at frontend build time
- No `ALLOW_INSECURE_WEBHOOKS`
- No `PUSH_ENDPOINT_ALLOW_ANY` without an egress firewall
- Egress firewall blocking private and metadata ranges
- Backups of the database and the encryption key, kept apart

Reverse proxy notes:

- The app does not trust `X-Forwarded-For`.
  Rate limits and audit IPs show the proxy address.
  One attacker can then exhaust limits for everyone.
  Keep per-IP limits at the proxy as a second layer.
  Trusted-proxy support is future work.
- Terminate TLS at the proxy and set `COOKIE_SECURE=1`.
  HSTS then comes from the app as well.
- Do not expose the backend port directly.
  Only the proxy should reach it.
- The frontend and backend can share one origin.
  Then `NEXT_PUBLIC_API_URL` can stay unset in production.

## Dependencies

Backend dependencies are pinned to exact versions.
See `backend/requirements.txt`.
`pip-audit` was run on 2026-12-22.
Result: no known vulnerabilities found.
Frontend dependencies use a lockfile.
`npm audit` could not run in this environment.
The registry policy denied the audit endpoint.
Run it in CI before a hosted deployment.
Update dependencies and re-run both audits regularly.

## Not covered yet

- Encryption key rotation.
  Changing the key makes old secrets unreadable.
  A re-encryption tool does not exist yet.
- Breached-password checks such as Have I Been Pwned.
  Only a small built-in common list is checked.
- Shared rate limiting for several workers.
  In-memory limits are approximate there.
- Trusted reverse-proxy client IP handling.
- CSP nonces to remove inline scripts.
- Email verification and password reset.
  A forgotten password cannot be recovered by the app.
- Two-factor authentication.
- Web Push connection pinning.
  The egress firewall is the mitigation.
