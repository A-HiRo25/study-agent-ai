# Deploy for a small group of friends

Goal: friends can open one URL, create an account, and use the app.
Each friend brings their own AI API key (BYOK). The operator key is
not shared.

## Recommended setup

- Frontend: Cloudflare Pages (free, commercial use allowed) or a
  second Railway service from `frontend/Dockerfile`.
- Backend: Railway service from `backend/Dockerfile`, with a volume
  mounted at `/data` so SQLite data survives restarts.
- Cost: Railway Hobby is about $5/month. Render free is fine for a
  short demo, but it sleeps and its free database expires, so do not
  keep friends' real data there.

## Backend environment variables

Set these on the backend service. Never commit real values.

```text
AUTH_REQUIRED=1
COOKIE_SECURE=1
APP_ENCRYPTION_KEY=<base64 for 32 bytes>
CORS_ALLOWED_ORIGINS=https://<frontend origin>
ALLOWED_HOSTS=<backend host>
DATABASE_PATH=/data/app.db
```

Generate the encryption key locally and paste it into the host's
secret settings only:

```bash
python3 -c "import base64,os; print(base64.b64encode(os.urandom(32)).decode())"
```

Do not set `GEMINI_API_KEY` for a shared deployment. Friends add
their own key in Settings. Do not set `ALLOW_SHARED_GEMINI_KEY`.

## Frontend build variable

```text
NEXT_PUBLIC_API_URL=https://<backend origin>
```

This is baked into the browser bundle at build time, so rebuild the
frontend after the backend URL is known.

## Before inviting friends

1. Open the frontend URL on a phone.
2. Create a test account and log in again.
3. Import a small .ics file and check TODOs appear.
4. Add a personal Gemini key in Settings and run the connection test.
5. Restart the backend service and confirm data is still there.
6. Send friends the URL and the peer review request.

## Later, if it grows

- Move SQLite to Postgres before many users or paid plans.
- Add email verification and password reset.
- Add backups of the volume or database.
- Consider a custom domain and store distribution after peer review.
