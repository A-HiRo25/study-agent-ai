import hashlib
import hmac
import json
import os
import tempfile

import pytest
from fastapi.testclient import TestClient

os.environ.setdefault(
    "DATABASE_PATH",
    os.path.join(tempfile.gettempdir(), "study_agent_integrations_bootstrap.db"),
)

from app import db  # noqa: E402
from app.db import get_connection, init_db  # noqa: E402
from app.integrations.webhooks import notify_event  # noqa: E402
from app.main import app  # noqa: E402


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "test.db")
    init_db()
    with TestClient(app) as test_client:
        yield test_client


def _create(client, name="Assistant A", scopes=None, **extra):
    payload = {"name": name, "scopes": scopes or ["deadlines"], **extra}
    res = client.post("/integrations/connections", json=payload)
    assert res.status_code == 201, res.text
    return res.json()


def test_many_connections_each_with_own_settings(client):
    client.post(
        "/todos",
        json={"title": "Homework", "due_at": "2027-02-05T23:59:00+09:00"},
    )
    first = _create(client, "Assistant A", ["deadlines"])
    second = _create(client, "Assistant B", ["todo_status"])
    assert first["enabled"] is False  # off by default
    assert first["token"] != second["token"]

    # Off: no data, even with a valid token (same answer as wrong token).
    res = client.get(
        "/integrations/data", headers={"X-Integration-Token": first["token"]}
    )
    assert res.status_code == 401
    assert "Homework" not in res.text

    client.put(f"/integrations/connections/{first['id']}", json={"enabled": True})
    data = client.get(
        "/integrations/data", headers={"X-Integration-Token": first["token"]}
    ).json()
    assert [d["title"] for d in data["deadlines"]] == ["Homework"]
    assert "todo_status" not in data

    # The second connection is still off and has other scopes.
    res = client.get(
        "/integrations/data", headers={"X-Integration-Token": second["token"]}
    )
    assert res.status_code == 401
    client.put(f"/integrations/connections/{second['id']}", json={"enabled": True})
    data = client.get(
        "/integrations/data", headers={"X-Integration-Token": second["token"]}
    ).json()
    assert data == {"todo_status": {"not_started": 1}}

    listed = client.get("/integrations/connections").json()
    assert [c["name"] for c in listed] == ["Assistant A", "Assistant B"]
    assert all("token" not in c for c in listed)
    assert first["token"] not in str(listed)


def test_token_rotate_revoke_delete(client):
    created = _create(client)
    client.put(f"/integrations/connections/{created['id']}", json={"enabled": True})
    old = {"X-Integration-Token": created["token"]}
    assert client.get("/integrations/data", headers=old).status_code == 200

    new_token = client.post(
        f"/integrations/connections/{created['id']}/token"
    ).json()["token"]
    assert client.get("/integrations/data", headers=old).status_code == 401
    new = {"X-Integration-Token": new_token}
    assert client.get("/integrations/data", headers=new).status_code == 200

    client.delete(f"/integrations/connections/{created['id']}/token")
    assert client.get("/integrations/data", headers=new).status_code == 401

    assert client.delete(f"/integrations/connections/{created['id']}").status_code == 204
    assert client.get("/integrations/connections").json() == []
    assert client.delete("/integrations/connections/9999").status_code == 404


def test_submission_check_write_back(client):
    todo = client.post(
        "/todos",
        json={"title": "Homework", "due_at": "2027-02-05T23:59:00+09:00"},
    ).json()
    reader = _create(client, "Reader", ["deadlines"])
    client.put(f"/integrations/connections/{reader['id']}", json={"enabled": True})
    res = client.post(
        "/integrations/submission-check",
        json={"assignment_id": todo["id"], "submitted": True},
        headers={"X-Integration-Token": reader["token"]},
    )
    assert res.status_code == 403  # no submission_check scope

    writer = _create(client, "Writer", ["submission_check"])
    client.put(f"/integrations/connections/{writer['id']}", json={"enabled": True})
    headers = {"X-Integration-Token": writer["token"]}
    res = client.post(
        "/integrations/submission-check",
        json={"assignment_id": todo["id"], "submitted": False},
        headers=headers,
    )
    assert res.json()["status"] == "not_started"
    res = client.post(
        "/integrations/submission-check",
        json={"assignment_id": todo["id"], "submitted": True},
        headers=headers,
    )
    assert res.json()["status"] == "done"


def test_webhook_only_sent_when_enabled_with_scope(client):
    created = _create(
        client,
        "Hook",
        ["deadlines"],
        method="webhook",
        webhook_url="https://example.com/hook",
    )
    assert created["webhook_secret"]
    sent = []

    def fake_sender(url, body, signature):
        sent.append((url, body, signature))

    with get_connection() as conn:
        # Off by default: nothing is sent.
        assert notify_event(conn, "deadline_approaching", {"id": 1}, fake_sender) == 0
    assert sent == []

    client.put(f"/integrations/connections/{created['id']}", json={"enabled": True})
    with get_connection() as conn:
        assert notify_event(conn, "deadline_approaching", {"id": 1}, fake_sender) == 1
        # Event without the matching scope is not sent.
        assert notify_event(conn, "study_log_saved", {"id": 1}, fake_sender) == 0
    url, body, signature = sent[0]
    assert url == "https://example.com/hook"
    envelope = json.loads(body)
    assert envelope["event"] == "deadline_approaching"
    assert envelope["data"] == {"id": 1}
    assert envelope["id"] and isinstance(envelope["sent_at"], int)
    expected = "sha256=" + hmac.new(
        created["webhook_secret"].encode(), body, hashlib.sha256
    ).hexdigest()
    assert signature == expected


def test_webhook_validation_and_secrets_not_exported(client):
    res = client.post(
        "/integrations/connections",
        json={"name": "Bad", "method": "webhook", "scopes": []},
    )
    assert res.status_code == 422
    res = client.post(
        "/integrations/connections",
        json={"name": "Bad", "method": "webhook", "scopes": [],
              "webhook_url": "ftp://example.com"},
    )
    assert res.status_code == 422
    assert (
        client.post(
            "/integrations/connections",
            json={"name": "Bad", "scopes": ["everything"]},
        ).status_code
        == 422
    )
    _create(client, "Hook", ["deadlines"], method="both",
            webhook_url="https://example.com/hook")
    exported = client.get("/export").json()
    assert "integration_connections" not in exported
    assert "webhook" not in str(exported)
