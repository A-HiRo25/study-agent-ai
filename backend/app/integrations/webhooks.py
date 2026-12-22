"""Signed webhook sending for external assistant connections.

An event is sent only to connections that are enabled, use the
webhook method, and have the scope for that event. If no connection
matches, nothing is sent. This is the only place in the app that
sends data out, apart from later user-configured features.

The receiver can check the signature:
  X-Signature: sha256=<HMAC-SHA256 of the JSON body, key = secret>
The body is {"event", "id", "sent_at", "data"}. Receivers should
reject a sent_at more than 5 minutes from their clock and ignore
an id they have already seen; the signature covers both fields,
so a captured delivery cannot be replayed later.
The secret is shown once when the connection is created and is
stored AES-256-GCM encrypted (plain-text values from older versions
are re-encrypted on first use).

SSRF: URLs are validated at registration and again before
sending. The HTTPS connection is pinned to a validated public IP
while TLS SNI and certificate checks keep the original hostname,
so a DNS answer that changes between check and connect
(rebinding) cannot redirect the request to a private address.
An egress firewall blocking private/metadata ranges is still
recommended for deployed servers as a second layer.
"""

import hashlib
import hmac
import http.client
import json
import secrets
import socket
import ssl
import time
import urllib.request
from urllib.parse import urlsplit

from app import security

# Event name -> scope a connection needs to receive it.
EVENT_SCOPES = {
    "deadline_approaching": "deadlines",
    "submission_check": "submission_check",
    "todo_status_changed": "todo_status",
    "study_log_saved": "study_logs",
    "focus_started": "focus_mode",
    "focus_completed": "focus_mode",
    "focus_abandoned": "focus_mode",
}


def sign(secret: str, body: bytes) -> str:
    digest = hmac.new(
        secret.encode("utf-8"), body, hashlib.sha256
    ).hexdigest()
    return f"sha256={digest}"


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None  # do not forward signed payloads to another URL


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    """HTTPS to a validated public IP, TLS checked as the host.

    Resolving inside connect() and connecting to that exact
    address closes the DNS-rebinding TOCTOU window: there is no
    second lookup for an attacker DNS server to answer
    differently."""

    def connect(self):
        if security.allow_insecure_webhooks():
            super().connect()
            return
        addresses = security.resolve_public_addresses(
            self.host, self.port or 443)[:4]
        last_error = None
        for address in addresses:
            try:
                sock = socket.create_connection(
                    (address, self.port or 443), self.timeout,
                    self.source_address)
                break
            except OSError as exc:
                last_error = exc
        else:
            raise last_error or OSError("could not connect")
        context = self._context or ssl.create_default_context()
        try:
            self.sock = context.wrap_socket(
                sock, server_hostname=self.host)
        except Exception:
            sock.close()
            raise


class _PinnedHTTPSHandler(urllib.request.HTTPSHandler):
    def https_open(self, req):
        return self.do_open(_PinnedHTTPSConnection, req,
                            context=self._context)


def _send(url: str, body: bytes, signature: str) -> None:
    # Validate the URL shape right before sending; the pinned
    # connection resolves and checks every address itself.
    url = security.validate_webhook_url(url)
    request = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "X-Signature": signature,
        },
    )
    # ProxyHandler({}) ignores proxy environment variables,
    # which could otherwise route around the SSRF checks.
    opener = urllib.request.build_opener(
        _NoRedirect, _PinnedHTTPSHandler(),
        urllib.request.ProxyHandler({}))
    with opener.open(request, timeout=5) as response:
        response.read(1024)  # status only; body is not used


def matching_connections(conn, event: str) -> list[dict]:
    """Enabled webhook connections that may receive this event.

    Returned as plain dicts so the caller can close the database
    connection before doing network I/O.
    """
    scope = EVENT_SCOPES.get(event)
    if scope is None:
        return []
    rows = conn.execute(
        "SELECT * FROM integration_connections"
        " WHERE enabled = 1 AND method IN ('webhook', 'both')"
        " AND webhook_url IS NOT NULL AND webhook_secret IS NOT NULL"
    ).fetchall()
    result = []
    for row in rows:
        try:
            scopes = json.loads(row["scopes"] or "[]")
        except (ValueError, TypeError):
            continue  # a broken row must not block the caller
        if not isinstance(scopes, list):
            continue
        if scope in scopes:
            secret = row["webhook_secret"]
            if security.is_encrypted(secret):
                try:
                    secret = security.decrypt_secret(
                        secret, context="webhook_secret")
                except ValueError:
                    continue  # broken secret: send nothing
            else:
                # Legacy plain text: re-encrypt in place.
                try:
                    conn.execute(
                        "UPDATE integration_connections"
                        " SET webhook_secret = ? WHERE id = ?",
                        (security.encrypt_secret(
                            secret, context="webhook_secret"), row["id"]),
                    )
                except Exception:
                    pass
            result.append(
                {"webhook_url": row["webhook_url"],
                 "webhook_secret": secret}
            )
    return result


def send_to_connections(targets: list[dict], event: str, payload: dict,
                        sender=_send) -> int:
    """Send one event. Failures are ignored: a broken receiver must
    not break the app. Return how many were sent."""
    body = json.dumps({
        "event": event,
        "id": secrets.token_urlsafe(16),
        "sent_at": int(time.time()),
        "data": payload,
    }).encode("utf-8")
    sent = 0
    # Overall budget: many slow receivers must not stall the
    # request that triggered the event for minutes.
    deadline = time.monotonic() + 25
    for target in targets:
        if time.monotonic() > deadline:
            break
        try:
            sender(
                target["webhook_url"],
                body,
                sign(target["webhook_secret"], body),
            )
            sent += 1
        except Exception:
            continue
    return sent


def notify_event(conn, event: str, payload: dict, sender=_send) -> int:
    targets = matching_connections(conn, event)
    try:
        # Release any write lock (legacy-secret migration) before
        # network I/O.
        conn.commit()
    except Exception:
        pass
    return send_to_connections(targets, event, payload, sender)
