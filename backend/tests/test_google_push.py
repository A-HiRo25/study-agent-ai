"""Google sync + Web Push + Gemini connection safety tests.

All external network traffic is mocked: Google HTTP goes through a
fake ``google_sync.http_request``, push sending through a fake
``push.sender`` with a fake DNS resolver, and Gemini through a fake
``urllib.request.urlopen``. No real keys or accounts are used.
"""

import base64
import hashlib
import json
import os
import tempfile
import urllib.error
import urllib.parse
from datetime import timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

os.environ.setdefault(
    "DATABASE_PATH",
    os.path.join(tempfile.gettempdir(), "study_agent_google_push_bootstrap.db"),
)

from app import ai, clock, db, gemini, google_sync, push  # noqa: E402
from app.db import get_connection, init_db  # noqa: E402

FAKE_ACCESS = "fake-access-token-123"
FAKE_REFRESH = "fake-refresh-token-456"


def _fake_encrypt(plain: str) -> str:
    return "enc:" + base64.urlsafe_b64encode(
        plain.encode("utf-8")[::-1]
    ).decode("ascii")


def _fake_decrypt(cipher: str) -> str:
    assert cipher.startswith("enc:")
    return base64.urlsafe_b64decode(cipher[4:].encode("ascii"))[::-1].decode()


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


class FakeGoogle:
    """Programmable stand-in for google_sync.http_request."""

    def __init__(self):
        self.calls = []
        self.events = {}  # event_id -> payload
        self.drive_files = {}  # file_id -> bytes
        self.token_status = 200
        self.refresh_error = None
        self.fail_event_ids = set()
        self.expires_in = 3600
        self.granted_scope = None

    def __call__(self, method, url, headers=None, body=None,
                 max_bytes=1_000_000):
        self.calls.append((method, url, headers or {}, body))
        parsed = urllib.parse.urlparse(url)
        path = parsed.path
        if path == "/token":
            form = urllib.parse.parse_qs(body.decode("utf-8"))
            if form.get("grant_type") == ["refresh_token"] and self.refresh_error:
                return 400, json.dumps(
                    {"error": self.refresh_error}).encode()
            if self.token_status != 200:
                return self.token_status, b'{"error":"invalid_grant"}'
            return 200, json.dumps({
                "access_token": FAKE_ACCESS,
                "refresh_token": FAKE_REFRESH,
                "expires_in": self.expires_in,
                "scope": self.granted_scope
                or " ".join(google_sync.SCOPES),
                "token_type": "Bearer",
            }).encode()
        if path == "/revoke":
            return 200, b"{}"
        if path == "/oauth2/v3/userinfo":
            return 200, json.dumps(
                {"sub": "google-sub-1", "email": "user@example.com"}
            ).encode()
        if "/calendar/v3/calendars/primary/events" in path:
            return self._calendar(method, path, body)
        if "/upload/drive/v3/files" in path:
            return self._drive_upload(method, path, body)
        if "/drive/v3/files" in path:
            return self._drive(method, path, parsed)
        raise AssertionError(f"unexpected Google call: {method} {url}")

    def _calendar(self, method, path, body):
        tail = path.rsplit("/events", 1)[1].strip("/")
        if method == "POST" and not tail:
            payload = json.loads(body.decode("utf-8"))
            if payload["id"] in self.fail_event_ids:
                return 500, b"upstream secret detail"
            if payload["id"] in self.events:
                return 409, b"{}"
            self.events[payload["id"]] = payload
            return 200, json.dumps({"id": payload["id"]}).encode()
        if method == "PATCH" and tail:
            if tail in self.fail_event_ids:
                return 500, b"upstream secret detail"
            if tail not in self.events:
                return 404, b"{}"
            self.events[tail] = json.loads(body.decode("utf-8"))
            return 200, json.dumps({"id": tail}).encode()
        if method == "DELETE" and tail:
            if tail not in self.events:
                return 404, b"{}"
            del self.events[tail]
            return 204, b""
        raise AssertionError(f"unexpected calendar call {method} {path}")

    def _drive_upload(self, method, path, body):
        # Extract the JSON part after the metadata part.
        parts = body.split(b"\r\n\r\n")
        content = parts[-1].rsplit(b"\r\n--", 1)[0]
        if method == "PATCH":
            file_id = path.rsplit("/", 1)[1]
            if file_id not in self.drive_files:
                return 404, b"{}"
        else:
            file_id = "driveFileId_1234567890"
        self.drive_files[file_id] = content
        return 200, json.dumps({"id": file_id}).encode()

    def _drive(self, method, path, parsed):
        query = urllib.parse.parse_qs(parsed.query)
        if path.endswith("/drive/v3/files"):
            files = [
                {"id": fid, "name": google_sync.DRIVE_FILE_NAME,
                 "mimeType": "application/json",
                 "size": str(len(content)),
                 "modifiedTime": "2027-01-01T00:00:00Z"}
                for fid, content in self.drive_files.items()
            ]
            return 200, json.dumps({"files": files}).encode()
        file_id = path.rsplit("/", 1)[1]
        if file_id not in self.drive_files:
            return 404, b"{}"
        if query.get("alt") == ["media"]:
            return 200, self.drive_files[file_id]
        return 200, json.dumps({
            "id": file_id, "name": google_sync.DRIVE_FILE_NAME,
            "mimeType": "application/json",
            "size": str(len(self.drive_files[file_id])),
            "md5Checksum": hashlib.md5(
                self.drive_files[file_id]).hexdigest(),
            "modifiedTime": "2027-01-01T00:00:00Z",
        }).encode()


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "test.db")
    for name in ("GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET",
                 "GOOGLE_REDIRECT_URI", "VAPID_PUBLIC_KEY",
                 "VAPID_PRIVATE_KEY", "VAPID_SUBJECT",
                 "PUSH_ENDPOINT_ALLOW_ANY", "PUSH_ALLOWED_HOSTS",
                 "GEMINI_API_KEY", "GEMINI_MODEL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(google_sync, "encrypt_secret", _fake_encrypt)
    monkeypatch.setattr(google_sync, "decrypt_secret", _fake_decrypt)
    monkeypatch.setattr(push, "encrypt_secret", _fake_encrypt)
    monkeypatch.setattr(push, "decrypt_secret", _fake_decrypt)
    fake = FakeGoogle()
    monkeypatch.setattr(google_sync, "http_request", fake)
    monkeypatch.setattr(
        push, "resolver",
        lambda host, port, proto=0: [(2, 1, 6, "", ("142.250.72.14", port))],
    )
    monkeypatch.setattr(push, "_sleep", lambda seconds: None)
    init_db()
    app = FastAPI()
    app.include_router(google_sync.router)
    app.include_router(push.router)
    app.include_router(ai.router)
    with TestClient(app) as client:
        yield client, fake, monkeypatch


def _configure_google(monkeypatch):
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "client-id-123")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "client-secret-456")
    monkeypatch.setenv(
        "GOOGLE_REDIRECT_URI", "http://localhost:8000/google/auth/callback"
    )


def _configure_push(monkeypatch):
    keys = push.generate_vapid_keys()
    monkeypatch.setenv("VAPID_PUBLIC_KEY", keys["VAPID_PUBLIC_KEY"])
    monkeypatch.setenv("VAPID_PRIVATE_KEY", keys["VAPID_PRIVATE_KEY"])
    monkeypatch.setenv("VAPID_SUBJECT", "mailto:push@example.com")
    return keys


def _connect_google(client):
    start = client.post("/google/auth/start")
    assert start.status_code == 200
    url = start.json()["authorization_url"]
    state = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)["state"][0]
    callback = client.get(
        "/google/auth/callback", params={"code": "auth-code", "state": state}
    )
    assert callback.status_code == 200, callback.text
    return url


def _add_assignment(title="Report", due="2027-02-08T23:59:00+09:00",
                    status="not_started"):
    with get_connection() as conn:
        cursor = conn.execute(
            "INSERT INTO assignments (title, due_at, status) VALUES (?, ?, ?)",
            (title, due, status),
        )
        return cursor.lastrowid


# ---------------------------------------------------------------------------
# Google: configuration and OAuth
# ---------------------------------------------------------------------------

def test_google_unconfigured_is_disabled_not_broken(env):
    client, fake, _mp = env
    status = client.get("/google/status")
    assert status.status_code == 200
    assert status.json()["configured"] is False
    assert status.json()["connected"] is False
    assert client.post("/google/auth/start").status_code == 503
    assert client.post("/google/calendar/sync").status_code == 503
    assert client.post("/google/drive/upload").status_code == 503
    assert fake.calls == []


def test_pkce_pair_is_s256(env):
    verifier, challenge = google_sync.make_pkce_pair()
    assert 43 <= len(verifier) <= 128
    expected = _b64(hashlib.sha256(verifier.encode("ascii")).digest())
    assert challenge == expected


def test_oauth_flow_scopes_state_and_encrypted_tokens(env):
    client, fake, monkeypatch = env
    _configure_google(monkeypatch)
    url = _connect_google(client)
    params = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
    assert params["code_challenge_method"] == ["S256"]
    assert params["scope"][0].split() == list(google_sync.SCOPES)
    assert url.startswith("https://accounts.google.com/")
    # Token exchange carried the verifier and the client secret only
    # to the fixed token host.
    token_calls = [c for c in fake.calls if c[1].endswith("/token")]
    form = urllib.parse.parse_qs(token_calls[0][3].decode())
    assert form["code_verifier"][0]
    # Stored tokens are encrypted; plaintext appears nowhere in the DB.
    with get_connection() as conn:
        row = conn.execute(
            "SELECT access_token_enc, refresh_token_enc, google_sub"
            " FROM google_oauth_tokens"
        ).fetchone()
        states = conn.execute(
            "SELECT COUNT(*) FROM google_oauth_states").fetchone()[0]
    assert FAKE_ACCESS not in row[0] and FAKE_REFRESH not in row[1]
    assert _fake_decrypt(row[0]) == FAKE_ACCESS
    assert row[2] == "google-sub-1"
    assert states == 0  # consumed
    status = client.get("/google/status").json()
    assert status["connected"] is True
    assert status["email"] == "user@example.com"
    assert FAKE_ACCESS not in json.dumps(status)


def test_oauth_state_replay_and_cookie_mismatch_rejected(env):
    client, fake, monkeypatch = env
    _configure_google(monkeypatch)
    start = client.post("/google/auth/start")
    url = start.json()["authorization_url"]
    state = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)["state"][0]
    # Wrong cookie: rejected, and the state is burned either way.
    client.cookies.clear()
    bad = client.get("/google/auth/callback",
                     params={"code": "c", "state": state})
    assert bad.status_code == 400
    # Replay with the right cookie now also fails (one-time use).
    cookie = start.headers["set-cookie"].split(";")[0].split("=", 1)[1]
    client.cookies.set(google_sync.STATE_COOKIE, cookie,
                       domain="testserver.local")
    replay = client.get("/google/auth/callback",
                        params={"code": "c", "state": state})
    assert replay.status_code == 400
    # Unknown state fails too, without any token exchange.
    unknown = client.get("/google/auth/callback",
                         params={"code": "c", "state": "nope"})
    assert unknown.status_code == 400
    assert [c for c in fake.calls if c[1].endswith("/token")] == []


def test_oauth_expired_state_rejected(env):
    _client, _fake, monkeypatch = env
    _configure_google(monkeypatch)
    with get_connection() as conn:
        url, cookie = google_sync.start_authorization(conn)
        state = urllib.parse.parse_qs(
            urllib.parse.urlparse(url).query)["state"][0]
        conn.execute(
            "UPDATE google_oauth_states SET expires_at = ?",
            ((clock.now_jst() - timedelta(minutes=1)).isoformat(),),
        )
    with get_connection() as conn:
        with pytest.raises(google_sync.GoogleError):
            google_sync.complete_authorization(conn, "code", state, cookie)


def test_http_layer_refuses_non_google_hosts(env, monkeypatch):
    _client, _fake, _mp = env
    monkeypatch.setattr(google_sync, "http_request",
                        google_sync._http_request)
    with pytest.raises(google_sync.GoogleError):
        google_sync._http_request("GET", "https://example.com/token")
    with pytest.raises(google_sync.GoogleError):
        google_sync._http_request("GET", "http://oauth2.googleapis.com/token")


def test_disconnect_revokes_and_deletes_tokens(env):
    client, fake, monkeypatch = env
    _configure_google(monkeypatch)
    _connect_google(client)
    assert client.post("/google/disconnect").json() == {"connected": False}
    assert any(c[1].endswith("/revoke") for c in fake.calls)
    revoke_body = [c[3] for c in fake.calls if c[1].endswith("/revoke")][0]
    assert FAKE_REFRESH.encode() in revoke_body  # refresh revokes both
    with get_connection() as conn:
        assert conn.execute(
            "SELECT COUNT(*) FROM google_oauth_tokens").fetchone()[0] == 0
    assert client.get("/google/status").json()["connected"] is False


def test_refresh_and_invalid_grant(env):
    client, fake, monkeypatch = env
    _configure_google(monkeypatch)
    _connect_google(client)
    _add_assignment()
    # Expire the access token: sync must refresh first.
    with get_connection() as conn:
        conn.execute("UPDATE google_oauth_tokens SET expires_at = ?",
                     ((clock.now_jst() - timedelta(hours=1)).isoformat(),))
    assert client.post("/google/calendar/sync").status_code == 200
    refresh_forms = [
        urllib.parse.parse_qs(c[3].decode())
        for c in fake.calls if c[1].endswith("/token")
    ]
    assert any(f.get("grant_type") == ["refresh_token"]
               for f in refresh_forms)
    # Now the refresh token is revoked at Google: clear + reconnect.
    fake.refresh_error = "invalid_grant"
    with get_connection() as conn:
        conn.execute("UPDATE google_oauth_tokens SET expires_at = ?",
                     ((clock.now_jst() - timedelta(hours=1)).isoformat(),))
    response = client.post("/google/calendar/sync")
    assert response.status_code == 409
    assert FAKE_REFRESH not in response.text
    status = client.get("/google/status").json()
    assert status["needs_reconnect"] is True
    assert status["connected"] is False


# ---------------------------------------------------------------------------
# Google: calendar sync idempotency
# ---------------------------------------------------------------------------

def test_calendar_sync_create_skip_update_delete(env):
    client, fake, monkeypatch = env
    _configure_google(monkeypatch)
    _connect_google(client)
    first = _add_assignment("Report")
    _add_assignment("Done thing", status="done")
    result = client.post("/google/calendar/sync").json()
    assert result["created"] == 1 and result["errors"] == []
    assert len(fake.events) == 1  # done assignments are not synced
    # Re-running creates nothing new.
    result = client.post("/google/calendar/sync").json()
    assert result["unchanged"] == 1 and len(fake.events) == 1
    # Changing the deadline patches the same event.
    with get_connection() as conn:
        conn.execute(
            "UPDATE assignments SET due_at = '2027-02-10T23:59:00+09:00'"
            " WHERE id = ?", (first,))
    result = client.post("/google/calendar/sync").json()
    assert result["updated"] == 1 and len(fake.events) == 1
    event = next(iter(fake.events.values()))
    assert event["start"]["dateTime"].startswith("2027-02-10")
    # Marking done deletes the event.
    with get_connection() as conn:
        conn.execute("UPDATE assignments SET status = 'done' WHERE id = ?",
                     (first,))
    result = client.post("/google/calendar/sync").json()
    assert result["deleted"] == 1 and fake.events == {}


def test_calendar_sync_recovers_from_remote_delete_and_partial_failure(env):
    client, fake, monkeypatch = env
    _configure_google(monkeypatch)
    _connect_google(client)
    keep = _add_assignment("Keep")
    flaky = _add_assignment("Flaky", due="2027-02-09T23:59:00+09:00")
    flaky_event = google_sync._event_id_for(flaky)
    fake.fail_event_ids.add(flaky_event)
    result = client.post("/google/calendar/sync").json()
    # Partial success: one created, one recorded error, no upstream
    # body text leaks into the error.
    assert result["created"] == 1
    assert len(result["errors"]) == 1
    assert "upstream secret" not in json.dumps(result)
    fake.fail_event_ids.clear()
    result = client.post("/google/calendar/sync").json()
    assert result["created"] == 1 and len(fake.events) == 2
    # Event deleted on Google's side + local change: recreated,
    # still exactly one event per assignment.
    del fake.events[google_sync._event_id_for(keep)]
    with get_connection() as conn:
        conn.execute("UPDATE assignments SET title = 'Keep v2' WHERE id = ?",
                     (keep,))
    result = client.post("/google/calendar/sync").json()
    assert result["errors"] == [] and len(fake.events) == 2
    assert fake.events[google_sync._event_id_for(keep)]["summary"] == "Keep v2"


# ---------------------------------------------------------------------------
# Google: Drive
# ---------------------------------------------------------------------------

def test_drive_upload_preview_and_confirmed_import(env):
    client, fake, monkeypatch = env
    _configure_google(monkeypatch)
    _connect_google(client)
    _add_assignment("Report")
    # A secret setting must never travel to Drive.
    with get_connection() as conn:
        conn.execute(
            "INSERT INTO settings (key, value) VALUES ('gemini_api_key', ?)",
            (json.dumps("secret-key-value"),),
        )
    uploaded = client.post("/google/drive/upload")
    assert uploaded.status_code == 200, uploaded.text
    file_id = uploaded.json()["file_id"]
    stored = fake.drive_files[file_id].decode("utf-8")
    assert "secret-key-value" not in stored
    assert json.loads(stored)["assignments"][0]["title"] == "Report"
    # Second upload updates the same file instead of duplicating.
    assert client.post("/google/drive/upload").json()["file_id"] == file_id
    assert len(fake.drive_files) == 1
    # Preview shows counts only and writes nothing.
    preview = client.post("/google/drive/download-preview",
                          json={"file_id": file_id})
    assert preview.status_code == 200
    assert preview.json()["counts"]["assignments"] == 1
    assert "Report" not in preview.text
    # Import needs explicit confirm.
    refused = client.post("/google/drive/import", json={"file_id": file_id})
    assert refused.status_code == 422
    md5 = preview.json()["md5_checksum"]
    assert md5
    # A checksum that does not match the preview is refused.
    stale = client.post("/google/drive/import", json={
        "file_id": file_id, "confirm": True, "md5_checksum": "0" * 32})
    assert stale.status_code == 409
    imported = client.post("/google/drive/import", json={
        "file_id": file_id, "confirm": True, "md5_checksum": md5})
    assert imported.status_code == 200, imported.text
    assert imported.json()["imported"]["assignments"] == 1


def test_drive_rejects_bad_file_id_and_bad_content(env):
    client, fake, monkeypatch = env
    _configure_google(monkeypatch)
    _connect_google(client)
    for bad_id in ("../etc/passwd", "short", "a b c d e f g h i j"):
        response = client.post("/google/drive/download-preview",
                               json={"file_id": bad_id})
        assert response.status_code == 422
    fake.drive_files["badContentFile_12345"] = b'{"version": 99}'
    response = client.post(
        "/google/drive/download-preview",
        json={"file_id": "badContentFile_12345"})
    assert response.status_code == 422


# ---------------------------------------------------------------------------
# Web Push
# ---------------------------------------------------------------------------

GOOD_ENDPOINT = "https://fcm.googleapis.com/fcm/send/abc123token"
def _real_p256dh() -> str:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    key = ec.generate_private_key(ec.SECP256R1())
    raw = key.public_key().public_bytes(
        serialization.Encoding.X962,
        serialization.PublicFormat.UncompressedPoint)
    return _b64(raw)


GOOD_KEYS = {"p256dh": _real_p256dh(), "auth": _b64(b"\x02" * 16)}


def test_push_unconfigured_is_disabled(env):
    client, _fake, _mp = env
    status = client.get("/push/status").json()
    assert status["configured"] is False
    assert status["public_key"] is None
    assert client.post("/push/subscriptions", json={
        "endpoint": GOOD_ENDPOINT, "keys": GOOD_KEYS}).status_code == 503
    assert client.post("/push/test").status_code == 503
    # The notification hook is a quiet no-op when unconfigured.
    with get_connection() as conn:
        result = push.send_push_for_notification(
            conn, {"title": "Secret assignment title"})
    assert result["skipped"] is True


def test_push_subscribe_encrypts_and_status_hides_secrets(env):
    client, _fake, monkeypatch = env
    keys = _configure_push(monkeypatch)
    response = client.post("/push/subscriptions", json={
        "endpoint": GOOD_ENDPOINT, "keys": GOOD_KEYS})
    assert response.status_code == 200, response.text
    with get_connection() as conn:
        row = conn.execute(
            "SELECT endpoint_enc, p256dh_enc, auth_enc"
            " FROM push_subscriptions").fetchone()
    assert GOOD_ENDPOINT not in row[0]
    assert GOOD_KEYS["p256dh"] not in row[1]
    assert _fake_decrypt(row[0]) == GOOD_ENDPOINT
    status = client.get("/push/status").json()
    assert status["configured"] is True
    assert status["public_key"] == keys["VAPID_PUBLIC_KEY"]
    assert status["subscriptions"] == 1
    assert keys["VAPID_PRIVATE_KEY"] not in json.dumps(status)
    # Re-subscribing the same endpoint updates, not duplicates.
    client.post("/push/subscriptions", json={
        "endpoint": GOOD_ENDPOINT, "keys": GOOD_KEYS})
    assert client.get("/push/status").json()["subscriptions"] == 1
    removed = client.post("/push/subscriptions/delete",
                          json={"endpoint": GOOD_ENDPOINT})
    assert removed.json()["removed"] is True
    assert client.get("/push/status").json()["subscriptions"] == 0


def test_push_endpoint_ssrf_validation(env, monkeypatch):
    _client, _fake, _mp = env
    _configure_push(monkeypatch)
    bad_endpoints = [
        "http://fcm.googleapis.com/fcm/send/x",          # not https
        "https://127.0.0.1/push",                        # loopback literal
        "https://10.0.0.5/push",                         # private literal
        "https://[::ffff:127.0.0.1]/push",               # mapped loopback
        "https://169.254.169.254/latest/meta-data",      # cloud metadata
        "https://localhost/push",
        "https://evil.example.com/push",                 # not a push service
        "https://fcm.googleapis.com:8443/push",          # odd port
        "https://user:pass@fcm.googleapis.com/push",     # credentials
        "https://fcm.googleapis.com/push#fragment",
    ]
    for endpoint in bad_endpoints:
        with pytest.raises(push.PushError):
            push.validate_endpoint(endpoint)
    assert push.validate_endpoint(GOOD_ENDPOINT) == GOOD_ENDPOINT
    # A known push host resolving to a private IP is still refused.
    monkeypatch.setattr(
        push, "resolver",
        lambda host, port, proto=0: [(2, 1, 6, "", ("192.168.1.10", port))],
    )
    with pytest.raises(push.PushError):
        push.validate_endpoint(GOOD_ENDPOINT)
    # Bad keys are refused.
    with pytest.raises(push.PushError):
        push._validate_keys(_b64(b"short"), GOOD_KEYS["auth"])
    with pytest.raises(push.PushError):
        push._validate_keys(GOOD_KEYS["p256dh"], _b64(b"tiny"))


def test_push_send_payload_minimal_and_410_deletes(env, monkeypatch):
    client, _fake, _mp = env
    _configure_push(monkeypatch)
    client.post("/push/subscriptions", json={
        "endpoint": GOOD_ENDPOINT, "keys": GOOD_KEYS})
    sent = []

    def fake_sender(subscription, payload, config):
        sent.append((subscription, payload))
        return 410  # subscription gone

    monkeypatch.setattr(push, "sender", fake_sender)
    with get_connection() as conn:
        result = push.send_push_for_notification(
            conn, {"title": "My secret assignment", "body": "details"})
    assert result == {"sent": 0, "removed": 1, "failed": 0}
    payload = json.loads(sent[0][1])
    assert payload == {"title": "study-agent-ai", "count": 1, "url": "/"}
    assert "secret" not in sent[0][1]
    assert client.get("/push/status").json()["subscriptions"] == 0


def test_push_send_retries_are_capped(env, monkeypatch):
    client, _fake, _mp = env
    _configure_push(monkeypatch)
    client.post("/push/subscriptions", json={
        "endpoint": GOOD_ENDPOINT, "keys": GOOD_KEYS})
    attempts = []
    monkeypatch.setattr(
        push, "sender",
        lambda sub, payload, config: attempts.append(1) or 500)
    with get_connection() as conn:
        result = push.send_push(conn)
    assert result["failed"] == 1
    assert len(attempts) == push.MAX_SEND_ATTEMPTS == 3
    # Subscription survives transient failure for a later retry.
    assert client.get("/push/status").json()["subscriptions"] == 1
    # Success path.
    monkeypatch.setattr(push, "sender", lambda sub, payload, config: 201)
    with get_connection() as conn:
        assert push.send_push(conn)["sent"] == 1


def test_vapid_key_generation_round_trip(env, monkeypatch):
    keys = push.generate_vapid_keys()
    monkeypatch.setenv("VAPID_PUBLIC_KEY", keys["VAPID_PUBLIC_KEY"])
    monkeypatch.setenv("VAPID_PRIVATE_KEY", keys["VAPID_PRIVATE_KEY"])
    monkeypatch.setenv("VAPID_SUBJECT", "https://example.com/contact")
    assert push._config() is not None
    # A mismatched pair is treated as unconfigured, not half-working.
    other = push.generate_vapid_keys()
    monkeypatch.setenv("VAPID_PUBLIC_KEY", other["VAPID_PUBLIC_KEY"])
    assert push._config() is None


# ---------------------------------------------------------------------------
# Gemini connection safety (no real key)
# ---------------------------------------------------------------------------

class _FakeResponse:
    def __init__(self, payload: dict):
        self._raw = json.dumps(payload).encode()

    def read(self, _limit=-1):
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def _gemini_ok_payload(text="hello"):
    return {"candidates": [{"content": {"parts": [{"text": text}]}}]}


def test_gemini_request_host_fixed_and_key_in_header_only(env, monkeypatch):
    seen = {}

    def fake_urlopen(request, timeout=None):
        seen["url"] = request.full_url
        seen["headers"] = dict(request.header_items())
        seen["unredirected"] = dict(request.unredirected_hdrs)
        return _FakeResponse(_gemini_ok_payload())

    monkeypatch.setattr(gemini, "_urlopen", fake_urlopen)
    assert gemini.generate_text("fake-key-xyz", "hi") == "hello"
    parsed = urllib.parse.urlparse(seen["url"])
    assert parsed.scheme == "https"
    assert parsed.hostname == "generativelanguage.googleapis.com"
    assert "fake-key-xyz" not in seen["url"]
    all_headers = {k.lower(): v for k, v in
                   {**seen["headers"], **seen["unredirected"]}.items()}
    assert all_headers.get("x-goog-api-key") == "fake-key-xyz"


@pytest.mark.parametrize("code", [400, 401, 403, 429, 500])
def test_gemini_http_errors_are_safe(env, monkeypatch, code):
    def fake_urlopen(request, timeout=None):
        raise urllib.error.HTTPError(
            request.full_url, code, "err", {},
            None)

    monkeypatch.setattr(gemini, "_urlopen", fake_urlopen)
    with pytest.raises(gemini.AiError) as excinfo:
        gemini.generate_text("fake-key-xyz", "hi")
    message = str(excinfo.value)
    assert str(code) in message
    assert "fake-key-xyz" not in message


def test_gemini_timeout_and_bad_model_are_safe(env, monkeypatch):
    def fake_urlopen(request, timeout=None):
        raise TimeoutError("timed out")

    monkeypatch.setattr(gemini, "_urlopen", fake_urlopen)
    with pytest.raises(gemini.AiError) as excinfo:
        gemini.generate_text("fake-key-xyz", "hi")
    assert "fake-key-xyz" not in str(excinfo.value)
    # A hostile model name cannot move the request to another host.
    monkeypatch.setenv("GEMINI_MODEL", "../../evil.example.com/x")
    with pytest.raises(gemini.AiError):
        gemini.generate_text("fake-key-xyz", "hi")


def test_gemini_key_unset_and_invalid_format(env):
    client, _fake, _mp = env
    status = client.get("/settings/api-key").json()
    assert status["configured"] is False
    bad = client.put("/settings/api-key", json={"api_key": "has space in it"})
    assert bad.status_code == 422
    assert "has space" not in bad.text  # input is never echoed
    saved = client.put("/settings/api-key",
                       json={"api_key": "fake-key-12345678"})
    assert saved.status_code == 200
    assert saved.json()["configured"] is True
    assert "fake-key-12345678" not in saved.text
    assert saved.json()["masked"].endswith("5678")
    with get_connection() as conn:
        with pytest.raises(Exception):
            # require_api_key works when set; delete then it 503s.
            client.delete("/settings/api-key")
            ai.require_api_key(conn)


def test_calendar_sync_truncated_never_deletes_omitted(env, monkeypatch):
    client, fake, _mp = env
    _configure_google(monkeypatch)
    _connect_google(client)
    keep = _add_assignment("Beyond limit")
    event_id = google_sync._event_id_for(keep)
    fake.events[event_id] = {"id": event_id}
    with get_connection() as conn:
        google_sync.ensure_tables(conn)
        conn.execute(
            "INSERT INTO google_calendar_events VALUES (?, ?, ?, ?, NULL, NULL)",
            (keep, event_id, "google-sub-1", "hash"))
        conn.executemany(
            "INSERT INTO assignments (title, due_at, status)"
            " VALUES (?, '2027-01-01T00:00:00+09:00', 'not_started')",
            [(f"Filler {i}",) for i in range(google_sync.MAX_SYNC_ITEMS)],
        )
    result = client.post("/google/calendar/sync").json()
    assert result["truncated"] is True
    assert event_id in fake.events  # not deleted by the cleanup loop


def test_oauth_declined_scope_is_not_connected(env):
    client, fake, monkeypatch = env
    _configure_google(monkeypatch)
    fake.granted_scope = "openid email"
    start = client.post("/google/auth/start")
    url = start.json()["authorization_url"]
    state = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)["state"][0]
    callback = client.get("/google/auth/callback",
                          params={"code": "c", "state": state})
    assert callback.status_code == 400
    assert client.get("/google/status").json()["connected"] is False
    assert any(c[1].endswith("/revoke") for c in fake.calls)


def test_push_redirect_is_terminal_and_nat64_rejected(env, monkeypatch):
    client, _fake, _mp = env
    _configure_push(monkeypatch)
    client.post("/push/subscriptions", json={
        "endpoint": GOOD_ENDPOINT, "keys": GOOD_KEYS})
    attempts = []
    monkeypatch.setattr(
        push, "sender",
        lambda sub, payload, config: attempts.append(1) or 302)
    with get_connection() as conn:
        assert push.send_push(conn)["failed"] == 1
    assert len(attempts) == 1  # no retries on redirect
    monkeypatch.setenv("PUSH_ENDPOINT_ALLOW_ANY", "1")
    for endpoint in ("https://[64:ff9b::a9fe:a9fe]/push",
                     "https://[2002:7f00:1::]/push",
                     "https://@fcm.googleapis.com/push"):
        with pytest.raises(push.PushError):
            push.validate_endpoint(endpoint)
