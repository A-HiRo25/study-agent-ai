"""Google integration: OAuth, Calendar one-way sync, Drive export.

Security notes (data handling is the top priority here):

- Disabled unless GOOGLE_CLIENT_ID / GOOGLE_CLIENT_SECRET /
  GOOGLE_REDIRECT_URI are all set. When unset, /google/status says
  ``configured: false`` and every other endpoint returns 503, so the
  rest of the app keeps working.
- Authorization Code flow with PKCE (S256). The ``state`` value is
  random, stored only as a SHA-256 hash, expires in 10 minutes, is
  consumed exactly once (atomic DELETE ... RETURNING), and is bound
  to a random HttpOnly cookie set when the flow starts.
- Scopes are minimal: openid, email, calendar.events, drive.file.
  drive.file only ever touches files this app created.
- All HTTP goes through ``http_request`` below: standard library
  urllib, fixed Google hosts only (SSRF guard), no redirects at all,
  timeout, and a response size cap. Error messages never contain
  tokens or upstream response bodies.
- Access/refresh tokens and the PKCE verifier are encrypted at rest
  through ``app.security.encrypt_secret`` (imported lazily; tests can
  inject ``encrypt_secret`` / ``decrypt_secret`` module attributes).
  If encryption is unavailable the feature fails closed with 503;
  plaintext tokens are never stored.
- The router assumes an authenticated request (session middleware in
  front). ``get_connection()`` already selects the per-user database,
  which is what isolates one user's tokens from another's.

Calendar sync is one-way push of incomplete assignments to the
primary calendar. Event IDs are deterministic per assignment, and a
mapping table keeps the payload hash, so re-running sync creates no
duplicates: unchanged items are skipped, changed items are patched,
done/deleted assignments have their event deleted. Per-item failures
are recorded and the rest still sync; a later run retries.

Drive saving uploads the same JSON as the local export under a fixed
file name (no personal data in the name). Downloading only returns a
preview (row counts); importing needs an explicit confirm call and
then goes through the normal import path in ``app.data_io``.
"""

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from app import clock
from app.db import get_connection

router = APIRouter(prefix="/google", tags=["google"])

SCOPES = (
    "openid",
    "email",
    "https://www.googleapis.com/auth/calendar.events",
    "https://www.googleapis.com/auth/drive.file",
)
AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
REVOKE_URL = "https://oauth2.googleapis.com/revoke"
USERINFO_URL = "https://www.googleapis.com/oauth2/v3/userinfo"
CALENDAR_API = "https://www.googleapis.com/calendar/v3"
DRIVE_API = "https://www.googleapis.com/drive/v3"
DRIVE_UPLOAD_API = "https://www.googleapis.com/upload/drive/v3"
ALLOWED_HOSTS = {
    "accounts.google.com",
    "oauth2.googleapis.com",
    "www.googleapis.com",
}
DRIVE_FILE_NAME = "study-agent-ai-export.json"
STATE_COOKIE = "google_oauth_state"
STATE_TTL_SECONDS = 600
HTTP_TIMEOUT = 15
MAX_RESPONSE_BYTES = 1_000_000
MAX_DRIVE_BYTES = 10 * 1024 * 1024
MAX_SYNC_ITEMS = 1000
NOT_CONFIGURED = "Google integration is not set up on this server."
NOT_CONNECTED = "Google account is not connected."

# Injectable for tests; when None, app.security is imported lazily.
encrypt_secret = None
decrypt_secret = None

# Locks are per user database: one user's slow sync or token
# refresh must not block every other user.
_locks_guard = threading.Lock()
_locks: dict[tuple[str, str], threading.Lock] = {}


def _user_lock(conn, kind: str) -> threading.Lock:
    try:
        rows = conn.execute("PRAGMA database_list").fetchall()
        path = str(rows[0][2]) if rows else ""
    except Exception:
        path = ""
    with _locks_guard:
        if len(_locks) > 1000:
            for key in [k for k, v in _locks.items() if not v.locked()]:
                del _locks[key]
        return _locks.setdefault((kind, path), threading.Lock())


class GoogleError(Exception):
    """Safe error; the message can be shown to the user."""

    def __init__(self, message: str, status_code: int = 502):
        super().__init__(message)
        self.status_code = status_code


class GoogleHttpError(GoogleError):
    """Upstream HTTP failure. Carries only the status code."""

    def __init__(self, status: int | None, error_code: str | None = None):
        self.status = status
        # Only a whitelisted OAuth error code is kept (see _oauth_error).
        self.error_code = error_code
        if status is None:
            message = "Could not connect to Google."
        else:
            message = f"Google request failed ({status})."
        super().__init__(message, status_code=502)


# ---------------------------------------------------------------------------
# Encryption (fail closed)
# ---------------------------------------------------------------------------

def _crypto():
    enc, dec = encrypt_secret, decrypt_secret
    if enc is None or dec is None:
        try:
            from app.security import decrypt_secret as dec_impl
            from app.security import encrypt_secret as enc_impl
        except Exception:
            raise GoogleError(
                "Secret encryption is not set up on this server.",
                status_code=503,
            ) from None
        enc = enc or enc_impl
        dec = dec or dec_impl
    return enc, dec


def _encrypt(plain: str, context: str = "") -> str:
    enc, _ = _crypto()
    try:
        # app.security binds the ciphertext to its purpose (AAD).
        cipher = enc(plain, context)
    except TypeError:
        cipher = enc(plain)
    except Exception:
        raise GoogleError("Secret encryption failed.", status_code=503) from None
    if not isinstance(cipher, str) or not cipher or cipher == plain:
        raise GoogleError("Secret encryption failed.", status_code=503)
    return cipher


def _decrypt(cipher: str, context: str = "") -> str:
    _, dec = _crypto()
    try:
        try:
            plain = dec(cipher, context)
        except TypeError:
            plain = dec(cipher)
    except Exception:
        raise GoogleError(
            "Stored Google credentials cannot be read. Reconnect Google.",
            status_code=409,
        ) from None
    if not isinstance(plain, str) or not plain:
        raise GoogleError(
            "Stored Google credentials cannot be read. Reconnect Google.",
            status_code=409,
        )
    return plain


def encryption_ready() -> bool:
    try:
        _crypto()
        return True
    except GoogleError:
        return False


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

def _config() -> dict | None:
    client_id = os.environ.get("GOOGLE_CLIENT_ID", "").strip()
    client_secret = os.environ.get("GOOGLE_CLIENT_SECRET", "").strip()
    redirect_uri = os.environ.get("GOOGLE_REDIRECT_URI", "").strip()
    if not client_id or not client_secret or not redirect_uri:
        return None
    for value in (client_id, client_secret):
        if len(value) > 512 or any(ord(ch) <= 32 for ch in value):
            return None
    parsed = urllib.parse.urlparse(redirect_uri)
    host = (parsed.hostname or "").lower()
    is_local = host in ("localhost", "127.0.0.1", "::1")
    if parsed.fragment or not host:
        return None
    if parsed.scheme != "https" and not (parsed.scheme == "http" and is_local):
        return None
    return {
        "client_id": client_id,
        "client_secret": client_secret,
        "redirect_uri": redirect_uri,
        "cookie_secure": parsed.scheme == "https",
    }


def _require_config() -> dict:
    config = _config()
    if config is None:
        raise GoogleError(NOT_CONFIGURED, status_code=503)
    return config


# ---------------------------------------------------------------------------
# Tables
# ---------------------------------------------------------------------------

def ensure_tables(conn) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS google_oauth_tokens (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            access_token_enc TEXT,
            refresh_token_enc TEXT,
            scope TEXT NOT NULL DEFAULT '',
            expires_at TEXT,
            google_sub TEXT,
            email TEXT,
            needs_reconnect INTEGER NOT NULL DEFAULT 0,
            updated_at TEXT NOT NULL DEFAULT (datetime('now'))
        );
        CREATE TABLE IF NOT EXISTS google_oauth_states (
            state_hash TEXT PRIMARY KEY,
            code_verifier_enc TEXT NOT NULL,
            cookie_hash TEXT NOT NULL,
            expires_at TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT (datetime('now'))
        );
        CREATE TABLE IF NOT EXISTS google_calendar_events (
            assignment_id INTEGER PRIMARY KEY,
            google_event_id TEXT NOT NULL,
            account_sub TEXT,
            payload_hash TEXT NOT NULL,
            last_synced_at TEXT,
            last_error TEXT
        );
        CREATE TABLE IF NOT EXISTS google_sync_state (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );
        """
    )


def _state_get(conn, key: str) -> str | None:
    row = conn.execute(
        "SELECT value FROM google_sync_state WHERE key = ?", (key,)
    ).fetchone()
    return row[0] if row else None


def _state_set(conn, key: str, value: str | None) -> None:
    if value is None:
        conn.execute("DELETE FROM google_sync_state WHERE key = ?", (key,))
    else:
        conn.execute(
            "INSERT INTO google_sync_state (key, value) VALUES (?, ?)"
            " ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )


# ---------------------------------------------------------------------------
# HTTP (fixed hosts, no redirects, capped)
# ---------------------------------------------------------------------------

class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None  # 3xx becomes an HTTPError, handled by the caller


def _http_request(method, url, headers=None, body=None,
                  max_bytes=MAX_RESPONSE_BYTES):
    """One request to a fixed Google host. Returns (status, bytes).

    HTTP error statuses are returned, not raised, so callers can
    branch on 404/409/410. Network failures raise GoogleHttpError.
    """
    parsed = urllib.parse.urlparse(url)
    if (
        parsed.scheme != "https"
        or parsed.hostname not in ALLOWED_HOSTS
        or parsed.username or parsed.password
        or parsed.port not in (None, 443)
    ):
        raise GoogleError("Refused a request to an unexpected host.",
                          status_code=500)
    request = urllib.request.Request(
        url, data=body, headers=headers or {}, method=method
    )
    opener = urllib.request.build_opener(_NoRedirect)
    try:
        with opener.open(request, timeout=HTTP_TIMEOUT) as response:
            raw = response.read(max_bytes + 1)
            status = response.status
    except urllib.error.HTTPError as exc:
        try:
            raw = exc.read(max_bytes + 1)
        except Exception:
            raw = b""
        status = exc.code
    except (urllib.error.URLError, TimeoutError, OSError):
        raise GoogleHttpError(None) from None
    if len(raw) > max_bytes:
        raise GoogleError("Google returned an oversized response.")
    return status, raw


# Tests monkeypatch this name to fake all Google traffic.
http_request = _http_request


_OAUTH_ERRORS = {
    "invalid_grant", "invalid_client", "invalid_request",
    "unauthorized_client", "unsupported_grant_type", "invalid_scope",
}


def _oauth_error_code(raw: bytes) -> str | None:
    try:
        data = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return None
    code = data.get("error") if isinstance(data, dict) else None
    return code if code in _OAUTH_ERRORS else None


def _json_response(status: int, raw: bytes) -> dict:
    if status >= 300:
        raise GoogleHttpError(status, _oauth_error_code(raw))
    try:
        data = json.loads(raw.decode("utf-8")) if raw else {}
    except (ValueError, UnicodeDecodeError, RecursionError):
        raise GoogleError("Google returned an unreadable answer.") from None
    if not isinstance(data, dict):
        raise GoogleError("Google returned an unreadable answer.")
    return data


def _api(method, url, access_token, payload=None, max_bytes=MAX_RESPONSE_BYTES):
    headers = {"Authorization": f"Bearer {access_token}"}
    body = None
    if payload is not None:
        body = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    status, raw = http_request(method, url, headers, body,
                               max_bytes=max_bytes)
    return status, raw


# ---------------------------------------------------------------------------
# OAuth flow
# ---------------------------------------------------------------------------

def make_pkce_pair() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(64)  # 86 chars, RFC 7636 range
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def start_authorization(conn, now: datetime | None = None) -> tuple[str, str]:
    """Create state + PKCE verifier. Return (authorization_url, cookie)."""
    config = _require_config()
    ensure_tables(conn)
    now = now or clock.now_jst()
    verifier, challenge = make_pkce_pair()
    state = secrets.token_urlsafe(32)
    cookie_value = secrets.token_urlsafe(32)
    conn.execute(
        "DELETE FROM google_oauth_states WHERE expires_at <= ?",
        (now.isoformat(),),
    )
    # Cap active states so repeated starts cannot bloat the DB.
    conn.execute(
        "DELETE FROM google_oauth_states WHERE state_hash IN"
        " (SELECT state_hash FROM google_oauth_states"
        "  ORDER BY expires_at DESC LIMIT -1 OFFSET 9)"
    )
    conn.execute(
        "INSERT INTO google_oauth_states"
        " (state_hash, code_verifier_enc, cookie_hash, expires_at)"
        " VALUES (?, ?, ?, ?)",
        (
            _hash(state),
            _encrypt(verifier, "google_pkce_verifier"),
            _hash(cookie_value),
            (now + timedelta(seconds=STATE_TTL_SECONDS)).isoformat(),
        ),
    )
    params = {
        "client_id": config["client_id"],
        "redirect_uri": config["redirect_uri"],
        "response_type": "code",
        "scope": " ".join(SCOPES),
        "state": state,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "access_type": "offline",
        # Ask for consent so a refresh token is issued even when the
        # user reconnects after disconnecting.
        "prompt": "consent",
    }
    url = AUTH_URL + "?" + urllib.parse.urlencode(params)
    return url, cookie_value


def _token_request(form: dict) -> dict:
    body = urllib.parse.urlencode(form).encode("utf-8")
    status, raw = http_request(
        "POST", TOKEN_URL,
        {"Content-Type": "application/x-www-form-urlencoded"}, body,
    )
    return _json_response(status, raw)


def _store_tokens(conn, token_data: dict, google_sub, email,
                  keep_refresh: str | None = None) -> None:
    access = token_data.get("access_token")
    if not isinstance(access, str) or not access or len(access) > 4096:
        raise GoogleError("Google returned an unreadable answer.")
    refresh = token_data.get("refresh_token")
    if not isinstance(refresh, str) or not refresh:
        refresh = keep_refresh
    if refresh is not None and len(refresh) > 4096:
        raise GoogleError("Google returned an unreadable answer.")
    expires_in = token_data.get("expires_in")
    if not isinstance(expires_in, (int, float)) or not 0 < expires_in <= 86400:
        expires_in = 3600
    # 60 s skew so a token is never used right at its expiry edge.
    expires_at = clock.now_jst() + timedelta(seconds=max(0, expires_in - 60))
    scope = token_data.get("scope")
    conn.execute(
        "INSERT INTO google_oauth_tokens"
        " (id, access_token_enc, refresh_token_enc, scope, expires_at,"
        "  google_sub, email, needs_reconnect, updated_at)"
        " VALUES (1, ?, ?, ?, ?, ?, ?, 0, datetime('now'))"
        " ON CONFLICT(id) DO UPDATE SET"
        "  access_token_enc = excluded.access_token_enc,"
        "  refresh_token_enc = excluded.refresh_token_enc,"
        "  scope = excluded.scope,"
        "  expires_at = excluded.expires_at,"
        "  google_sub = excluded.google_sub,"
        "  email = excluded.email,"
        "  needs_reconnect = 0,"
        "  updated_at = excluded.updated_at",
        (
            _encrypt(access, "google_access_token"),
            _encrypt(refresh, "google_refresh_token") if refresh else None,
            scope if isinstance(scope, str) else "",
            expires_at.isoformat(),
            google_sub,
            email,
        ),
    )


def _revoke_best_effort(token: str) -> None:
    try:
        body = urllib.parse.urlencode({"token": token}).encode("utf-8")
        http_request(
            "POST", REVOKE_URL,
            {"Content-Type": "application/x-www-form-urlencoded"}, body,
        )
    except Exception:
        pass  # local deletion still happens; never block on Google


def complete_authorization(conn, code: str, state: str,
                           cookie_value: str | None,
                           now: datetime | None = None) -> dict:
    """Validate state, exchange the code, store encrypted tokens."""
    config = _require_config()
    ensure_tables(conn)
    now = now or clock.now_jst()
    if not code or len(code) > 2048 or not state or len(state) > 256:
        raise GoogleError("Google sign-in failed. Please try again.",
                          status_code=400)
    # Consume the state atomically: it can never be replayed, even
    # by two callback requests racing each other.
    row = conn.execute(
        "DELETE FROM google_oauth_states WHERE state_hash = ?"
        " RETURNING code_verifier_enc, cookie_hash, expires_at",
        (_hash(state),),
    ).fetchone()
    if row is None:
        raise GoogleError("Google sign-in expired. Please try again.",
                          status_code=400)
    # Commit the consumption immediately: a failed validation or a
    # failed token exchange must not let the caller's rollback
    # resurrect this one-time state.
    conn.commit()
    verifier_enc, cookie_hash, expires_at = row
    try:
        expired = clock.parse_iso(expires_at) <= now
    except (ValueError, OverflowError, TypeError):
        expired = True
    if expired:
        raise GoogleError("Google sign-in expired. Please try again.",
                          status_code=400)
    if not cookie_value or not hmac.compare_digest(
        _hash(cookie_value), cookie_hash
    ):
        raise GoogleError("Google sign-in failed. Please try again.",
                          status_code=400)
    token_data = _token_request({
        "client_id": config["client_id"],
        "client_secret": config["client_secret"],
        "code": code,
        "code_verifier": _decrypt(verifier_enc, "google_pkce_verifier"),
        "grant_type": "authorization_code",
        "redirect_uri": config["redirect_uri"],
    })
    access = token_data.get("access_token")
    if not isinstance(access, str) or not access:
        raise GoogleError("Google returned an unreadable answer.")
    # Identify the account by its stable subject id, not the email.
    try:
        status, raw = http_request(
            "GET", USERINFO_URL, {"Authorization": f"Bearer {access}"}, None
        )
        userinfo = _json_response(status, raw)
    except GoogleError:
        refresh = token_data.get("refresh_token")
        _revoke_best_effort(refresh if isinstance(refresh, str) else access)
        raise
    google_sub = userinfo.get("sub")
    email = userinfo.get("email")
    if not isinstance(google_sub, str) or not google_sub:
        refresh = token_data.get("refresh_token")
        _revoke_best_effort(refresh if isinstance(refresh, str) else access)
        raise GoogleError("Google returned an unreadable answer.")
    if not isinstance(email, str) or len(email) > 320:
        email = None
    granted = token_data.get("scope")
    required = {SCOPES[2], SCOPES[3]}  # calendar.events, drive.file
    if True:
        # Fail closed: a missing scope field is not proof that the
        # required scopes were granted.
        if not isinstance(granted, str) or \
                not required <= set(granted.split()):
            # Granular consent was declined; do not keep a
            # half-working connection.
            refresh = token_data.get("refresh_token")
            _revoke_best_effort(
                refresh if isinstance(refresh, str) else access)
            raise GoogleError(
                "Google permissions were not fully granted. "
                "Please try again and allow calendar and Drive access.",
                status_code=400,
            )
    try:
        with _user_lock(conn, "refresh"):
            _store_tokens(conn, token_data, google_sub, email)
    except Exception:
        refresh = token_data.get("refresh_token")
        _revoke_best_effort(refresh if isinstance(refresh, str) else access)
        raise
    return {"connected": True, "email": email}


def _token_row(conn):
    ensure_tables(conn)
    return conn.execute(
        "SELECT access_token_enc, refresh_token_enc, expires_at,"
        " google_sub, email, needs_reconnect FROM google_oauth_tokens"
        " WHERE id = 1"
    ).fetchone()


def connection_status(conn) -> dict:
    configured = _config() is not None
    status = {
        "configured": configured,
        "connected": False,
        "email": None,
        "needs_reconnect": False,
        "encryption_ready": encryption_ready(),
        "scopes": list(SCOPES),
        "last_calendar_sync_at": None,
        "drive_file_id": None,
    }
    if not configured:
        return status
    row = _token_row(conn)
    if row is not None:
        status["connected"] = bool(row[0] or row[1])
        status["email"] = row[4]
        status["needs_reconnect"] = bool(row[5])
    status["last_calendar_sync_at"] = _state_get(conn, "last_calendar_sync_at")
    drive_id = _state_get(conn, "drive_file_id")
    if drive_id and row is not None and _state_get(conn, "drive_account_sub") == row[3]:
        status["drive_file_id"] = drive_id
    return status


def _valid_access_token(conn) -> tuple[str, str | None]:
    """Return (access_token, google_sub), refreshing when needed."""
    config = _require_config()
    row = _token_row(conn)
    if row is None or not (row[0] or row[1]):
        raise GoogleError(NOT_CONNECTED, status_code=409)
    access_enc, refresh_enc, expires_at, google_sub = row[0], row[1], row[2], row[3]
    if access_enc and expires_at:
        try:
            if clock.parse_iso(expires_at) > clock.now_jst():
                return _decrypt(access_enc, "google_access_token"), google_sub
        except (ValueError, OverflowError, TypeError):
            pass
    if not refresh_enc:
        conn.execute(
            "UPDATE google_oauth_tokens SET needs_reconnect = 1 WHERE id = 1"
        )
        conn.commit()
        raise GoogleError(
            "Google connection expired. Please reconnect.", status_code=409
        )
    with _user_lock(conn, "refresh"):
        # Re-read inside the lock: another thread may have refreshed,
        # disconnected, or reconnected a different account meanwhile.
        row = _token_row(conn)
        if row is None or not (row[0] or row[1]):
            raise GoogleError(NOT_CONNECTED, status_code=409)
        if row[0] and row[2]:
            try:
                if clock.parse_iso(row[2]) > clock.now_jst():
                    return _decrypt(row[0], "google_access_token"), row[3]
            except (ValueError, OverflowError, TypeError):
                pass
        if not row[1]:
            raise GoogleError(
                "Google connection expired. Please reconnect.",
                status_code=409,
            )
        refresh_enc, google_sub = row[1], row[3]
        refresh_plain = _decrypt(refresh_enc, "google_refresh_token")
        try:
            token_data = _token_request({
                "client_id": config["client_id"],
                "client_secret": config["client_secret"],
                "refresh_token": refresh_plain,
                "grant_type": "refresh_token",
            })
        except GoogleHttpError as exc:
            if exc.error_code == "invalid_grant":
                # Refresh token revoked/expired: stop retrying and
                # ask the user to reconnect. Clear stored tokens.
                conn.execute(
                    "UPDATE google_oauth_tokens SET access_token_enc = NULL,"
                    " refresh_token_enc = NULL, needs_reconnect = 1"
                    " WHERE id = 1"
                )
                conn.commit()
                raise GoogleError(
                    "Google connection expired. Please reconnect.",
                    status_code=409,
                ) from None
            raise
        # Compare-and-swap guard (multi-worker): if the account was
        # disconnected or switched while Google answered, do not
        # resurrect it. Commit first to leave any read snapshot.
        conn.commit()
        current = _token_row(conn)
        if current is None or current[1] != refresh_enc:
            access = token_data.get("access_token")
            if isinstance(access, str) and access:
                _revoke_best_effort(access)
            raise GoogleError(NOT_CONNECTED, status_code=409)
        # Google usually omits refresh_token on refresh; keep the old.
        _store_tokens(conn, token_data, google_sub, row[4] if row else None,
                      keep_refresh=refresh_plain)
        conn.commit()
        return _decrypt(_token_row(conn)[0], "google_access_token"), google_sub


def disconnect(conn) -> dict:
    with _user_lock(conn, "refresh"):
        return _disconnect_locked(conn)


def _disconnect_locked(conn) -> dict:
    ensure_tables(conn)
    row = _token_row(conn)
    if row is not None:
        for cipher, context in (
            (row[1], "google_refresh_token"),
            (row[0], "google_access_token"),
        ):
            if cipher:
                try:
                    _revoke_best_effort(_decrypt(cipher, context))
                except GoogleError:
                    continue
    conn.execute("DELETE FROM google_oauth_tokens WHERE id = 1")
    conn.execute("DELETE FROM google_oauth_states")
    # Calendar mapping / Drive file id stay, but they are keyed by
    # account subject, so a different account never reuses them.
    return {"connected": False}


# ---------------------------------------------------------------------------
# Calendar sync (one-way push, idempotent)
# ---------------------------------------------------------------------------

def _event_id_for(assignment_id: int) -> str:
    """Deterministic Google event id (base32hex charset a-v, 0-9).

    Re-creating after a timeout or a lost mapping hits the same id
    and returns 409 instead of making a duplicate event.
    """
    digest = hashlib.sha256(f"study-agent-ai:assignment:{assignment_id}".encode())
    encoded = base64.b32hexencode(digest.digest()).decode("ascii").lower()
    return "studyagent" + encoded.rstrip("=")[:40]


def _event_payload(row) -> dict:
    due = clock.parse_iso(row["due_at"])
    subject = row["subject_name"]
    description = "Deadline from study-agent-ai."
    if subject:
        description = f"{subject}\n{description}"
    return {
        "id": _event_id_for(row["id"]),
        "summary": row["title"][:500],
        "description": description[:1000],
        "start": {"dateTime": due.isoformat(), "timeZone": "Asia/Tokyo"},
        "end": {
            "dateTime": (due + timedelta(minutes=30)).isoformat(),
            "timeZone": "Asia/Tokyo",
        },
        "reminders": {"useDefault": False},
        "extendedProperties": {
            "private": {"study_agent_assignment_id": str(row["id"])}
        },
    }


def _payload_hash(payload: dict) -> str:
    canonical = json.dumps(payload, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _event_url(event_id: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,1024}", event_id):
        raise GoogleError("Stored calendar event id is not valid.",
                          status_code=500)
    return f"{CALENDAR_API}/calendars/primary/events/{event_id}"


def _create_or_adopt(access: str, payload: dict) -> None:
    status, raw = _api(
        "POST", f"{CALENDAR_API}/calendars/primary/events", access, payload
    )
    if status < 300:
        return
    if status == 409:
        # Same deterministic id already exists (earlier create whose
        # response was lost, or a deleted tombstone). Patch it back
        # to the wanted state instead of creating a duplicate.
        adopt = {**payload, "status": "confirmed"}
        status, raw = _api("PATCH", _event_url(payload["id"]), access, adopt)
        if status < 300:
            return
    raise GoogleHttpError(status, _oauth_error_code(raw))


def _push_event(access: str, payload: dict, existing_id: str | None) -> None:
    if existing_id is None:
        _create_or_adopt(access, payload)
        return
    status, raw = _api("PATCH", _event_url(existing_id), access, payload)
    if status < 300:
        return
    if status in (404, 410):
        # Deleted on Google's side: recreate under the same id.
        _create_or_adopt(access, payload)
        return
    raise GoogleHttpError(status, _oauth_error_code(raw))


def sync_calendar(conn) -> dict:
    """Push incomplete assignments; delete events for the rest.

    Returns counts plus per-item errors. One failing item never
    stops the others, and its mapping keeps the old hash so the
    next run retries it.
    """
    lock = _user_lock(conn, "sync")
    if not lock.acquire(blocking=False):
        raise GoogleError("Calendar sync is already running.",
                          status_code=409)
    try:
        return _sync_calendar_locked(conn)
    finally:
        lock.release()


def _sync_calendar_locked(conn) -> dict:
    ensure_tables(conn)
    access, google_sub = _valid_access_token(conn)
    rows = conn.execute(
        "SELECT a.id, a.title, a.due_at, a.status, s.name AS subject_name"
        " FROM assignments a LEFT JOIN subjects s ON s.id = a.subject_id"
        " WHERE a.status != 'done' ORDER BY a.due_at ASC, a.id ASC"
        " LIMIT ?",
        (MAX_SYNC_ITEMS + 1,),
    ).fetchall()
    truncated = len(rows) > MAX_SYNC_ITEMS
    rows = rows[:MAX_SYNC_ITEMS]
    # All incomplete ids, so the cleanup below never deletes events
    # of assignments that were merely beyond this run's limit.
    incomplete_ids = {
        row[0] for row in conn.execute(
            "SELECT id FROM assignments WHERE status != 'done'")
    }
    mapping = {
        row[0]: row
        for row in conn.execute(
            "SELECT assignment_id, google_event_id, account_sub,"
            " payload_hash FROM google_calendar_events"
        )
    }
    result = {"created": 0, "updated": 0, "deleted": 0,
              "unchanged": 0, "errors": [], "truncated": truncated}
    # Wall-clock budget + commit between items: a slow upstream
    # must not hold a worker thread or the SQLite write lock for
    # the whole run. The next sync continues where this stopped.
    deadline = time.monotonic() + 180
    conn.commit()
    for row in rows:
        if time.monotonic() > deadline:
            result["truncated"] = True
            break
        assignment_id = row["id"]
        try:
            payload = _event_payload(row)
        except (ValueError, OverflowError, TypeError):
            result["errors"].append(
                {"assignment_id": assignment_id,
                 "error": "Deadline date is not valid."}
            )
            continue
        digest = _payload_hash(payload)
        existing = mapping.get(assignment_id)
        same_account = existing is not None and existing[2] == google_sub
        if same_account and existing[3] == digest:
            result["unchanged"] += 1
            continue
        try:
            _push_event(access, payload,
                        existing[1] if same_account else None)
        except GoogleError as exc:
            conn.execute(
                "INSERT INTO google_calendar_events"
                " (assignment_id, google_event_id, account_sub,"
                "  payload_hash, last_error)"
                " VALUES (?, ?, ?, ?, ?)"
                " ON CONFLICT(assignment_id) DO UPDATE SET"
                "  last_error = excluded.last_error",
                (assignment_id, payload["id"], google_sub, "", str(exc)),
            )
            result["errors"].append(
                {"assignment_id": assignment_id, "error": str(exc)}
            )
            continue
        conn.execute(
            "INSERT INTO google_calendar_events"
            " (assignment_id, google_event_id, account_sub, payload_hash,"
            "  last_synced_at, last_error)"
            " VALUES (?, ?, ?, ?, ?, NULL)"
            " ON CONFLICT(assignment_id) DO UPDATE SET"
            "  google_event_id = excluded.google_event_id,"
            "  account_sub = excluded.account_sub,"
            "  payload_hash = excluded.payload_hash,"
            "  last_synced_at = excluded.last_synced_at,"
            "  last_error = NULL",
            (assignment_id, payload["id"], google_sub, digest,
             clock.now_jst().isoformat()),
        )
        result["updated" if same_account and existing[3] else "created"] += 1
    # Events whose assignment is done or gone get deleted. Mappings
    # from another account are just dropped (that calendar is not
    # ours to edit anymore).
    conn.commit()
    for assignment_id, existing in mapping.items():
        if time.monotonic() > deadline:
            result["truncated"] = True
            break
        if assignment_id in incomplete_ids:
            continue
        if existing[2] != google_sub:
            conn.execute(
                "DELETE FROM google_calendar_events WHERE assignment_id = ?",
                (assignment_id,),
            )
            continue
        try:
            status, raw = _api("DELETE", _event_url(existing[1]), access)
            if status >= 300 and status not in (404, 410):
                raise GoogleHttpError(status, _oauth_error_code(raw))
        except GoogleError as exc:
            conn.execute(
                "UPDATE google_calendar_events SET last_error = ?"
                " WHERE assignment_id = ?",
                (str(exc), assignment_id),
            )
            result["errors"].append(
                {"assignment_id": assignment_id, "error": str(exc)}
            )
            continue
        conn.execute(
            "DELETE FROM google_calendar_events WHERE assignment_id = ?",
            (assignment_id,),
        )
        result["deleted"] += 1
    _state_set(conn, "last_calendar_sync_at", clock.now_jst().isoformat())
    return result


# ---------------------------------------------------------------------------
# Drive export / import preview
# ---------------------------------------------------------------------------

def build_export(conn) -> dict:
    """Same shape as app.data_io export, built on this connection.

    Secret settings never travel; only plain app settings do.
    """
    from app.data_io import TABLES, _is_secret_key
    from app.settings import DEFAULTS

    data: dict = {"version": 1, "exported_at": clock.now_jst().isoformat()}
    for table in TABLES:
        rows = conn.execute(f"SELECT * FROM {table} ORDER BY id").fetchall()
        data[table] = [dict(row) for row in rows]
    settings = {}
    for key, value in conn.execute("SELECT key, value FROM settings"):
        if key not in DEFAULTS or _is_secret_key(key):
            continue
        try:
            settings[key] = json.loads(value)
        except (ValueError, TypeError):
            continue
    data["settings"] = settings
    return data


def _multipart_body(metadata: dict, content: bytes) -> tuple[bytes, str]:
    boundary = "study-agent-" + secrets.token_hex(16)
    head = (
        f"--{boundary}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n"
        + json.dumps(metadata)
        + f"\r\n--{boundary}\r\nContent-Type: application/json\r\n\r\n"
    ).encode("utf-8")
    tail = f"\r\n--{boundary}--\r\n".encode("utf-8")
    return head + content + tail, f"multipart/related; boundary={boundary}"


_FILE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{10,128}$")


def _check_file_id(file_id: str) -> str:
    if not isinstance(file_id, str) or not _FILE_ID_RE.fullmatch(file_id):
        raise GoogleError("Drive file id is not valid.", status_code=422)
    return file_id


def upload_export_to_drive(conn) -> dict:
    ensure_tables(conn)
    access, google_sub = _valid_access_token(conn)
    content = json.dumps(build_export(conn), ensure_ascii=False).encode("utf-8")
    if len(content) > MAX_DRIVE_BYTES:
        raise GoogleError("Export is too large to save to Drive.",
                          status_code=413)
    metadata = {"name": DRIVE_FILE_NAME, "mimeType": "application/json"}
    body, content_type = _multipart_body(metadata, content)
    headers = {"Authorization": f"Bearer {access}",
               "Content-Type": content_type}
    known_id = _state_get(conn, "drive_file_id")
    if known_id and _state_get(conn, "drive_account_sub") != google_sub:
        known_id = None
    status, raw = 404, b""
    if known_id and _FILE_ID_RE.fullmatch(known_id):
        status, raw = http_request(
            "PATCH",
            f"{DRIVE_UPLOAD_API}/files/{known_id}?uploadType=multipart",
            headers, body,
        )
    if status in (404, 410):
        status, raw = http_request(
            "POST", f"{DRIVE_UPLOAD_API}/files?uploadType=multipart",
            headers, body,
        )
    data = _json_response(status, raw)
    file_id = data.get("id")
    if not isinstance(file_id, str) or not _FILE_ID_RE.fullmatch(file_id):
        raise GoogleError("Google returned an unreadable answer.")
    _state_set(conn, "drive_file_id", file_id)
    _state_set(conn, "drive_account_sub", google_sub)
    _state_set(conn, "last_drive_upload_at", clock.now_jst().isoformat())
    return {"file_id": file_id, "name": DRIVE_FILE_NAME,
            "size": len(content)}


def list_drive_exports(conn) -> list[dict]:
    ensure_tables(conn)
    access, _sub = _valid_access_token(conn)
    query = urllib.parse.urlencode({
        "q": f"name = '{DRIVE_FILE_NAME}' and trashed = false",
        "fields": "files(id,name,mimeType,size,modifiedTime)",
        "pageSize": "20",
        "orderBy": "modifiedTime desc",
    })
    status, raw = _api("GET", f"{DRIVE_API}/files?{query}", access)
    data = _json_response(status, raw)
    files = data.get("files")
    if not isinstance(files, list):
        raise GoogleError("Google returned an unreadable answer.")
    out = []
    for item in files[:20]:
        if not isinstance(item, dict):
            continue
        file_id = item.get("id")
        if not isinstance(file_id, str) or not _FILE_ID_RE.fullmatch(file_id):
            continue
        out.append({
            "file_id": file_id,
            "name": DRIVE_FILE_NAME,
            "modified_time": item.get("modifiedTime")
            if isinstance(item.get("modifiedTime"), str) else None,
            "size": item.get("size")
            if isinstance(item.get("size"), (str, int)) else None,
        })
    return out


def validate_export_payload(data) -> dict:
    """Check a downloaded export before it may reach the import path."""
    from app.data_io import MAX_ROWS, TABLES

    if not isinstance(data, dict) or data.get("version") != 1:
        raise GoogleError("This file is not a supported export.",
                          status_code=422)
    counts = {}
    for table in TABLES:
        rows = data.get(table, [])
        if not isinstance(rows, list) or len(rows) > MAX_ROWS:
            raise GoogleError("This file is not a supported export.",
                              status_code=422)
        if any(not isinstance(row, dict) for row in rows):
            raise GoogleError("This file is not a supported export.",
                              status_code=422)
        counts[table] = len(rows)
    settings = data.get("settings", {})
    if not isinstance(settings, dict):
        raise GoogleError("This file is not a supported export.",
                          status_code=422)
    from app.data_io import _is_secret_key
    from app.settings import DEFAULTS

    if any(key not in DEFAULTS or _is_secret_key(key) for key in settings):
        raise GoogleError("This file is not a supported export.",
                          status_code=422)
    counts["settings"] = len(settings)
    return counts


def _download_export_with_meta(conn, file_id: str) -> tuple[dict, dict]:
    """Download + validate. Returns (payload, drive metadata)."""
    ensure_tables(conn)
    file_id = _check_file_id(file_id)
    access, _sub = _valid_access_token(conn)
    query = urllib.parse.urlencode(
        {"fields": "id,name,mimeType,size,modifiedTime,md5Checksum"}
    )
    status, raw = _api("GET", f"{DRIVE_API}/files/{file_id}?{query}", access)
    meta = _json_response(status, raw)
    if meta.get("mimeType") != "application/json":
        raise GoogleError("This file is not a supported export.",
                          status_code=422)
    size = meta.get("size")
    if isinstance(size, str) and size.isdigit() and int(size) > MAX_DRIVE_BYTES:
        raise GoogleError("This file is too large.", status_code=413)
    status, raw = _api(
        "GET", f"{DRIVE_API}/files/{file_id}?alt=media", access,
        max_bytes=MAX_DRIVE_BYTES,
    )
    if status >= 300:
        raise GoogleHttpError(status, _oauth_error_code(raw))
    expected_md5 = meta.get("md5Checksum")
    if isinstance(expected_md5, str) and expected_md5:
        if hashlib.md5(raw).hexdigest().lower() != expected_md5.lower():
            raise GoogleError(
                "The Drive file changed. Preview it again.",
                status_code=409)
    try:
        data = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError, RecursionError):
        raise GoogleError("This file is not a supported export.",
                          status_code=422) from None
    validate_export_payload(data)
    return data, meta


def download_export(conn, file_id: str) -> dict:
    """Download + validate. Returns the payload; writes nothing."""
    data, _meta = _download_export_with_meta(conn, file_id)
    return data


def preview_drive_export(conn, file_id: str) -> dict:
    data, meta = _download_export_with_meta(conn, file_id)
    exported_at = data.get("exported_at")
    md5 = meta.get("md5Checksum")
    modified = meta.get("modifiedTime")
    return {
        "file_id": file_id,
        "counts": validate_export_payload(data),
        "exported_at": exported_at
        if isinstance(exported_at, str) and len(exported_at) <= 64 else None,
        # Pass md5_checksum back to /drive/import so the file that
        # gets imported is the file that was previewed.
        "md5_checksum": md5 if isinstance(md5, str) else None,
        "modified_time": modified if isinstance(modified, str) else None,
    }


# ---------------------------------------------------------------------------
# Router (authenticated requests only; see module docstring)
# ---------------------------------------------------------------------------

def _raise_http(exc: GoogleError):
    raise HTTPException(status_code=exc.status_code, detail=str(exc)) from None


@router.get("/status")
def google_status() -> dict:
    with get_connection() as conn:
        ensure_tables(conn)
        return connection_status(conn)


@router.post("/auth/start")
def google_auth_start() -> JSONResponse:
    try:
        with get_connection() as conn:
            url, cookie_value = start_authorization(conn)
            secure = _require_config()["cookie_secure"]
    except GoogleError as exc:
        _raise_http(exc)
    response = JSONResponse({"authorization_url": url})
    response.set_cookie(
        STATE_COOKIE, cookie_value, max_age=STATE_TTL_SECONDS,
        httponly=True, secure=secure, samesite="lax",
        path="/google/auth/callback",
    )
    return response


@router.get("/auth/callback")
def google_auth_callback(request: Request, code: str = "",
                         state: str = "", error: str = "") -> JSONResponse:
    # ``error`` from Google is never echoed back.
    try:
        if error:
            raise GoogleError(
                "Google sign-in was cancelled or failed.", status_code=400
            )
        with get_connection() as conn:
            result = complete_authorization(
                conn, code, state, request.cookies.get(STATE_COOKIE)
            )
    except GoogleError as exc:
        response = JSONResponse(
            {"detail": str(exc)}, status_code=exc.status_code
        )
    else:
        response = JSONResponse(result)
    config = _config()
    response.delete_cookie(
        STATE_COOKIE, path="/google/auth/callback",
        secure=bool(config and config["cookie_secure"]),
        httponly=True, samesite="lax",
    )
    return response


@router.post("/disconnect")
def google_disconnect() -> dict:
    try:
        _require_config()
        with get_connection() as conn:
            return disconnect(conn)
    except GoogleError as exc:
        _raise_http(exc)


@router.post("/calendar/sync")
def google_calendar_sync() -> dict:
    try:
        with get_connection() as conn:
            return sync_calendar(conn)
    except GoogleError as exc:
        _raise_http(exc)


@router.post("/drive/upload")
def google_drive_upload() -> dict:
    try:
        with get_connection() as conn:
            return upload_export_to_drive(conn)
    except GoogleError as exc:
        _raise_http(exc)


@router.get("/drive/files")
def google_drive_files() -> dict:
    try:
        with get_connection() as conn:
            return {"files": list_drive_exports(conn)}
    except GoogleError as exc:
        _raise_http(exc)


class DriveFileRequest(BaseModel):
    file_id: str = Field(max_length=128)


class DriveImportRequest(DriveFileRequest):
    confirm: bool = False
    md5_checksum: str = Field(default="", max_length=64)


@router.post("/drive/download-preview")
def google_drive_preview(payload: DriveFileRequest) -> dict:
    try:
        with get_connection() as conn:
            return preview_drive_export(conn, payload.file_id)
    except GoogleError as exc:
        _raise_http(exc)


@router.post("/drive/import")
def google_drive_import(payload: DriveImportRequest) -> dict:
    """Import only after preview + explicit confirm. Never silent."""
    if not payload.confirm:
        raise HTTPException(
            status_code=422,
            detail="Preview the file and confirm before importing.",
        )
    try:
        with get_connection() as conn:
            data, meta = _download_export_with_meta(conn, payload.file_id)
    except GoogleError as exc:
        _raise_http(exc)
    if not payload.md5_checksum or meta.get("md5Checksum") != payload.md5_checksum:
        raise HTTPException(
            status_code=409,
            detail="The Drive file changed since preview. Preview it again.",
        )
    from app.data_io import ImportPayload, import_data

    fields = {
        key: data[key]
        for key in ImportPayload.model_fields
        if key in data
    }
    try:
        parsed = ImportPayload(**fields)
    except Exception:
        raise HTTPException(
            status_code=422, detail="This file is not a supported export."
        ) from None
    return import_data(parsed)
