"""Security primitives: password hashing, secret encryption at rest,
rate limiting, and SSRF-safe webhook URL validation.

Secrets encrypted here: the BYOK Gemini API key, webhook secrets,
and (later) Google OAuth tokens. Use encrypt_secret/decrypt_secret
for any new secret column; never store a secret in plain text.
"""

import base64
import hashlib
import hmac
import ipaddress
import os
import re
import secrets
import socket
import threading
import time
import unicodedata
from urllib.parse import urlsplit, urlunsplit

from argon2 import PasswordHasher, Type
from argon2.exceptions import InvalidHashError, VerifyMismatchError
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from app import db

_TRUTHY = {"1", "true", "yes", "on"}
_FALSY = {"0", "false", "no", "off", ""}


def env_flag(name: str) -> bool | None:
    """Parse a boolean env var. None when unset; ValueError on an
    unrecognized value, so a typo like AUTH_REQUIRED=ture fails
    closed instead of silently disabling the setting."""
    raw = os.environ.get(name)
    if raw is None:
        return None
    value = raw.strip().lower()
    if value in _TRUTHY:
        return True
    if value in _FALSY:
        return False
    raise ValueError(f"{name} must be one of 1/0/true/false/yes/no/on/off.")

async def read_json_capped(request, max_bytes: int):
    """Parse a JSON body with a hard size cap. Returns None on any
    parse failure; raises ValueError when the body is too large.
    Used by endpoints that parse by hand so secrets in the body
    are never echoed in a validation error."""
    import json as _json

    chunks = []
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > max_bytes:
            raise ValueError("request body is too large")
        chunks.append(chunk)
    try:
        return _json.loads(b"".join(chunks).decode("utf-8"))
    except Exception:
        return None


# ---------------------------------------------------------------------------
# Password hashing (Argon2id, OWASP floor: m=19 MiB, t=2, p=1)
# ---------------------------------------------------------------------------

_hasher = PasswordHasher(
    time_cost=2,
    memory_cost=19456,
    parallelism=1,
    hash_len=32,
    salt_len=16,
    type=Type.ID,
)

class ArgonBusy(Exception):
    """Argon2id slots are full; caller should retry later."""


_dummy_hash: str | None = None
_dummy_lock = threading.Lock()
# Cap concurrent Argon2id work (19 MiB each) so login floods cannot
# exhaust memory or the whole threadpool.
_argon_semaphore = threading.Semaphore(4)


def _normalize_password(password: str) -> str:
    return unicodedata.normalize("NFC", password)


def _argon_slot():
    # Bounded wait: a login flood must not queue every worker
    # thread behind the semaphore and stall unrelated requests.
    if not _argon_semaphore.acquire(timeout=2.0):
        raise ArgonBusy()
    return _ArgonSlot()


class _ArgonSlot:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        _argon_semaphore.release()
        return False


def hash_password(password: str) -> str:
    with _argon_slot():
        return _hasher.hash(_normalize_password(password))


def verify_password(stored_hash: str, password: str) -> bool:
    try:
        with _argon_slot():
            return _hasher.verify(stored_hash, _normalize_password(password))
    except (VerifyMismatchError, InvalidHashError):
        return False


def verify_dummy(password: str) -> None:
    """Run a real Argon2id verification against a dummy hash.

    Called when the account does not exist, so login timing does not
    reveal whether an email is registered.
    """
    global _dummy_hash
    dummy = _get_dummy_hash()
    try:
        with _argon_slot():
            _hasher.verify(dummy, _normalize_password(password))
    except (VerifyMismatchError, InvalidHashError):
        pass


def _get_dummy_hash() -> str:
    global _dummy_hash
    with _dummy_lock:
        if _dummy_hash is None:
            with _argon_slot():
                _dummy_hash = _hasher.hash(secrets.token_urlsafe(32))
        return _dummy_hash


def warm_dummy_hash() -> None:
    """Precompute the dummy hash so the first unknown-user login
    does not take twice as long as a wrong-password login."""
    threading.Thread(target=_get_dummy_hash, daemon=True).start()


def password_needs_rehash(stored_hash: str) -> bool:
    try:
        return _hasher.check_needs_rehash(stored_hash)
    except InvalidHashError:
        return True


_COMMON_PASSWORDS = {
    "password1234", "password12345", "123456789012", "qwertyuiop12",
    "letmein12345", "iloveyou1234", "admin1234567", "welcome12345",
    "changeme1234", "p@ssw0rd1234", "passwordpassword",
    "1234567890ab", "abcdefghijkl", "aaaaaaaaaaaa",
}


def validate_password(password: str, email: str = "") -> str | None:
    """Return an error message, or None when the password is acceptable."""
    if not isinstance(password, str):
        return "Password is not valid."
    normalized = _normalize_password(password)
    if len(normalized) < 12:
        return "Password must be at least 12 characters."
    if len(normalized) > 128 or len(normalized.encode("utf-8")) > 512:
        return "Password is too long."
    lowered = normalized.lower()
    if lowered in _COMMON_PASSWORDS:
        return "Password is too common. Choose a different one."
    if len(normalized) < 24 and any(
        word in lowered
        for word in ("password", "qwerty", "letmein", "welcome", "admin123")
    ):
        return "Password is too common. Choose a different one."
    if len(set(normalized)) < 5:
        return "Password is too simple. Choose a different one."
    if normalized.isdigit() or normalized.isalpha() and normalized.islower():
        # A long passphrase of lowercase words is fine; only reject
        # short single-class passwords.
        if len(normalized) < 16:
            return "Password is too simple. Choose a different one."
    local = email.split("@")[0].lower() if email else ""
    if local and len(local) >= 4 and local in lowered:
        return "Password must not contain your email name."
    return None


_EMAIL_RE = re.compile(
    r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+$"
)


def normalize_email(email: str) -> str | None:
    """Normalize and validate an email, or return None if invalid."""
    if not isinstance(email, str):
        return None
    cleaned = unicodedata.normalize("NFC", email).strip().lower()
    if len(cleaned) > 254 or not _EMAIL_RE.match(cleaned):
        return None
    local, _, domain = cleaned.partition("@")
    if len(local) > 64 or local.startswith(".") or local.endswith("."):
        return None
    if ".." in cleaned:
        return None
    for label in domain.split("."):
        if not label or label.startswith("-") or label.endswith("-"):
            return None
    return cleaned


# ---------------------------------------------------------------------------
# Encryption at rest (AES-256-GCM)
#
# Key source, in order:
#   1. APP_ENCRYPTION_KEY environment variable (base64, 32 bytes).
#   2. A key file next to the database: <data dir>/.encryption-key,
#      created with mode 0600. Losing this file makes stored secrets
#      unrecoverable; back it up with the database, separately if
#      possible. Anyone who can read both the key file and the DB
#      can read the secrets, so this protects against a leaked DB
#      file alone, not against full host compromise.
# Ciphertext format: enc:v1:<base64url(nonce[12] + ciphertext+tag)>
# ---------------------------------------------------------------------------

_ENC_PREFIX = "enc:v1:"
_key_cache: dict = {}
_key_lock = threading.Lock()


def _load_key() -> bytes:
    env_key = os.environ.get("APP_ENCRYPTION_KEY", "").strip()
    if env_key:
        cache_id = ("env", hashlib.sha256(env_key.encode()).hexdigest())
        with _key_lock:
            if cache_id in _key_cache:
                return _key_cache[cache_id]
            try:
                key = base64.b64decode(env_key, validate=True)
            except Exception:
                raise RuntimeError(
                    "APP_ENCRYPTION_KEY must be base64 for 32 bytes."
                ) from None
            if len(key) != 32:
                raise RuntimeError(
                    "APP_ENCRYPTION_KEY must decode to exactly 32 bytes."
                )
            _key_cache.clear()
            _key_cache[cache_id] = key
            return key

    key_path = db.DB_PATH.parent / ".encryption-key"
    cache_id = ("file", str(key_path))
    with _key_lock:
        if cache_id in _key_cache:
            return _key_cache[cache_id]
        key_path.parent.mkdir(parents=True, exist_ok=True)
        if key_path.exists():
            raw = key_path.read_text(encoding="utf-8").strip()
            try:
                key = base64.b64decode(raw, validate=True)
            except Exception:
                raise RuntimeError("Encryption key file is broken.") from None
            if len(key) != 32:
                raise RuntimeError("Encryption key file is broken.")
        else:
            key = AESGCM.generate_key(bit_length=256)
            encoded = base64.b64encode(key).decode("ascii")
            try:
                fd = os.open(key_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            except FileExistsError:
                # Another process created it first; it may still be
                # writing, so retry briefly and validate the result.
                key = b""
                for _ in range(50):
                    try:
                        raw = key_path.read_text(encoding="utf-8").strip()
                        key = base64.b64decode(raw, validate=True)
                    except Exception:
                        key = b""
                    if len(key) == 32:
                        break
                    time.sleep(0.02)
                if len(key) != 32:
                    raise RuntimeError("Encryption key file is broken.")
            else:
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    handle.write(encoded + "\n")
        try:
            os.chmod(key_path, 0o600)
        except OSError:
            pass
        _key_cache.clear()
        _key_cache[cache_id] = key
        return key


def is_encrypted(value: str | None) -> bool:
    return isinstance(value, str) and value.startswith(_ENC_PREFIX)


def encrypt_secret(plaintext: str, context: str = "") -> str:
    """Encrypt a secret for storage. `context` binds the ciphertext
    to its purpose (e.g. "gemini_api_key") so values cannot be
    swapped between columns."""
    nonce = os.urandom(12)
    ciphertext = AESGCM(_load_key()).encrypt(
        nonce, plaintext.encode("utf-8"), context.encode("utf-8") or None
    )
    blob = base64.urlsafe_b64encode(nonce + ciphertext).decode("ascii")
    return _ENC_PREFIX + blob.rstrip("=")


def decrypt_secret(value: str, context: str = "") -> str:
    """Decrypt a value from encrypt_secret. Raises ValueError on
    tampering, a wrong key, or a value that is not encrypted."""
    if not is_encrypted(value):
        raise ValueError("value is not encrypted")
    blob = value[len(_ENC_PREFIX):]
    blob += "=" * (-len(blob) % 4)
    try:
        raw = base64.urlsafe_b64decode(blob.encode("ascii"))
        nonce, ciphertext = raw[:12], raw[12:]
        plaintext = AESGCM(_load_key()).decrypt(
            nonce, ciphertext, context.encode("utf-8") or None
        )
    except Exception:
        raise ValueError("could not decrypt secret") from None
    return plaintext.decode("utf-8")


def _keyed_hash(label: str, value: str) -> str:
    # HMAC with the app encryption key: IPv4 space and email
    # guesses cannot be brute-forced from a leaked auth DB alone.
    return hmac.new(_load_key(), f"{label}:{value}".encode("utf-8"),
                    hashlib.sha256).hexdigest()


def hash_ip(ip: str | None) -> str:
    """Hash an IP for audit/attempt records (never store it raw)."""
    return _keyed_hash("ip", ip or "")


def hash_email(email: str) -> str:
    return _keyed_hash("email", email)


# ---------------------------------------------------------------------------
# Rate limiting (in-memory sliding window)
#
# State is per process: with several workers each has its own counts,
# so limits are approximate there. Login lockout additionally uses
# the auth DB (see app/auth.py) and survives restarts. Keys include
# the database path so separate installs/tests never share buckets.
# ---------------------------------------------------------------------------


class RateLimiter:
    # Buckets are kept apart: flooding one bucket (e.g. general)
    # must never evict live entries of another (login, register).
    _MAX_KEYS_PER_BUCKET = 10000

    def __init__(self) -> None:
        self._hits: dict[str, dict[str, list[float]]] = {}
        self._lock = threading.Lock()

    def check(self, bucket: str, key: str, limit: int,
              window_seconds: float) -> int | None:
        """Record one hit. Return Retry-After seconds when over the
        limit (hit not recorded), else None."""
        now = time.monotonic()
        full_key = f"{db.DB_PATH}|{key}"
        with self._lock:
            entries = self._hits.setdefault(bucket, {})
            hits = [t for t in entries.get(full_key, [])
                    if now - t < window_seconds]
            if len(hits) >= limit:
                entries[full_key] = hits
                retry = int(window_seconds - (now - hits[0])) + 1
                return max(retry, 1)
            hits.append(now)
            entries[full_key] = hits
            if len(entries) > self._MAX_KEYS_PER_BUCKET:
                # First drop entries whose hits all expired; only
                # then evict oldest in this bucket alone.
                for k in [k for k, v in entries.items()
                          if not v or now - v[-1] >= window_seconds]:
                    del entries[k]
                if len(entries) > self._MAX_KEYS_PER_BUCKET:
                    ordered = sorted(entries.items(),
                                       key=lambda item: item[1][-1])
                    for k, _v in ordered[: len(ordered) // 2]:
                        del entries[k]
            return None

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()


rate_limiter = RateLimiter()

# bucket -> (limit, window seconds)
RATE_LIMITS = {
    "general": (600, 60),
    "ai": (60, 60),
    "ics_import": (30, 60),
    "register": (10, 3600),
    "login_ip": (30, 60),
    "password_check": (10, 900),
    "llm_test": (10, 600),
}


# ---------------------------------------------------------------------------
# SSRF-safe webhook URL validation
# ---------------------------------------------------------------------------

# Explicitly denied networks, on top of the ipaddress flags, so the
# result does not depend on Python-version quirks.
_DENIED_NETWORKS = [
    ipaddress.ip_network(cidr)
    for cidr in (
        "0.0.0.0/8", "10.0.0.0/8", "100.64.0.0/10", "127.0.0.0/8",
        "169.254.0.0/16", "172.16.0.0/12", "192.0.0.0/24",
        "192.0.2.0/24", "192.88.99.0/24", "192.168.0.0/16",
        "198.18.0.0/15", "198.51.100.0/24", "203.0.113.0/24",
        "224.0.0.0/4", "240.0.0.0/4", "255.255.255.255/32",
        "::/128", "::1/128", "64:ff9b::/96", "64:ff9b:1::/48",
        "100::/64", "2001::/32", "2001:db8::/32", "2002::/16",
        "fc00::/7", "fe80::/10", "ff00::/8", "fd00:ec2::254/128",
    )
]


def _ip_is_public(ip) -> bool:
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            ip = ip.ipv4_mapped
        elif ip.sixtofour is not None or ip.teredo is not None:
            return False
    for network in _DENIED_NETWORKS:
        if ip.version == network.version and ip in network:
            return False
    return bool(
        ip.is_global
        and not ip.is_private
        and not ip.is_loopback
        and not ip.is_link_local
        and not ip.is_multicast
        and not ip.is_reserved
        and not ip.is_unspecified
    )


def allow_insecure_webhooks() -> bool:
    return env_flag("ALLOW_INSECURE_WEBHOOKS") is True


def resolve_public_addresses(host: str, port: int) -> list[str]:
    """Resolve host and require every address to be public.
    Returns the addresses, so callers can pin the connection to a
    validated address instead of resolving a second time."""
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError):
        raise ValueError("host could not be resolved") from None
    if not infos:
        raise ValueError("host could not be resolved")
    addresses: list[str] = []
    for info in infos:
        address = info[4][0]
        try:
            ip = ipaddress.ip_address(address)
        except ValueError:
            raise ValueError("host must resolve to a public address") from None
        if not _ip_is_public(ip):
            raise ValueError("host must resolve to a public address")
        if address not in addresses:
            addresses.append(address)
    return addresses


def validate_webhook_url(url: str, *, resolve: bool = False) -> str:
    """Validate a webhook URL. Raises ValueError with a safe message.

    Registration-time checks (resolve=False): https only, no URL
    credentials, no localhost/.local names, and IP literals must be
    public. Hostnames are not resolved here (DNS may be unavailable
    or return proxy fake-IPs); sending re-validates with
    resolve=True and fails closed, so a hostname that resolves to a
    private address never receives data.

    ALLOW_INSECURE_WEBHOOKS=1 is a local-development escape hatch:
    it also allows http and private/loopback targets. Never set it
    on a deployed server.
    """
    if not isinstance(url, str) or len(url) > 2000:
        raise ValueError("webhook_url is not valid")
    cleaned = url.strip()
    if any(ord(ch) < 33 or ord(ch) == 127 for ch in cleaned) or "\\" in cleaned:
        raise ValueError("webhook_url is not valid")
    parsed = urlsplit(cleaned)
    insecure_ok = allow_insecure_webhooks()
    if parsed.scheme != "https" and not (insecure_ok and parsed.scheme == "http"):
        raise ValueError("webhook_url must be an https URL")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("webhook_url must not contain credentials")
    host = parsed.hostname
    if not host:
        raise ValueError("webhook_url must have a host")
    if "%" in host:  # IPv6 zone id
        raise ValueError("webhook_url is not valid")
    try:
        port = parsed.port
    except ValueError:
        raise ValueError("webhook_url port is not valid") from None
    if port is not None and not (1 <= port <= 65535):
        raise ValueError("webhook_url port is not valid")

    if insecure_ok:
        return cleaned

    # Normalize unicode dots and a trailing dot for the checks
    # below; resolvers treat them as ordinary dots. IDNA-encode
    # so fullwidth lookalikes cannot slip past the literal checks,
    # and use the ASCII form in the returned URL.
    for dot in ("。", "．", "｡", "․", "‥"):
        host = host.replace(dot, ".")
    host = host.rstrip(".")
    try:
        ipaddress.ip_address(host)
        host_ascii = host
    except ValueError:
        try:
            host_ascii = host.encode("idna").decode("ascii")
        except (UnicodeError, ValueError):
            raise ValueError("webhook_url is not valid") from None
    host = host_ascii
    # Strict shape after IDNA: nameprep can map fullwidth
    # characters to ASCII separators (/ \ @ :), which must not
    # reach the reconstructed URL.
    try:
        ipaddress.ip_address(host)
    except ValueError:
        if not re.fullmatch(
            r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+"
            r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?",
            host.lower(),
        ):
            raise ValueError("webhook_url is not valid")
    lowered = host.lower()
    if lowered == "localhost" or lowered.endswith((".localhost", ".local")):
        raise ValueError("webhook_url must be a public https URL")

    literal = None
    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        # inet_aton-style literals (0x7f000001, 2130706433, 127.1)
        # are not hostnames; resolvers normalize them to an IP.
        if re.fullmatch(r"(0[xX][0-9a-fA-F]+|[0-9]+)"
                        r"(\.(0[xX][0-9a-fA-F]+|[0-9]+))*", host):
            try:
                literal = ipaddress.IPv4Address(socket.inet_aton(host))
            except OSError:
                raise ValueError(
                    "webhook_url must be a public https URL") from None
    if literal is not None:
        if not _ip_is_public(literal):
            raise ValueError("webhook_url must be a public https URL")
        # Return the canonical form. inet_aton-style literals
        # (0172.020.0.1, 0x7f000001) and unicode-dot forms parse
        # differently in different resolvers; never hand the raw
        # spelling to a downstream client or allowlist.
        netloc = f"[{literal}]" if literal.version == 6 else str(literal)
        if port is not None:
            netloc = f"{netloc}:{port}"
        return urlunsplit(
            (parsed.scheme, netloc, parsed.path, parsed.query,
             parsed.fragment))

    if resolve:
        try:
            resolve_public_addresses(host, port or 443)
        except ValueError:
            raise ValueError(
                "webhook_url must be a public https URL") from None
    if host_ascii != parsed.hostname:
        netloc = f"[{host_ascii}]" if ":" in host_ascii else host_ascii
        if port is not None:
            netloc = f"{netloc}:{port}"
        cleaned = urlunsplit(
            (parsed.scheme, netloc, parsed.path, parsed.query,
             parsed.fragment))
    return cleaned
