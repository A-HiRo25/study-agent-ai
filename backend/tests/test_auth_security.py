"""Auth, per-user isolation, encryption, SSRF, and header tests."""

import hashlib
import json
import os
import socket
import sqlite3
import stat
import tempfile
import time

import pytest
from fastapi.testclient import TestClient

os.environ.setdefault(
    "DATABASE_PATH",
    os.path.join(tempfile.gettempdir(), "study_agent_auth_bootstrap.db"),
)

from app import auth, db, security  # noqa: E402
from app.db import init_db  # noqa: E402
from app.integrations import webhooks  # noqa: E402
from app.main import app  # noqa: E402

H = {"X-Requested-With": "fetch"}
PASSWORD = "correct horse battery staple"
PASSWORD2 = "another strong passphrase 42"


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "test.db")
    for name in ("AUTH_REQUIRED", "ALLOW_INSECURE_WEBHOOKS",
                 "APP_ENCRYPTION_KEY", "GEMINI_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("COOKIE_SECURE", "0")
    monkeypatch.setenv("ALLOWED_HOSTS", "testserver,localhost,127.0.0.1")
    init_db()
    auth.init_auth_db()
    with TestClient(app) as test_client:
        yield test_client


def register(client, email="user@example.com", password=PASSWORD):
    return client.post("/auth/register", headers=H,
                       json={"email": email, "password": password})


def login(client, email="user@example.com", password=PASSWORD):
    return client.post("/auth/login", headers=H,
                       json={"email": email, "password": password})


def make_todo(client, title):
    res = client.post("/todos", headers=H,
                      json={"title": title, "due_at": "2027-02-01T14:00:00Z"})
    assert res.status_code == 201, res.text
    return res.json()


def audit_rows():
    conn = sqlite3.connect(db.auth_db_path())
    try:
        return conn.execute(
            "SELECT event, user_id, ip_hash, detail FROM audit_log"
        ).fetchall()
    finally:
        conn.close()


def test_local_mode_without_accounts_needs_no_login(client):
    assert client.get("/todos").status_code == 200
    me = client.get("/auth/me").json()
    assert me["local_mode"] is True and me["authenticated"] is False


def test_register_login_logout_and_cookie_flags(client):
    res = register(client, email="  User@Example.COM ")
    assert res.status_code == 201, res.text
    assert res.json()["email"] == "user@example.com"
    cookie = res.headers["set-cookie"]
    assert "HttpOnly" in cookie and "SameSite=lax" in cookie
    assert client.get("/auth/me").json()["authenticated"] is True
    assert client.get("/todos").status_code == 200

    assert client.post("/auth/logout", headers=H).status_code == 200
    assert client.get("/todos").status_code == 401

    assert login(client).status_code == 200
    assert client.get("/todos").status_code == 200


def test_session_required_once_account_exists(client):
    register(client)
    with TestClient(app) as anon:
        assert anon.get("/health").status_code == 200
        assert anon.get("/todos").status_code == 401
        assert anon.get("/settings").status_code == 401
        assert anon.post("/todos", headers=H, json={
            "title": "x", "due_at": "2027-02-01T14:00:00Z"}).status_code == 401


def test_auth_required_env_blocks_local_mode(client, monkeypatch):
    monkeypatch.setenv("AUTH_REQUIRED", "1")
    assert client.get("/todos").status_code == 401
    assert register(client).status_code == 201
    assert client.get("/todos").status_code == 200


def test_wrong_password_and_unknown_user_look_the_same(client):
    register(client)
    client.post("/auth/logout", headers=H)
    wrong = login(client, password="wrong password here")
    unknown = login(client, email="nobody@example.com",
                    password="wrong password here")
    assert wrong.status_code == unknown.status_code == 401
    assert wrong.json() == unknown.json()


def test_weak_password_and_duplicate_email(client):
    assert register(client, password="short").status_code == 422
    assert register(client, password="password1234").status_code == 422
    assert register(client, email="not-an-email").status_code == 422
    assert register(client).status_code == 201
    with TestClient(app) as other:
        dup = register(other)
        assert dup.status_code == 409
        assert "already" not in dup.json()["detail"].lower() or \
            "if you already" in dup.json()["detail"].lower()


def test_csrf_header_and_origin_checks(client):
    register(client)
    # Missing custom header on a mutation.
    res = client.post("/todos",
                      json={"title": "x", "due_at": "2027-02-01T14:00:00Z"})
    assert res.status_code == 403
    # Evil origin even with the header.
    res = client.post("/todos",
                      headers={**H, "Origin": "https://evil.example.com"},
                      json={"title": "x", "due_at": "2027-02-01T14:00:00Z"})
    assert res.status_code == 403
    # Allowed frontend origin.
    res = client.post("/todos",
                      headers={**H, "Origin": "http://localhost:3000"},
                      json={"title": "ok", "due_at": "2027-02-01T14:00:00Z"})
    assert res.status_code == 201


def test_users_cannot_see_each_others_todos(client):
    register(client, email="a@example.com")
    make_todo(client, "A only")
    with TestClient(app) as other:
        register(other, email="b@example.com")
        assert other.get("/todos").json() == []
        make_todo(other, "B only")
        titles = [t["title"] for t in other.get("/todos").json()]
        assert titles == ["B only"]
    titles = [t["title"] for t in client.get("/todos").json()]
    assert titles == ["A only"]
    # Separate database files on disk.
    assert db.user_db_path(1).exists() and db.user_db_path(2).exists()


def test_first_account_inherits_legacy_data_once(client):
    make_todo(client, "legacy todo")  # local mode, legacy DB
    register(client, email="first@example.com")
    titles = [t["title"] for t in client.get("/todos").json()]
    assert titles == ["legacy todo"]
    # Legacy file was emptied so local mode cannot serve it again.
    conn = sqlite3.connect(db.DB_PATH)
    try:
        count = conn.execute("SELECT COUNT(*) FROM assignments").fetchone()[0]
    finally:
        conn.close()
    assert count == 0
    with TestClient(app) as other:
        register(other, email="second@example.com")
        assert other.get("/todos").json() == []


def test_session_idle_and_absolute_expiry(client):
    register(client)
    conn = sqlite3.connect(db.auth_db_path())
    conn.execute("UPDATE sessions SET last_seen_at = ?",
                 (time.time() - auth.SESSION_IDLE_SECONDS - 10,))
    conn.commit(); conn.close()
    assert client.get("/todos").status_code == 401

    login(client)
    conn = sqlite3.connect(db.auth_db_path())
    conn.execute("UPDATE sessions SET created_at = ?, last_seen_at = ?",
                 (time.time() - auth.SESSION_ABSOLUTE_SECONDS - 10,
                  time.time()))
    conn.commit(); conn.close()
    assert client.get("/todos").status_code == 401


def test_password_change_revokes_other_sessions(client):
    register(client)
    with TestClient(app) as other:
        login(other)
        assert other.get("/todos").status_code == 200
        res = client.post("/auth/change-password", headers=H, json={
            "current_password": PASSWORD, "new_password": PASSWORD2})
        assert res.status_code == 200
        assert other.get("/todos").status_code == 401
        assert client.get("/todos").status_code == 200
        client.post("/auth/logout", headers=H)
        assert login(client).status_code == 401
        assert login(client, password=PASSWORD2).status_code == 200


def test_login_rate_limit_lockout(client):
    register(client)
    client.post("/auth/logout", headers=H)
    for _ in range(auth.LOGIN_MAX_FAILURES):
        assert login(client, password="wrong password here").status_code == 401
    res = login(client)  # even the correct password waits now
    assert res.status_code == 429
    assert int(res.headers["retry-after"]) > 0


def test_rate_limiter_unit(client):
    key = "unit-test-key"
    assert security.rate_limiter.check("unit", key, 2, 60) is None
    assert security.rate_limiter.check("unit", key, 2, 60) is None
    assert security.rate_limiter.check("unit", key, 2, 60) is not None


def test_api_key_encrypted_at_rest(client):
    register(client)
    secret = "AIzaSyDUMMYKEYFORTESTING1234567890"
    res = client.put("/settings/api-key", headers=H, json={"api_key": secret})
    assert res.status_code == 200
    assert res.json()["configured"] is True
    assert secret not in res.text
    raw = db.user_db_path(1).read_bytes()
    assert secret.encode() not in raw
    conn = sqlite3.connect(db.user_db_path(1))
    try:
        stored = conn.execute(
            "SELECT value FROM settings WHERE key = 'gemini_api_key'"
        ).fetchone()[0]
    finally:
        conn.close()
    assert "enc:v1:" in stored
    assert client.delete("/settings/api-key", headers=H).status_code == 200


def test_legacy_plaintext_api_key_migrated_on_read(client):
    secret = "AIzaSyLEGACYPLAINTEXTKEY123456"
    conn = sqlite3.connect(db.DB_PATH)
    conn.execute(
        "INSERT INTO settings (key, value) VALUES ('gemini_api_key', ?)",
        (json.dumps(secret),))
    conn.commit(); conn.close()
    res = client.get("/settings/api-key")
    assert res.json()["configured"] is True
    conn = sqlite3.connect(db.DB_PATH)
    try:
        stored = conn.execute(
            "SELECT value FROM settings WHERE key = 'gemini_api_key'"
        ).fetchone()[0]
    finally:
        conn.close()
    assert secret not in stored and "enc:v1:" in stored


def test_encrypt_decrypt_roundtrip_and_tamper(client):
    blob = security.encrypt_secret("hello secret", context="test")
    assert blob.startswith("enc:v1:") and "hello" not in blob
    assert security.decrypt_secret(blob, context="test") == "hello secret"
    with pytest.raises(ValueError):
        security.decrypt_secret(blob, context="other")
    with pytest.raises(ValueError):
        security.decrypt_secret(blob[:-4] + "AAAA", context="test")
    key_file = db.DB_PATH.parent / ".encryption-key"
    assert key_file.exists()
    assert stat.S_IMODE(key_file.stat().st_mode) == 0o600


def test_ssrf_webhook_url_registration_blocked(client):
    register(client)
    for url in (
        "https://127.0.0.1/hook",
        "https://10.0.0.5/hook",
        "https://192.168.1.1/hook",
        "https://169.254.169.254/latest/meta-data/",
        "https://[::1]/hook",
        "https://localhost/hook",
        "http://example.com/hook",
        "https://user:pass@example.com/hook",
        "https://0x7f000001/hook",
        "https://2130706433/hook",
    ):
        res = client.post("/integrations/connections", headers=H, json={
            "name": "bad", "method": "webhook", "scopes": [],
            "webhook_url": url})
        assert res.status_code == 422, url


def test_ssrf_send_time_resolution_blocked(client, monkeypatch):
    with pytest.raises(ValueError):
        webhooks._send("https://127.0.0.1/hook", b"{}", "sha256=x")

    def fake_getaddrinfo(host, port, type=0, **kwargs):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "",
                 ("169.254.169.254", port))]

    monkeypatch.setattr(security.socket, "getaddrinfo", fake_getaddrinfo)
    with pytest.raises(ValueError):
        security.validate_webhook_url("https://hooks.example.com/x",
                                      resolve=True)


def test_webhook_secret_encrypted_and_signed(client):
    register(client)
    res = client.post("/integrations/connections", headers=H, json={
        "name": "hook", "method": "webhook", "scopes": ["deadlines"],
        "webhook_url": "https://example.com/hook"})
    assert res.status_code == 201, res.text
    plain_secret = res.json()["webhook_secret"]
    conn_id = res.json()["id"]
    client.put(f"/integrations/connections/{conn_id}", headers=H,
               json={"enabled": True})
    conn = sqlite3.connect(db.user_db_path(1))
    try:
        stored = conn.execute(
            "SELECT webhook_secret FROM integration_connections WHERE id = ?",
            (conn_id,)).fetchone()[0]
    finally:
        conn.close()
    assert stored.startswith("enc:v1:") and plain_secret not in stored

    sent = []
    with db.get_connection(db.user_db_path(1)) as user_conn:
        count = webhooks.notify_event(
            user_conn, "deadline_approaching", {"id": 1},
            sender=lambda url, body, sig: sent.append((url, body, sig)))
    assert count == 1
    assert sent[0][2] == webhooks.sign(plain_secret, sent[0][1])


def test_integration_token_maps_to_owner(client):
    register(client, email="a@example.com")
    make_todo(client, "A deadline")
    res = client.post("/integrations/connections", headers=H, json={
        "name": "assistant", "method": "api", "scopes": ["deadlines"]})
    assert res.status_code == 201, res.text
    token = res.json()["token"]
    conn_id = res.json()["id"]
    client.put(f"/integrations/connections/{conn_id}", headers=H,
               json={"enabled": True})

    with TestClient(app) as anon:  # no session cookie at all
        data = anon.get("/integrations/data",
                        headers={"X-Integration-Token": token})
        assert data.status_code == 200, data.text
        titles = [d["title"] for d in data.json()["deadlines"]]
        assert titles == ["A deadline"]
        bad = anon.get("/integrations/data",
                       headers={"X-Integration-Token": "nope"})
        assert bad.status_code == 401

    # Revoking the token cuts access immediately.
    client.delete(f"/integrations/connections/{conn_id}/token", headers=H)
    with TestClient(app) as anon:
        res = anon.get("/integrations/data",
                       headers={"X-Integration-Token": token})
        assert res.status_code == 401


def test_security_headers(client):
    res = client.get("/health")
    assert res.headers["content-security-policy"].startswith("default-src 'none'")
    assert res.headers["x-content-type-options"] == "nosniff"
    assert res.headers["x-frame-options"] == "DENY"
    assert res.headers["referrer-policy"] == "no-referrer"
    assert res.headers["cache-control"] == "no-store"
    assert res.headers["x-request-id"]
    assert "strict-transport-security" not in res.headers  # http only
    register(client)
    with TestClient(app) as anon:
        denied = anon.get("/todos")
        assert denied.status_code == 401
        assert denied.headers["x-content-type-options"] == "nosniff"


def test_account_deletion_erases_everything(client):
    register(client)
    make_todo(client, "to be deleted")
    res = client.post("/integrations/connections", headers=H, json={
        "name": "assistant", "method": "api", "scopes": ["deadlines"]})
    token = res.json()["token"]
    assert db.user_db_path(1).exists()

    wrong = client.post("/auth/delete-account", headers=H,
                        json={"password": "wrong password here"})
    assert wrong.status_code == 401
    assert db.user_db_path(1).exists()

    res = client.post("/auth/delete-account", headers=H,
                      json={"password": PASSWORD})
    assert res.status_code == 200
    assert not db.user_db_path(1).exists()
    assert not (db.DB_PATH.parent / "users" / "1.db-wal").exists()
    # Session and integration token are dead; login fails.
    assert client.get("/auth/me").json()["authenticated"] is False
    assert login(client).status_code == 401
    conn = sqlite3.connect(db.auth_db_path())
    try:
        assert conn.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0
        assert conn.execute(
            "SELECT COUNT(*) FROM integration_token_index").fetchone()[0] == 0
        assert conn.execute(
            "SELECT COUNT(*) FROM sessions").fetchone()[0] == 0
    finally:
        conn.close()
    events = [row[0] for row in audit_rows()]
    assert "account_deleted" in events
    # Deleting the last account does not reopen local mode.
    assert client.get("/todos").status_code == 401
    assert token not in json.dumps(audit_rows())


def test_audit_log_has_events_but_no_secrets(client):
    register(client)
    secret = "AIzaSyAUDITTESTKEY1234567890123"
    client.put("/settings/api-key", headers=H, json={"api_key": secret})
    res = client.post("/integrations/connections", headers=H, json={
        "name": "hook", "method": "both", "scopes": ["deadlines"],
        "webhook_url": "https://example.com/hook"})
    token, webhook_secret = res.json()["token"], res.json()["webhook_secret"]
    client.get("/export")
    client.post("/auth/logout", headers=H)
    login(client, password="wrong password here")
    login(client)

    rows = audit_rows()
    events = {row[0] for row in rows}
    assert {"register", "api_key_set", "integration_created",
            "data_export", "logout", "login_failed",
            "login_success"} <= events
    dumped = json.dumps(rows)
    for secret_value in (PASSWORD, secret, token, webhook_secret):
        assert secret_value not in dumped
    # IPs are hashed, never raw.
    for _event, _uid, ip_hash, _detail in rows:
        if ip_hash:
            assert len(ip_hash) == 64
            int(ip_hash, 16)
    assert all(row[2] != "testclient" for row in rows)


def test_local_mode_rejects_rebound_host(client, monkeypatch):
    # DNS rebinding: an attacker domain resolving to localhost
    # must not reach the unauthenticated local API.
    monkeypatch.delenv("ALLOWED_HOSTS", raising=False)
    res = client.get("/todos", headers={"Host": "rebind.evil.example"})
    assert res.status_code == 403
    res = client.get("/todos", headers={"Host": "localhost:8000"})
    assert res.status_code == 200


def test_env_flag_parsing(monkeypatch):
    monkeypatch.setenv("AUTH_REQUIRED", "true")
    assert auth.auth_required() is True
    monkeypatch.setenv("AUTH_REQUIRED", "ture")
    with pytest.raises(ValueError):
        security.env_flag("AUTH_REQUIRED")


def test_rate_limiter_buckets_are_isolated():
    limiter = security.RateLimiter()
    assert limiter.check("login_ip", "1.2.3.4", 1, 60) is None
    for i in range(10050):
        limiter.check("general", f"host-{i}", 600, 60)
    # Flooding general must not evict the login bucket entry.
    assert limiter.check("login_ip", "1.2.3.4", 1, 60) is not None


def test_env_gemini_key_not_shared_in_account_mode(client, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "operator-key-7777")
    # Local mode: environment fallback works.
    assert client.get("/settings/api-key").json()["source"] == "environment"
    register(client)
    # Account mode: other users must not spend the operator key
    # or see its masked form.
    status = client.get("/settings/api-key").json()
    assert status["configured"] is False
    assert status["masked"] is None
    monkeypatch.setenv("ALLOW_SHARED_GEMINI_KEY", "1")
    assert client.get("/settings/api-key").json()["source"] == "environment"


def test_webhook_secret_rotates_on_url_change(client):
    created = client.post("/integrations/connections", headers=H, json={
        "name": "hook", "method": "both", "scopes": ["deadlines"],
        "webhook_url": "https://example.com/old"}).json()
    updated = client.put(
        f"/integrations/connections/{created['id']}", headers=H,
        json={"webhook_url": "https://example.com/new"}).json()
    assert updated["webhook_secret"]
    assert updated["webhook_secret"] != created["webhook_secret"]
    # Switching to webhook-only kills the API token.
    client.put(f"/integrations/connections/{created['id']}", headers=H,
               json={"method": "webhook", "enabled": True})
    res = client.get("/integrations/data",
                     headers={"X-Integration-Token": created["token"]})
    assert res.status_code == 401


def test_auth_body_cap_is_small(client):
    # Unauthenticated /auth/* mutations must not buffer megabytes.
    res = client.post(
        "/auth/login", headers={**H, "Content-Type": "application/json"},
        content=b'{"email":"a@example.com","password":"' + b"x" * 20000
        + b'"}')
    assert res.status_code == 413


def test_duplicate_security_header_rejected(client):
    res = client.get("/health", headers=[
        ("Host", "testserver"), ("Host", "evil.example.com")])
    assert res.status_code == 400


def test_webhook_ip_literal_returned_canonical():
    # inet_aton octal form of 122.16.0.1 must not be handed back
    # raw; other parsers read it as private 172.16.0.1.
    assert security.validate_webhook_url(
        "https://0172.020.0.1/hook") == "https://122.16.0.1/hook"
    assert security.validate_webhook_url(
        "https://8。8。8。8/hook") == "https://8.8.8.8/hook"
