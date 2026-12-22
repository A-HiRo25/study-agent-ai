"""Web Push notifications (VAPID), disabled until keys are set.

Security notes:

- Disabled unless VAPID_PUBLIC_KEY / VAPID_PRIVATE_KEY /
  VAPID_SUBJECT are set. /push/status reports ``configured`` and the
  public key (the public key is meant to be shared with browsers);
  the private key never leaves the server. Generate a pair with
  ``generate_vapid_keys()`` below and put the values in the
  environment, never in the database or the repo.
- A subscription endpoint is a bearer <redacted>: anyone who knows it can
  try to push to that browser. Endpoints and keys are therefore
  encrypted at rest (``app.security``, lazily imported, injectable
  for tests; fail closed when unavailable) and never logged or
  returned. Deduplication uses a SHA-256 hash of the endpoint.
- SSRF guard: endpoints must be https on port 443, carry no
  credentials or fragment, point at a known browser push service
  (allowlist below; PUSH_ENDPOINT_ALLOW_ANY=1 relaxes this for
  self-hosted push services), and every DNS answer must be a public
  IP. The check runs again right before each send, which narrows
  the DNS-rebinding window; redirects are refused at send time.
  A fully pinned connection is not possible through pywebpush, so
  an egress firewall blocking private ranges is still recommended
  for hosted deployments.
- Payloads are minimal by default: a generic title and a count.
  Assignment titles and other personal data are never put in a push
  payload; the service worker should fetch details from the app
  after the user opens it.
- 404/410 from the push service deletes the subscription (it is
  gone). Other failures retry at most twice with a short backoff.
  Error text from the push service is never returned or logged,
  only the status code.

The router assumes an authenticated request; ``get_connection()``
selects the per-user database, which is what makes a subscription
belong to exactly one user.
"""

import base64
import hashlib
import ipaddress
import json
import os
import re
import socket
import threading
import time
import urllib.parse

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app import clock
from app.db import get_connection

router = APIRouter(prefix="/push", tags=["push"])

NOT_CONFIGURED = "Push notifications are not set up on this server."
MAX_SUBSCRIPTIONS = 20
MAX_ENDPOINT_LENGTH = 2048
PUSH_TTL_SECONDS = 24 * 60 * 60
SEND_TIMEOUT = 10
MAX_SEND_ATTEMPTS = 3  # first try + at most two retries

# Known browser push gateways. Suffix entries start with a dot.
ALLOWED_HOST_SUFFIXES = (
    "fcm.googleapis.com",
    "updates.push.services.mozilla.com",
    ".notify.windows.com",
    "web.push.apple.com",
    ".push.apple.com",
)

# Injectable for tests; when None, app.security is imported lazily.
encrypt_secret = None
decrypt_secret = None
# Injectable DNS resolver for tests: (host, port) -> getaddrinfo list.
resolver = socket.getaddrinfo
# Injectable sender for tests; see _send_once for the contract.
sender = None
_sleep = time.sleep


class PushError(Exception):
    """Safe error; the message can be shown to the user."""

    def __init__(self, message: str, status_code: int = 502):
        super().__init__(message)
        self.status_code = status_code


# ---------------------------------------------------------------------------
# Encryption (fail closed, same contract as google_sync)
# ---------------------------------------------------------------------------

def _crypto():
    enc, dec = encrypt_secret, decrypt_secret
    if enc is None or dec is None:
        try:
            from app.security import decrypt_secret as dec_impl
            from app.security import encrypt_secret as enc_impl
        except Exception:
            raise PushError(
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
        raise PushError("Secret encryption failed.", status_code=503) from None
    if not isinstance(cipher, str) or not cipher or cipher == plain:
        raise PushError("Secret encryption failed.", status_code=503)
    return cipher


def _decrypt(cipher: str, context: str = "") -> str:
    _, dec = _crypto()
    try:
        try:
            plain = dec(cipher, context)
        except TypeError:
            plain = dec(cipher)
    except Exception:
        raise PushError(
            "Stored push subscription cannot be read.", status_code=409
        ) from None
    if not isinstance(plain, str) or not plain:
        raise PushError(
            "Stored push subscription cannot be read.", status_code=409
        )
    return plain


def encryption_ready() -> bool:
    try:
        _crypto()
        return True
    except PushError:
        return False


# ---------------------------------------------------------------------------
# VAPID configuration
# ---------------------------------------------------------------------------

def _b64url_decode(value: str) -> bytes:
    if not isinstance(value, str) or not re.fullmatch(
        r"[A-Za-z0-9_-]+={0,2}", value
    ):
        raise ValueError("not base64url")
    padded = value + "=" * (-len(value) % 4)
    return base64.urlsafe_b64decode(padded.encode("ascii"))


def _b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def generate_vapid_keys() -> dict:
    """Make a fresh VAPID key pair for the environment variables.

    Run once, for example:
        python -c "from app.push import generate_vapid_keys; \
print(generate_vapid_keys())"
    then set VAPID_PUBLIC_KEY / VAPID_PRIVATE_KEY from the output and
    VAPID_SUBJECT to a mailto: address or https URL you control.
    Rotating keys invalidates existing subscriptions.
    """
    from cryptography.hazmat.primitives import serialization
    from py_vapid import Vapid

    vapid = Vapid()
    vapid.generate_keys()
    private_raw = vapid.private_key.private_numbers().private_value
    public_raw = vapid.public_key.public_bytes(
        serialization.Encoding.X962,
        serialization.PublicFormat.UncompressedPoint,
    )
    return {
        "VAPID_PUBLIC_KEY": _b64url_encode(public_raw),
        "VAPID_PRIVATE_KEY": _b64url_encode(private_raw.to_bytes(32, "big")),
    }


_config_cache: dict = {}


def _config() -> dict | None:
    public_key = os.environ.get("VAPID_PUBLIC_KEY", "").strip()
    private_key = os.environ.get("VAPID_PRIVATE_KEY", "").strip()
    subject = os.environ.get("VAPID_SUBJECT", "").strip()
    cache_key = (public_key, private_key, subject)
    if cache_key in _config_cache:
        return _config_cache[cache_key]
    result = _config_uncached(public_key, private_key, subject)
    _config_cache.clear()
    _config_cache[cache_key] = result
    return result


def _config_uncached(public_key: str, private_key: str,
                     subject: str) -> dict | None:
    if not public_key or not private_key or not subject:
        return None
    try:
        public_raw = _b64url_decode(public_key)
        private_raw = _b64url_decode(private_key)
    except ValueError:
        return None
    if len(public_raw) != 65 or public_raw[0] != 0x04:
        return None
    if len(private_raw) != 32:
        return None
    if not (subject.startswith("mailto:") or subject.startswith("https://")):
        return None
    if len(subject) > 256 or any(ord(ch) <= 32 for ch in subject):
        return None
    # The pair must actually match, or every send would fail later.
    try:
        from py_vapid import Vapid

        derived = Vapid.from_string(private_key).public_key
        from cryptography.hazmat.primitives import serialization

        derived_raw = derived.public_bytes(
            serialization.Encoding.X962,
            serialization.PublicFormat.UncompressedPoint,
        )
    except Exception:
        return None
    if derived_raw != public_raw:
        return None
    return {
        "public_key": public_key,
        "private_key": private_key,
        "subject": subject,
    }


def _require_config() -> dict:
    config = _config()
    if config is None:
        raise PushError(NOT_CONFIGURED, status_code=503)
    return config


# ---------------------------------------------------------------------------
# Tables and subscription storage
# ---------------------------------------------------------------------------

def ensure_tables(conn) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS push_subscriptions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            endpoint_hash TEXT NOT NULL UNIQUE,
            endpoint_enc TEXT NOT NULL,
            p256dh_enc TEXT NOT NULL,
            auth_enc TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            updated_at TEXT NOT NULL DEFAULT (datetime('now')),
            last_success_at TEXT,
            last_error TEXT,
            failure_count INTEGER NOT NULL DEFAULT 0
        );
        """
    )


def _endpoint_hash(endpoint: str) -> str:
    return hashlib.sha256(endpoint.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------------
# Endpoint validation (SSRF guard)
# ---------------------------------------------------------------------------

def _is_public_ip(value: str) -> bool:
    try:
        ip = ipaddress.ip_address(value)
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            ip = ip.ipv4_mapped
        else:
            for network in ("64:ff9b::/96", "64:ff9b:1::/48",
                            "2002::/16", "2001::/32"):
                if ip in ipaddress.ip_network(network):
                    return False
    return ip.is_global and not (
        ip.is_private or ip.is_loopback or ip.is_link_local
        or ip.is_multicast or ip.is_reserved or ip.is_unspecified
    )


def _host_allowed(host: str) -> bool:
    from app import security

    if security.env_flag("PUSH_ENDPOINT_ALLOW_ANY"):
        return True
    extra = os.environ.get("PUSH_ALLOWED_HOSTS", "")
    suffixes = ALLOWED_HOST_SUFFIXES + tuple(
        part.strip().lower() for part in extra.split(",") if part.strip()
    )
    for suffix in suffixes:
        if suffix.startswith("."):
            if host.endswith(suffix) and host != suffix[1:]:
                return True
        elif host == suffix:
            return True
    return False


def validate_endpoint(endpoint: str) -> str:
    """Return the endpoint unchanged, or raise PushError (422)."""
    bad = PushError("Push subscription endpoint is not valid.",
                    status_code=422)
    if (
        not isinstance(endpoint, str)
        or not endpoint
        or len(endpoint) > MAX_ENDPOINT_LENGTH
        or any(ord(ch) <= 32 or ord(ch) == 127 for ch in endpoint)
    ):
        raise bad
    try:
        parsed = urllib.parse.urlparse(endpoint)
    except ValueError:
        raise bad from None
    if parsed.scheme != "https" or parsed.fragment:
        raise bad
    if parsed.username or parsed.password or "@" in parsed.netloc:
        raise bad
    try:
        port = parsed.port
    except ValueError:
        raise bad from None
    if port is not None and port != 443:
        raise bad
    host = (parsed.hostname or "").lower().rstrip(".")
    if not host or host == "localhost" or host.endswith(
        (".localhost", ".local", ".internal", ".home.arpa")
    ):
        raise bad
    try:
        host_ascii = host.encode("idna").decode("ascii")
    except (UnicodeError, ValueError):
        raise bad from None
    # Strict hostname shape after IDNA: no backslash/fullwidth
    # parser differentials between us and the HTTP library.
    try:
        ipaddress.ip_address(host_ascii)
    except ValueError:
        if not re.fullmatch(
            r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+"
            r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?",
            host_ascii,
        ):
            raise bad
    # Literal IPs must be public; names must be known push services
    # (unless explicitly relaxed) and resolve only to public IPs.
    try:
        ipaddress.ip_address(host_ascii)
        is_literal = True
    except ValueError:
        is_literal = False
    if is_literal:
        if not _is_public_ip(host_ascii):
            raise bad
        if not _host_allowed(host_ascii):
            raise bad
        return endpoint
    if not _host_allowed(host_ascii):
        raise bad
    try:
        answers = resolver(host_ascii, 443, proto=socket.IPPROTO_TCP)
    except Exception:
        raise bad from None
    addresses = {answer[4][0] for answer in answers if answer and answer[4]}
    if not addresses or not all(_is_public_ip(addr) for addr in addresses):
        raise bad
    return endpoint


def _validate_keys(p256dh: str, auth: str) -> None:
    bad = PushError("Push subscription keys are not valid.", status_code=422)
    try:
        public_raw = _b64url_decode(p256dh)
        auth_raw = _b64url_decode(auth)
    except (ValueError, TypeError):
        raise bad from None
    if len(public_raw) != 65 or public_raw[0] != 0x04:
        raise bad
    try:
        from cryptography.hazmat.primitives.asymmetric import ec

        ec.EllipticCurvePublicKey.from_encoded_point(
            ec.SECP256R1(), public_raw)
    except Exception:
        raise bad from None
    if not 16 <= len(auth_raw) <= 64:
        raise bad


def _canonical_endpoint(endpoint: str) -> str:
    try:
        parsed = urllib.parse.urlparse(endpoint)
    except ValueError:
        raise PushError("Push subscription endpoint is not valid.",
                        status_code=422) from None
    host = (parsed.hostname or "").lower().rstrip(".")
    try:
        host = host.encode("idna").decode("ascii")
    except (UnicodeError, ValueError):
        pass
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    return urllib.parse.urlunparse(
        (parsed.scheme.lower(), host, parsed.path, "", parsed.query, "")
    )


def subscribe(conn, endpoint: str, p256dh: str, auth: str) -> dict:
    _require_config()
    ensure_tables(conn)
    validate_endpoint(endpoint)
    endpoint = _canonical_endpoint(endpoint)
    _validate_keys(p256dh, auth)
    digest = _endpoint_hash(endpoint)
    existing = conn.execute(
        "SELECT id FROM push_subscriptions WHERE endpoint_hash = ?",
        (digest,),
    ).fetchone()
    if existing is None:
        count = conn.execute(
            "SELECT COUNT(*) FROM push_subscriptions"
        ).fetchone()[0]
        if count >= MAX_SUBSCRIPTIONS:
            raise PushError(
                "Too many push subscriptions. Remove an old device first.",
                status_code=409,
            )
    conn.execute(
        "INSERT INTO push_subscriptions"
        " (endpoint_hash, endpoint_enc, p256dh_enc, auth_enc, updated_at)"
        " VALUES (?, ?, ?, ?, datetime('now'))"
        " ON CONFLICT(endpoint_hash) DO UPDATE SET"
        "  endpoint_enc = excluded.endpoint_enc,"
        "  p256dh_enc = excluded.p256dh_enc,"
        "  auth_enc = excluded.auth_enc,"
        "  updated_at = excluded.updated_at,"
        "  failure_count = 0, last_error = NULL",
        (digest, _encrypt(endpoint, "push_endpoint"), _encrypt(p256dh, "push_p256dh"), _encrypt(auth, "push_auth")),
    )
    return {"subscribed": True}


def unsubscribe(conn, endpoint: str) -> dict:
    ensure_tables(conn)
    if not isinstance(endpoint, str) or len(endpoint) > MAX_ENDPOINT_LENGTH:
        raise PushError("Push subscription endpoint is not valid.",
                        status_code=422)
    cursor = conn.execute(
        "DELETE FROM push_subscriptions WHERE endpoint_hash = ?",
        (_endpoint_hash(_canonical_endpoint(endpoint)),),
    )
    return {"subscribed": False, "removed": cursor.rowcount > 0}


def subscription_count(conn) -> int:
    ensure_tables(conn)
    return conn.execute("SELECT COUNT(*) FROM push_subscriptions").fetchone()[0]


# ---------------------------------------------------------------------------
# Sending
# ---------------------------------------------------------------------------

def build_payload(count: int = 1) -> str:
    """Minimal payload: generic title + count, no personal data."""
    count = max(1, min(int(count), 999))
    return json.dumps(
        {"title": "study-agent-ai", "count": count, "url": "/"},
        ensure_ascii=False,
    )


class _NoRedirectSession:
    """requests.Session that refuses redirects (SSRF guard)."""

    def __new__(cls):
        import requests

        class Session(requests.Session):
            def send(self, request, **kwargs):
                kwargs["allow_redirects"] = False
                return super().send(request, **kwargs)

        return Session()


def _send_once(subscription: dict, payload: str, config: dict) -> int:
    """Send one push. Return the HTTP status (0 = network failure).

    Tests replace the module-level ``sender`` with a fake of this
    shape. The push service response body is never read into an
    error message or a log.
    """
    if sender is not None:
        return sender(subscription, payload, config)
    from py_vapid import Vapid
    from pywebpush import WebPushException, webpush

    session = _NoRedirectSession()
    try:
        response = webpush(
            subscription_info=subscription,
            data=payload,
            # Pass a Vapid object, not a string: pywebpush treats a
            # string that happens to be a file path as a key file.
            vapid_private_key=Vapid.from_string(config["private_key"]),
            vapid_claims={"sub": config["subject"]},
            ttl=PUSH_TTL_SECONDS,
            timeout=SEND_TIMEOUT,
            headers={"Urgency": "normal"},
            requests_session=session,
        )
        return int(getattr(response, "status_code", 201))
    except WebPushException as exc:
        status = getattr(getattr(exc, "response", None), "status_code", None)
        return int(status) if isinstance(status, int) else 0
    except Exception:
        return 0
    finally:
        session.close()


_send_locks_guard = threading.Lock()
_send_locks: dict[str, threading.Lock] = {}


def _send_lock(conn) -> threading.Lock:
    try:
        rows = conn.execute("PRAGMA database_list").fetchall()
        path = str(rows[0][2]) if rows else ""
    except Exception:
        path = ""
    with _send_locks_guard:
        if len(_send_locks) > 1000:
            for key in [k for k, v in _send_locks.items()
                        if not v.locked()]:
                del _send_locks[key]
        return _send_locks.setdefault(path, threading.Lock())


def send_push(conn, count: int = 1) -> dict:
    lock = _send_lock(conn)
    if not lock.acquire(blocking=False):
        raise PushError("Push sending is already running.",
                        status_code=409)
    try:
        return _send_push_locked(conn, count)
    finally:
        lock.release()


def _send_push_locked(conn, count: int = 1) -> dict:
    """Send the minimal payload to every subscription of this user.

    Gone subscriptions (404/410) are deleted. Transient failures
    retry at most twice. Returns counts only.
    """
    config = _require_config()
    ensure_tables(conn)
    payload = build_payload(count)
    rows = conn.execute(
        "SELECT id, endpoint_enc, p256dh_enc, auth_enc"
        " FROM push_subscriptions ORDER BY id"
    ).fetchall()
    result = {"sent": 0, "removed": 0, "failed": 0}
    # Overall budget: 20 slow endpoints must not hold a worker
    # thread (or the DB write lock) for many minutes.
    deadline = time.monotonic() + 90
    conn.commit()
    for row in rows:
        if time.monotonic() > deadline:
            result["failed"] += 1
            continue
        sub_id = row[0]
        try:
            endpoint = _decrypt(row[1], "push_endpoint")
            subscription = {
                "endpoint": endpoint,
                "keys": {"p256dh": _decrypt(row[2], "push_p256dh"), "auth": _decrypt(row[3], "push_auth")},
            }
            # Re-validate right before sending (DNS may have changed
            # since subscribe time).
            validate_endpoint(endpoint)
        except PushError:
            conn.execute(
                "UPDATE push_subscriptions"
                " SET last_error = 'Subscription is not valid.',"
                " failure_count = failure_count + 1 WHERE id = ?",
                (sub_id,),
            )
            result["failed"] += 1
            continue
        status = 0
        for attempt in range(MAX_SEND_ATTEMPTS):
            if time.monotonic() > deadline:
                break
            if attempt > 0:
                # DNS may have changed during backoff; re-check.
                try:
                    validate_endpoint(endpoint)
                except PushError:
                    status = 0
                    break
            status = _send_once(subscription, payload, config)
            if status in (200, 201, 202, 404, 410):
                break
            if 300 <= status < 500 and status != 429:
                break  # redirect/permanent error; retrying will not help
            if attempt < MAX_SEND_ATTEMPTS - 1:
                _sleep(0.5 * (attempt + 1))
        if status in (200, 201, 202):
            conn.execute(
                "UPDATE push_subscriptions SET last_success_at = ?,"
                " last_error = NULL, failure_count = 0 WHERE id = ?",
                (clock.now_jst().isoformat(), sub_id),
            )
            result["sent"] += 1
            conn.commit()
        elif status in (404, 410):
            conn.execute(
                "DELETE FROM push_subscriptions WHERE id = ?", (sub_id,)
            )
            result["removed"] += 1
            conn.commit()
        else:
            conn.execute(
                "UPDATE push_subscriptions"
                " SET last_error = ?, failure_count = failure_count + 1"
                " WHERE id = ?",
                (f"Push failed ({status})." if status else
                 "Could not connect to the push service.", sub_id),
            )
            result["failed"] += 1
            conn.commit()
    return result


def send_push_for_notification(conn, notification) -> dict:
    """Hook for notification creation (integration point).

    Call after the notification row is committed, like the webhook
    sending in notifications.run. ``notification`` may be a dict or
    an object; its title/body are deliberately NOT put in the push
    payload. When push is not configured this is a quiet no-op, so
    notification creation never breaks because of push.
    """
    if _config() is None:
        return {"sent": 0, "removed": 0, "failed": 0, "skipped": True}
    try:
        return send_push(conn, count=1)
    except PushError:
        return {"sent": 0, "removed": 0, "failed": 0, "skipped": True}


# ---------------------------------------------------------------------------
# Router (authenticated requests only; see module docstring)
# ---------------------------------------------------------------------------

class SubscriptionKeys(BaseModel):
    p256dh: str = Field(max_length=256)
    auth: str = Field(max_length=256)


class SubscriptionRequest(BaseModel):
    endpoint: str = Field(max_length=MAX_ENDPOINT_LENGTH)
    keys: SubscriptionKeys


class UnsubscribeRequest(BaseModel):
    endpoint: str = Field(max_length=MAX_ENDPOINT_LENGTH)


def _raise_http(exc: PushError):
    raise HTTPException(status_code=exc.status_code, detail=str(exc)) from None


@router.get("/status")
def push_status() -> dict:
    config = _config()
    with get_connection() as conn:
        count = subscription_count(conn)
    return {
        "configured": config is not None,
        "public_key": config["public_key"] if config else None,
        "subscriptions": count,
        "encryption_ready": encryption_ready(),
    }


@router.post("/subscriptions")
def push_subscribe(payload: SubscriptionRequest) -> dict:
    try:
        with get_connection() as conn:
            return subscribe(
                conn, payload.endpoint, payload.keys.p256dh, payload.keys.auth
            )
    except PushError as exc:
        _raise_http(exc)


@router.delete("/subscriptions")
@router.post("/subscriptions/delete")
def push_unsubscribe(payload: UnsubscribeRequest) -> dict:
    try:
        with get_connection() as conn:
            return unsubscribe(conn, payload.endpoint)
    except PushError as exc:
        _raise_http(exc)


@router.post("/test")
def push_test() -> dict:
    try:
        with get_connection() as conn:
            return send_push(conn, count=1)
    except PushError as exc:
        _raise_http(exc)
