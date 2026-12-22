"""Accounts, sessions, audit log, and per-user database routing.

Modes:
- Local single-user mode: no account exists yet and AUTH_REQUIRED
  is not "1". No login is needed. This is only safe on localhost
  (or a private network you fully trust); anyone who can reach the
  port has full access to the data.
- Account mode: at least one account exists, or AUTH_REQUIRED=1.
  Every API except /health, /auth/*, and the token-authenticated
  integration endpoints requires a session cookie.

Storage:
- Central auth DB: <data dir>/auth.db (users, sessions, audit log,
  login attempts, integration token index). Passwords are Argon2id
  hashes; session and integration tokens are SHA-256 hashes only.
- User data: <data dir>/users/<user_id>.db, one file per user.
- The first account inherits the legacy single-user database
  (DB_PATH) once, via the SQLite backup API; the legacy file is
  then emptied so its data is not served again in local mode.
"""

import hashlib
import os
import secrets
import sqlite3
import threading
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from app import db, security

router = APIRouter(prefix="/auth", tags=["auth"])

SESSION_COOKIE = "session"
SESSION_IDLE_SECONDS = 7 * 24 * 3600
SESSION_ABSOLUTE_SECONDS = 30 * 24 * 3600
# Login lockout: after this many failures for one (IP, email) pair
# inside the window, further attempts wait with exponential backoff.
LOGIN_MAX_FAILURES = 5
LOGIN_WINDOW_SECONDS = 15 * 60

_AUTH_SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    email TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    created_at REAL NOT NULL,
    last_seen_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_sessions_user ON sessions(user_id);
CREATE TABLE IF NOT EXISTS auth_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    event TEXT NOT NULL,
    user_id INTEGER,
    ip_hash TEXT,
    detail TEXT
);
CREATE TABLE IF NOT EXISTS login_attempts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at REAL NOT NULL,
    ip_hash TEXT NOT NULL,
    email_hash TEXT NOT NULL,
    success INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_login_attempts_pair
    ON login_attempts(ip_hash, email_hash, created_at);
CREATE INDEX IF NOT EXISTS idx_login_attempts_email
    ON login_attempts(email_hash, created_at);
CREATE INDEX IF NOT EXISTS idx_login_attempts_created
    ON login_attempts(created_at);
CREATE INDEX IF NOT EXISTS idx_audit_log_created
    ON audit_log(created_at);
CREATE TABLE IF NOT EXISTS integration_token_index (
    token_hash TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    connection_id INTEGER NOT NULL,
    created_at TEXT NOT NULL
);
"""

_register_lock = threading.Lock()


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _auth_conn() -> sqlite3.Connection:
    path = db.auth_db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=5000")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA secure_delete=ON")
    has_users = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='users'"
    ).fetchone()
    if has_users is None:
        conn.executescript(_AUTH_SCHEMA)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return conn


def init_auth_db() -> None:
    security.warm_dummy_hash()
    conn = _auth_conn()
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.commit()
    finally:
        conn.close()


def user_count() -> int:
    if not db.auth_db_path().exists():
        return 0
    conn = _auth_conn()
    try:
        return conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
    finally:
        conn.close()


def auth_required() -> bool:
    if security.env_flag("AUTH_REQUIRED"):
        return True
    if not db.auth_db_path().exists():
        return False
    conn = _auth_conn()
    try:
        users = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        if users > 0:
            return True
        # Once an account has existed, deleting the last one must
        # not silently reopen unauthenticated local mode (anyone
        # could then register and take over the instance).
        ever = conn.execute(
            "SELECT value FROM auth_meta WHERE key = 'auth_ever_enabled'"
        ).fetchone()
        return ever is not None
    finally:
        conn.close()


def audit(event: str, user_id: int | None = None, ip: str | None = None,
          detail: str | None = None) -> None:
    """Append to the audit log. Never pass secrets, passwords, or
    tokens as detail. IPs are stored hashed."""
    safe_detail = None
    if detail:
        safe_detail = "".join(
            ch for ch in detail if ch.isprintable()
        )[:200]
    try:
        conn = _auth_conn()
        try:
            conn.execute(
                "INSERT INTO audit_log (created_at, event, user_id, ip_hash, detail)"
                " VALUES (?, ?, ?, ?, ?)",
                (_now_iso(), event, user_id,
                 security.hash_ip(ip) if ip else None, safe_detail),
            )
            cutoff = (datetime.now(timezone.utc)
                      - timedelta(days=365)).isoformat()
            conn.execute(
                "DELETE FROM audit_log WHERE created_at < ?", (cutoff,))
            conn.commit()
        finally:
            conn.close()
        return True
    except Exception:
        return False


def _retry_legacy_wipe() -> None:
    conn = _auth_conn()
    try:
        pending = conn.execute(
            "SELECT value FROM auth_meta WHERE key = 'legacy_wipe_pending'"
        ).fetchone()
    finally:
        conn.close()
    if pending is not None and _wipe_legacy_db():
        conn = _auth_conn()
        try:
            conn.execute(
                "DELETE FROM auth_meta WHERE key = 'legacy_wipe_pending'")
            conn.commit()
        finally:
            conn.close()  # auditing must never break the request itself


def client_ip(request: Request) -> str:
    # X-Forwarded-For is not trusted: without a known proxy setup it
    # is attacker-controlled. Behind a reverse proxy, rate limits
    # and audit IPs will show the proxy address.
    return request.client.host if request.client else "unknown"


# ---------------------------------------------------------------------------
# Sessions
# ---------------------------------------------------------------------------


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def create_session(user_id: int) -> str:
    token = secrets.token_urlsafe(32)  # 256 bits of entropy
    now = time.time()
    conn = _auth_conn()
    try:
        conn.execute(
            "DELETE FROM sessions WHERE created_at < ? OR last_seen_at < ?",
            (now - SESSION_ABSOLUTE_SECONDS, now - SESSION_IDLE_SECONDS),
        )
        conn.execute(
            "INSERT INTO sessions (token_hash, user_id, created_at, last_seen_at)"
            " VALUES (?, ?, ?, ?)",
            (_token_hash(token), user_id, now, now),
        )
        conn.commit()
    finally:
        conn.close()
    return token


def resolve_session(token: str | None) -> int | None:
    """Return the user_id for a session cookie, or None. Enforces
    idle (7 days) and absolute (30 days) expiry."""
    if not token or len(token) > 200:
        return None
    now = time.time()
    conn = _auth_conn()
    try:
        row = conn.execute(
            "SELECT user_id, created_at, last_seen_at FROM sessions"
            " WHERE token_hash = ?",
            (_token_hash(token),),
        ).fetchone()
        if row is None:
            return None
        if (now - row["created_at"] > SESSION_ABSOLUTE_SECONDS
                or now - row["last_seen_at"] > SESSION_IDLE_SECONDS):
            conn.execute(
                "DELETE FROM sessions WHERE token_hash = ?",
                (_token_hash(token),),
            )
            conn.commit()
            return None
        if now - row["last_seen_at"] > 3600:
            conn.execute(
                "UPDATE sessions SET last_seen_at = ? WHERE token_hash = ?",
                (now, _token_hash(token)),
            )
            conn.commit()
        return int(row["user_id"])
    finally:
        conn.close()


def delete_session(token: str | None) -> None:
    if not token:
        return
    conn = _auth_conn()
    try:
        conn.execute(
            "DELETE FROM sessions WHERE token_hash = ?", (_token_hash(token),)
        )
        conn.commit()
    finally:
        conn.close()


def delete_all_sessions(user_id: int, keep_token: str | None = None) -> None:
    conn = _auth_conn()
    try:
        if keep_token:
            conn.execute(
                "DELETE FROM sessions WHERE user_id = ? AND token_hash != ?",
                (user_id, _token_hash(keep_token)),
            )
        else:
            conn.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))
        conn.commit()
    finally:
        conn.close()


def cookie_secure(request: Request) -> bool:
    flag = security.env_flag("COOKIE_SECURE")
    if flag is not None:
        return flag
    if request.url.scheme == "https":
        return True
    # Behind a TLS-terminating proxy the app sees plain http.
    # Default to Secure for non-loopback hosts so the session
    # cookie is never sent over plaintext by accident; a plain
    # http deployment must opt out with COOKIE_SECURE=0.
    host = (request.url.hostname or "").lower()
    return host not in ("localhost", "127.0.0.1", "::1")


def set_session_cookie(response: Response, request: Request, token: str) -> None:
    response.set_cookie(
        SESSION_COOKIE,
        token,
        max_age=SESSION_ABSOLUTE_SECONDS,
        path="/",
        httponly=True,
        secure=cookie_secure(request),
        samesite="lax",
    )


def clear_session_cookie(response: Response, request: Request) -> None:
    response.delete_cookie(
        SESSION_COOKIE, path="/", httponly=True,
        secure=cookie_secure(request), samesite="lax",
    )


# ---------------------------------------------------------------------------
# Integration token index (token hash -> owning user)
# ---------------------------------------------------------------------------


def register_integration_token(token_hash: str, user_id: int,
                               connection_id: int) -> None:
    conn = _auth_conn()
    try:
        conn.execute(
            "INSERT OR REPLACE INTO integration_token_index"
            " (token_hash, user_id, connection_id, created_at)"
            " VALUES (?, ?, ?, ?)",
            (token_hash, user_id, connection_id, _now_iso()),
        )
        conn.commit()
    finally:
        conn.close()


def unregister_integration_token(token_hash: str | None) -> None:
    if not token_hash:
        return
    conn = _auth_conn()
    try:
        conn.execute(
            "DELETE FROM integration_token_index WHERE token_hash = ?",
            (token_hash,),
        )
        conn.commit()
    finally:
        conn.close()


def user_for_integration_token(token: str | None) -> int | None:
    if not token or len(token) > 500:
        return None
    conn = _auth_conn()
    try:
        row = conn.execute(
            "SELECT user_id FROM integration_token_index WHERE token_hash = ?",
            (_token_hash(token),),
        ).fetchone()
        return int(row[0]) if row else None
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Legacy database inheritance (first account only, once)
# ---------------------------------------------------------------------------

_USER_TABLES = (
    "subjects", "assignments", "study_logs", "notifications", "settings",
    "integration_connections", "syllabi", "grade_items", "job_applications",
    "focus_sessions", "app_meta",
)


def _prepare_user_db(user_id: int, inherit_legacy: bool) -> None:
    target = db.user_db_path(user_id)
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(target.parent, 0o700)
    except OSError:
        pass
    copied = False
    if inherit_legacy and db.DB_PATH.exists() and not target.exists():
        tmp = target.with_suffix(".db.tmp")
        src = sqlite3.connect(
            f"file:{quote(str(db.DB_PATH))}?mode=ro", uri=True)
        try:
            dst = sqlite3.connect(tmp)
            try:
                src.backup(dst)
                ok = dst.execute("PRAGMA integrity_check").fetchone()[0]
                if ok != "ok":
                    raise RuntimeError("legacy database copy failed check")
            finally:
                dst.close()
        finally:
            src.close()
        os.chmod(tmp, 0o600)
        os.replace(tmp, target)
        copied = True
    db.init_db(target)
    try:
        os.chmod(target, 0o600)
    except OSError:
        pass
    if copied:
        # Register inherited integration tokens under this user, and
        # encrypt any plain-text webhook secrets/API keys lazily on
        # first use (see integrations/webhooks.py and app/ai.py).
        with db.get_connection(target) as conn:
            rows = conn.execute(
                "SELECT id, token_hash FROM integration_connections"
                " WHERE token_hash IS NOT NULL"
            ).fetchall()
        for row in rows:
            register_integration_token(row[1], user_id, row[0])
        if not _wipe_legacy_db():
            conn = _auth_conn()
            try:
                conn.execute(
                    "INSERT OR REPLACE INTO auth_meta (key, value)"
                    " VALUES ('legacy_wipe_pending', '1')")
                conn.commit()
            finally:
                conn.close()
            audit("legacy_wipe_failed", user_id)


def _wipe_legacy_db() -> bool:
    """Empty the legacy file after inheritance so local mode can
    never serve the migrated data again."""
    try:
        with db.get_connection(db.DB_PATH) as conn:
            existing = {
                row[0]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                )
            }
            for table in _USER_TABLES:
                if table in existing:
                    conn.execute(f"DELETE FROM {table}")
        conn = sqlite3.connect(db.DB_PATH)
        try:
            conn.execute("PRAGMA secure_delete=ON")
            conn.execute("VACUUM")
            conn.commit()
        finally:
            conn.close()
        return True
    except Exception:
        return False


def _retry_legacy_wipe() -> None:
    conn = _auth_conn()
    try:
        pending = conn.execute(
            "SELECT value FROM auth_meta WHERE key = 'legacy_wipe_pending'"
        ).fetchone()
    finally:
        conn.close()
    if pending is not None and _wipe_legacy_db():
        conn = _auth_conn()
        try:
            conn.execute(
                "DELETE FROM auth_meta WHERE key = 'legacy_wipe_pending'")
            conn.commit()
        finally:
            conn.close()


# ---------------------------------------------------------------------------
# API
# ---------------------------------------------------------------------------


class Credentials(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email: str = Field(max_length=254)
    password: str = Field(max_length=512)


class ChangePassword(BaseModel):
    model_config = ConfigDict(extra="forbid")
    current_password: str = Field(max_length=512)
    new_password: str = Field(max_length=512)


class DeleteAccount(BaseModel):
    model_config = ConfigDict(extra="forbid")
    password: str = Field(max_length=512)


def _rate_limit_or_429(bucket: str, key: str) -> None:
    limit, window = security.RATE_LIMITS[bucket]
    retry = security.rate_limiter.check(bucket, key, limit, window)
    if retry is not None:
        raise HTTPException(
            status_code=429,
            detail="Too many requests. Try again later.",
            headers={"Retry-After": str(retry)},
        )


def _require_session(request: Request) -> int:
    user_id = resolve_session(request.cookies.get(SESSION_COOKIE))
    if user_id is None:
        raise HTTPException(status_code=401, detail="Login is required.")
    return user_id


@router.post("/register", status_code=201)
def register(payload: Credentials, request: Request, response: Response):
    ip = client_ip(request)
    _rate_limit_or_429("register", ip)
    email = security.normalize_email(payload.email)
    if email is None:
        raise HTTPException(status_code=422, detail="Email is not valid.")
    problem = security.validate_password(payload.password, email)
    if problem:
        raise HTTPException(status_code=422, detail=problem)
    password_hash = security.hash_password(payload.password)

    with _register_lock:
        conn = _auth_conn()
        try:
            conn.execute("BEGIN IMMEDIATE")
            existing = conn.execute(
                "SELECT id FROM users WHERE email = ?", (email,)
            ).fetchone()
            if existing is not None:
                conn.rollback()
                # Ambiguous on purpose: do not confirm the email
                # is already registered.
                raise HTTPException(
                    status_code=409,
                    detail="Registration could not be completed. "
                           "If you already have an account, log in.",
                )
            is_first = conn.execute(
                "SELECT COUNT(*) FROM users"
            ).fetchone()[0] == 0
            migrated = conn.execute(
                "SELECT value FROM auth_meta WHERE key = 'legacy_migrated'"
            ).fetchone()
            inherit = is_first and migrated is None
            cursor = conn.execute(
                "INSERT INTO users (email, password_hash, created_at)"
                " VALUES (?, ?, ?)",
                (email, password_hash, _now_iso()),
            )
            user_id = int(cursor.lastrowid)
            conn.execute(
                "INSERT OR REPLACE INTO auth_meta (key, value)"
                " VALUES ('auth_ever_enabled', '1')")
            if inherit:
                conn.execute(
                    "INSERT OR REPLACE INTO auth_meta (key, value)"
                    " VALUES ('legacy_migrated', ?)",
                    (str(user_id),),
                )
            conn.commit()
        finally:
            conn.close()
        try:
            _prepare_user_db(user_id, inherit)
        except Exception:
            # Roll the account back so registration can be retried.
            conn = _auth_conn()
            try:
                conn.execute(
                    "DELETE FROM integration_token_index WHERE user_id = ?",
                    (user_id,))
                conn.execute("DELETE FROM users WHERE id = ?", (user_id,))
                if inherit:
                    conn.execute(
                        "DELETE FROM auth_meta WHERE key = 'legacy_migrated'"
                    )
                conn.commit()
            finally:
                conn.close()
            target = db.user_db_path(user_id)
            for suffix in ("", "-wal", "-shm", "-journal"):
                try:
                    os.unlink(str(target) + suffix)
                except FileNotFoundError:
                    pass
            raise HTTPException(
                status_code=500, detail="Registration failed. Try again."
            ) from None

    # Drop any session the browser already had (shared browser).
    delete_session(request.cookies.get(SESSION_COOKIE))
    token = create_session(user_id)
    set_session_cookie(response, request, token)
    audit("register", user_id, ip)
    return {"id": user_id, "email": email}


def _login_lockout_retry(ip_hash: str, email_hash: str) -> int | None:
    now = time.time()
    conn = _auth_conn()
    try:
        rows = conn.execute(
            "SELECT created_at FROM login_attempts"
            " WHERE ip_hash = ? AND email_hash = ? AND success = 0"
            " AND created_at > ? ORDER BY created_at DESC",
            (ip_hash, email_hash, now - LOGIN_WINDOW_SECONDS),
        ).fetchall()
    finally:
        conn.close()
    failures = len(rows)
    if failures >= LOGIN_MAX_FAILURES:
        backoff = min(30 * (2 ** (failures - LOGIN_MAX_FAILURES)), 900)
        wait_until = rows[0][0] + backoff
        if now < wait_until:
            return max(int(wait_until - now) + 1, 1)
    # Per-account ceiling across all IPs (rotating IPs must not give
    # unlimited guesses). The threshold is high so an attacker
    # cannot easily lock the real owner out for long.
    conn = _auth_conn()
    try:
        email_failures = conn.execute(
            "SELECT COUNT(*) FROM login_attempts"
            " WHERE email_hash = ? AND success = 0 AND created_at > ?",
            (email_hash, now - 3600),
        ).fetchone()[0]
    finally:
        conn.close()
    if email_failures >= 50:
        return 900
    return None


def _record_login_attempt(ip_hash: str, email_hash: str, success: bool) -> None:
    conn = _auth_conn()
    try:
        conn.execute(
            "INSERT INTO login_attempts (created_at, ip_hash, email_hash, success)"
            " VALUES (?, ?, ?, ?)",
            (time.time(), ip_hash, email_hash, 1 if success else 0),
        )
        # Keep the table small.
        conn.execute(
            "DELETE FROM login_attempts WHERE created_at < ?",
            (time.time() - 7 * 24 * 3600,),
        )
        conn.commit()
    finally:
        conn.close()


@router.post("/login")
def login(payload: Credentials, request: Request, response: Response):
    ip = client_ip(request)
    _rate_limit_or_429("login_ip", ip)
    email = security.normalize_email(payload.email) or ""
    ip_hash = security.hash_ip(ip)
    email_hash = security.hash_email(email)

    retry = _login_lockout_retry(ip_hash, email_hash)
    if retry is not None:
        raise HTTPException(
            status_code=429,
            detail="Too many failed attempts. Try again later.",
            headers={"Retry-After": str(retry)},
        )

    conn = _auth_conn()
    try:
        row = conn.execute(
            "SELECT id, password_hash FROM users WHERE email = ?", (email,)
        ).fetchone() if email else None
    finally:
        conn.close()

    if row is None:
        security.verify_dummy(payload.password)
        _record_login_attempt(ip_hash, email_hash, False)
        audit("login_failed", None, ip)
        raise HTTPException(
            status_code=401, detail="Email or password is not correct."
        )
    if not security.verify_password(row["password_hash"], payload.password):
        _record_login_attempt(ip_hash, email_hash, False)
        audit("login_failed", int(row["id"]), ip)
        raise HTTPException(
            status_code=401, detail="Email or password is not correct."
        )

    user_id = int(row["id"])
    if security.password_needs_rehash(row["password_hash"]):
        conn = _auth_conn()
        try:
            conn.execute(
                "UPDATE users SET password_hash = ? WHERE id = ?",
                (security.hash_password(payload.password), user_id),
            )
            conn.commit()
        finally:
            conn.close()
    _record_login_attempt(ip_hash, email_hash, True)
    conn = _auth_conn()
    try:
        conn.execute(
            "DELETE FROM login_attempts WHERE ip_hash = ?"
            " AND email_hash = ? AND success = 0",
            (ip_hash, email_hash),
        )
        conn.commit()
    finally:
        conn.close()
    _retry_legacy_wipe()
    # New session on every login (no session fixation).
    delete_session(request.cookies.get(SESSION_COOKIE))
    token = create_session(user_id)
    set_session_cookie(response, request, token)
    audit("login_success", user_id, ip)
    return {"id": user_id, "email": email}


@router.post("/logout")
def logout(request: Request, response: Response):
    token = request.cookies.get(SESSION_COOKIE)
    user_id = resolve_session(token)
    delete_session(token)
    clear_session_cookie(response, request)
    if user_id is not None:
        audit("logout", user_id, client_ip(request))
    return {"ok": True}


@router.get("/status")
def status(request: Request):
    result = me(request)
    return {"auth_required": auth_required(), **result}


@router.get("/me")
def me(request: Request):
    if not auth_required():
        return {"authenticated": False, "local_mode": True, "user": None}
    user_id = resolve_session(request.cookies.get(SESSION_COOKIE))
    if user_id is None:
        return {"authenticated": False, "local_mode": False, "user": None}
    conn = _auth_conn()
    try:
        row = conn.execute(
            "SELECT id, email FROM users WHERE id = ?", (user_id,)
        ).fetchone()
    finally:
        conn.close()
    if row is None:
        return {"authenticated": False, "local_mode": False, "user": None}
    return {
        "authenticated": True,
        "local_mode": False,
        "user": {"id": row["id"], "email": row["email"]},
    }


@router.post("/change-password")
def change_password(payload: ChangePassword, request: Request,
                    response: Response):
    user_id = _require_session(request)
    _rate_limit_or_429("password_check", str(user_id))
    conn = _auth_conn()
    try:
        row = conn.execute(
            "SELECT email, password_hash FROM users WHERE id = ?", (user_id,)
        ).fetchone()
    finally:
        conn.close()
    if row is None or not security.verify_password(
        row["password_hash"], payload.current_password
    ):
        audit("password_change_failed", user_id, client_ip(request))
        raise HTTPException(
            status_code=401, detail="Current password is not correct."
        )
    problem = security.validate_password(payload.new_password, row["email"])
    if problem:
        raise HTTPException(status_code=422, detail=problem)
    conn = _auth_conn()
    try:
        conn.execute(
            "UPDATE users SET password_hash = ? WHERE id = ?",
            (security.hash_password(payload.new_password), user_id),
        )
        conn.commit()
    finally:
        conn.close()
    # Revoke every session, then issue a fresh one for this device.
    delete_all_sessions(user_id)
    token = create_session(user_id)
    set_session_cookie(response, request, token)
    audit("password_changed", user_id, client_ip(request))
    return {"ok": True}


@router.post("/logout-all")
def logout_all(request: Request, response: Response):
    user_id = _require_session(request)
    delete_all_sessions(user_id)
    clear_session_cookie(response, request)
    audit("sessions_revoked", user_id, client_ip(request))
    return {"ok": True}


@router.post("/delete-account")
def delete_account(payload: DeleteAccount, request: Request,
                   response: Response):
    user_id = _require_session(request)
    _rate_limit_or_429("password_check", str(user_id))
    conn = _auth_conn()
    try:
        row = conn.execute(
            "SELECT password_hash FROM users WHERE id = ?", (user_id,)
        ).fetchone()
    finally:
        conn.close()
    if row is None or not security.verify_password(
        row["password_hash"], payload.password
    ):
        audit("account_delete_failed", user_id, client_ip(request))
        raise HTTPException(
            status_code=401, detail="Password is not correct."
        )
    conn = _auth_conn()
    try:
        conn.execute(
            "DELETE FROM integration_token_index WHERE user_id = ?", (user_id,)
        )
        conn.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))
        conn.execute("DELETE FROM users WHERE id = ?", (user_id,))
        conn.commit()
    finally:
        conn.close()
    target = db.user_db_path(user_id)
    for suffix in ("", "-wal", "-shm", "-journal"):
        try:
            os.unlink(str(target) + suffix)
        except FileNotFoundError:
            pass
    clear_session_cookie(response, request)
    audit("account_deleted", user_id, client_ip(request))
    return {"ok": True}
