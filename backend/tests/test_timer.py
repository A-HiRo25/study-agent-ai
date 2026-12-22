import os
import tempfile
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient

os.environ.setdefault(
    "DATABASE_PATH",
    os.path.join(tempfile.gettempdir(), "study_agent_timer_bootstrap.db"),
)

from app import clock, db  # noqa: E402
from app.db import get_connection, init_db  # noqa: E402
from app.main import app  # noqa: E402


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "test.db")
    init_db()
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture()
def fake_now(monkeypatch):
    state = {"now": datetime(2027, 2, 1, 10, 0, 0, tzinfo=clock.JAPAN_TIME)}
    monkeypatch.setattr(clock, "now_jst", lambda: state["now"])
    return state


def test_start_current_stop_flow(client, fake_now):
    assert client.get("/timer/current").json()["running"] is False

    started = client.post("/timer/start", json={"subject_name": "Math"})
    assert started.status_code == 201
    body = started.json()
    assert body["running"] is True
    assert body["subject_name"] == "Math"
    assert body["started_at"] == "2027-02-01T10:00:00+09:00"

    # Reload restore: current comes from the server state.
    fake_now["now"] += timedelta(minutes=25, seconds=30)
    current = client.get("/timer/current").json()
    assert current["running"] is True
    assert current["id"] == body["id"]
    assert current["elapsed_seconds"] == 25 * 60 + 30

    stopped = client.post("/timer/stop")
    assert stopped.status_code == 200
    done = stopped.json()
    assert done["running"] is False
    assert done["minutes"] == 26  # round(25.5)
    assert done["ended_at"] == "2027-02-01T10:25:30+09:00"

    assert client.get("/timer/current").json()["running"] is False
    logs = client.get("/timer/logs").json()
    assert len(logs) == 1
    assert logs[0]["minutes"] == 26


def test_double_start_and_double_stop(client, fake_now):
    assert client.post("/timer/stop").status_code == 409
    assert client.post("/timer/start", json={}).status_code == 201
    assert client.post("/timer/start", json={}).status_code == 409
    fake_now["now"] += timedelta(minutes=10)
    assert client.post("/timer/stop").status_code == 200
    # Second stop does not save another record.
    assert client.post("/timer/stop").status_code == 409
    with get_connection() as conn:
        count = conn.execute("SELECT COUNT(*) FROM study_logs").fetchone()[0]
    assert count == 1


def test_start_with_assignment_inherits_subject(client, fake_now):
    todo = client.post(
        "/todos",
        json={
            "title": "Homework",
            "due_at": "2027-02-05T23:59:00+09:00",
            "subject_name": "CIS 1068",
        },
    ).json()
    started = client.post(
        "/timer/start", json={"assignment_id": todo["id"]}
    ).json()
    assert started["assignment_title"] == "Homework"
    assert started["subject_name"] == "CIS 1068"

    assert (
        client.post("/timer/start", json={"assignment_id": 9999}).status_code
        == 409  # already running is checked first
    )
    client.post("/timer/stop")
    assert (
        client.post("/timer/start", json={"assignment_id": 9999}).status_code
        == 404
    )


def test_short_session_saves_zero_minutes(client, fake_now):
    client.post("/timer/start", json={})
    fake_now["now"] += timedelta(seconds=20)
    stopped = client.post("/timer/stop").json()
    assert stopped["minutes"] == 0
    assert len(client.get("/timer/logs").json()) == 1


def test_one_running_index_in_database(client, fake_now):
    client.post("/timer/start", json={})
    with get_connection() as conn:
        with pytest.raises(Exception):
            conn.execute(
                "INSERT INTO study_logs (started_at) VALUES (?)",
                ("2027-02-01T11:00:00+09:00",),
            )
