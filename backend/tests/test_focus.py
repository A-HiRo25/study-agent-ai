import os
import tempfile
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient

_INITIAL_DB = os.path.join(tempfile.gettempdir(), "study_agent_focus_bootstrap.db")
os.environ["DATABASE_PATH"] = _INITIAL_DB

from app import clock, db, focus  # noqa: E402
from app.db import get_connection, init_db  # noqa: E402
from app.integrations import webhooks  # noqa: E402
from app.main import app  # noqa: E402

START = datetime(2027, 1, 20, 21, 0, tzinfo=clock.JAPAN_TIME)


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "test.db")
    state = {"now": START}
    monkeypatch.setattr(clock, "now_jst", lambda: state["now"])
    init_db()
    with TestClient(app) as test_client:
        test_client.state = state
        yield test_client


def start(client, minutes=25):
    res = client.post("/focus/start", json={"planned_minutes": minutes})
    assert res.status_code == 201
    return res.json()


def test_start_current_and_double_start(client):
    assert client.get("/focus/current").json() == {"active": False, "session": None}
    session = start(client)
    assert session["status"] == "active"
    assert session["remaining_seconds"] == 25 * 60
    assert session["can_complete"] is False
    assert set(session["unlock_reasons"]) == {"time_not_passed", "proof_missing"}
    assert client.post("/focus/start", json={"planned_minutes": 10}).status_code == 409
    current = client.get("/focus/current").json()
    assert current["active"] is True
    assert current["session"]["id"] == session["id"]
    # Bad lengths are rejected.
    assert client.post("/focus/start", json={"planned_minutes": 0}).status_code == 422
    assert client.post("/focus/start", json={"planned_minutes": 9999}).status_code == 422


def test_unlock_needs_time_and_proof(client):
    start(client, minutes=25)
    # Neither condition: cannot complete.
    res = client.post("/focus/complete")
    assert res.status_code == 409
    assert set(res.json()["detail"]["reasons"]) == {
        "time_not_passed",
        "proof_missing",
    }
    # Proof only: still cannot.
    res = client.post("/focus/proof", json={"proof_text": "Solved 10 problems."})
    assert res.status_code == 200
    assert res.json()["unlock_reasons"] == ["time_not_passed"]
    assert client.post("/focus/complete").status_code == 409
    # Time passes: now it can complete.
    client.state["now"] = START + timedelta(minutes=25)
    current = client.get("/focus/current").json()["session"]
    assert current["can_complete"] is True
    assert current["remaining_seconds"] == 0
    done = client.post("/focus/complete")
    assert done.status_code == 200
    assert done.json()["status"] == "completed"
    assert done.json()["proof_text"] == "Solved 10 problems."
    assert client.get("/focus/current").json()["active"] is False
    history = client.get("/focus/history").json()
    assert [item["status"] for item in history] == ["completed"]


def test_time_only_is_not_enough(client):
    start(client, minutes=10)
    client.state["now"] = START + timedelta(minutes=30)
    res = client.post("/focus/complete")
    assert res.status_code == 409
    assert res.json()["detail"]["reasons"] == ["proof_missing"]
    # Empty proof is rejected.
    assert client.post("/focus/proof", json={"proof_text": "  "}).status_code == 422


def test_abandon_needs_reason_and_is_recorded(client):
    start(client)
    assert client.post("/focus/abandon", json={"reason": ""}).status_code == 422
    res = client.post("/focus/abandon", json={"reason": "Family called."})
    assert res.status_code == 200
    assert res.json()["status"] == "abandoned"
    assert res.json()["abandon_reason"] == "Family called."
    # No active session: proof/complete/abandon all conflict.
    assert client.post("/focus/proof", json={"proof_text": "x"}).status_code == 409
    assert client.post("/focus/complete").status_code == 409
    assert client.post("/focus/abandon", json={"reason": "x"}).status_code == 409


def test_start_with_assignment(client):
    todo = client.post(
        "/todos",
        json={"title": "Homework", "due_at": "2027-01-21T23:59:00+09:00"},
    ).json()
    res = client.post(
        "/focus/start",
        json={"planned_minutes": 30, "assignment_id": todo["id"]},
    )
    assert res.json()["assignment_title"] == "Homework"
    client.post("/focus/abandon", json={"reason": "stop"})
    assert (
        client.post(
            "/focus/start", json={"planned_minutes": 30, "assignment_id": 9999}
        ).status_code
        == 404
    )


def make_connection(client, *, enabled, scopes):
    created = client.post(
        "/integrations/connections",
        json={
            "name": "Assistant",
            "method": "both",
            "scopes": scopes,
            "webhook_url": "https://example.invalid/hook",
        },
    ).json()
    if enabled:
        client.put(
            f"/integrations/connections/{created['id']}", json={"enabled": True}
        )
    return created


def test_no_external_send_when_off_or_unscoped(client, monkeypatch):
    sent = []
    monkeypatch.setattr(
        webhooks, "_send", lambda url, body, signature: sent.append((url, body))
    )
    # send_to_connections captured _send as a default argument, so
    # patch the sender used by the focus module path instead.
    monkeypatch.setattr(
        focus,
        "send_focus_event",
        lambda targets, event, payload: sent.append((event, targets, payload)),
    )
    # No connection at all: no targets.
    start(client)
    assert sent[-1][1] == []
    client.post("/focus/abandon", json={"reason": "stop"})
    assert sent[-1][1] == []
    # Connection exists but is off (the default): still no targets.
    make_connection(client, enabled=False, scopes=["focus_mode"])
    start(client)
    assert sent[-1][1] == []
    client.post("/focus/abandon", json={"reason": "stop"})
    # Enabled but without the focus_mode scope: still no targets.
    make_connection(client, enabled=True, scopes=["deadlines"])
    start(client)
    assert sent[-1][1] == []
    client.post("/focus/abandon", json={"reason": "stop"})


def test_external_send_and_lock_report_when_on(client, monkeypatch):
    sent = []
    real_send = focus.send_focus_event
    monkeypatch.setattr(
        focus,
        "send_focus_event",
        lambda targets, event, payload: sent.append((event, targets, payload)),
    )
    conn = make_connection(client, enabled=True, scopes=["focus_mode"])
    session = start(client)
    event, targets, payload = sent[-1]
    assert event == "focus_started"
    assert len(targets) == 1
    assert payload["session_id"] == session["id"]
    assert "proof_text" not in payload
    # The external side reports it locked the device.
    res = client.post(
        "/integrations/focus-lock",
        json={"session_id": session["id"], "locked": True},
        headers={"X-Integration-Token": conn["token"]},
    )
    assert res.status_code == 200
    current = client.get("/focus/current").json()["session"]
    assert current["external_locked"] is True
    # Reading through the generic API also works with the scope.
    data = client.get(
        "/integrations/data", headers={"X-Integration-Token": conn["token"]}
    ).json()
    assert data["focus_mode"]["active"] is True
    assert data["focus_mode"]["session"]["session_id"] == session["id"]
    # Completing sends focus_completed without the proof text.
    client.post("/focus/proof", json={"proof_text": "Secret proof."})
    client.state["now"] = START + timedelta(minutes=30)
    client.post("/focus/complete")
    event, targets, payload = sent[-1]
    assert event == "focus_completed"
    assert "Secret proof." not in str(payload)
    assert real_send is not None


def test_lock_report_rejected_when_off_or_unscoped(client):
    session = start(client)
    off = make_connection(client, enabled=False, scopes=["focus_mode"])
    res = client.post(
        "/integrations/focus-lock",
        json={"session_id": session["id"], "locked": True},
        headers={"X-Integration-Token": off["token"]},
    )
    assert res.status_code == 401  # off looks like a wrong token
    unscoped = make_connection(client, enabled=True, scopes=["deadlines"])
    res = client.post(
        "/integrations/focus-lock",
        json={"session_id": session["id"], "locked": True},
        headers={"X-Integration-Token": unscoped["token"]},
    )
    assert res.status_code == 403
    current = client.get("/focus/current").json()["session"]
    assert current["external_locked"] is None


def test_focus_sessions_in_export(client):
    start(client)
    client.post("/focus/abandon", json={"reason": "stop"})
    exported = client.get("/export").json()
    assert len(exported["focus_sessions"]) == 1
    assert exported["focus_sessions"][0]["status"] == "abandoned"
    with get_connection() as conn:
        version = conn.execute(
            "SELECT value FROM app_meta WHERE key = 'schema_version'"
        ).fetchone()[0]
    assert version == "10"


def test_lock_true_rejected_after_finish_but_unlock_ack_ok(client):
    conn = make_connection(client, enabled=True, scopes=["focus_mode"])
    session = start(client)
    client.post("/focus/abandon", json={"reason": "stop"})
    headers = {"X-Integration-Token": conn["token"]}
    res = client.post(
        "/integrations/focus-lock",
        json={"session_id": session["id"], "locked": True},
        headers=headers,
    )
    assert res.status_code == 409
    res = client.post(
        "/integrations/focus-lock",
        json={"session_id": session["id"], "locked": False},
        headers=headers,
    )
    assert res.status_code == 200
    res = client.post(
        "/integrations/focus-lock",
        json={"session_id": 9999, "locked": False},
        headers=headers,
    )
    assert res.status_code == 404
