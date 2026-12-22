import os
import tempfile
from datetime import datetime

import pytest
from fastapi.testclient import TestClient

os.environ.setdefault(
    "DATABASE_PATH",
    os.path.join(tempfile.gettempdir(), "study_agent_notif_bootstrap.db"),
)

from app import clock, db  # noqa: E402
from app.db import get_connection, init_db  # noqa: E402
from app.main import app  # noqa: E402
from app.notifications import generate_notifications  # noqa: E402


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "test.db")
    init_db()
    with TestClient(app) as test_client:
        yield test_client


def _add(client, title, due_at, status="not_started", minutes=None):
    payload = {"title": title, "due_at": due_at, "status": status}
    if minutes is not None:
        payload["estimated_minutes"] = minutes
    assert client.post("/todos", json=payload).status_code == 201


def _run_at(year, month, day, hour=10):
    now = datetime(year, month, day, hour, 0, tzinfo=clock.JAPAN_TIME)
    with get_connection() as conn:
        return generate_notifications(conn, now)


def _kinds(client):
    return [n["kind"] for n in client.get("/notifications").json()]


def test_step_reminders_and_no_duplicates(client):
    _add(client, "Report", "2027-02-08T23:59:00+09:00", "working")
    # 7 days before, after 9:00.
    created = _run_at(2027, 2, 1)
    assert [c["kind"] for c in created] == ["deadline_7d"]
    # Running again makes nothing new.
    assert _run_at(2027, 2, 1) == []
    # 3 days before.
    created = _run_at(2027, 2, 5)
    assert [c["kind"] for c in created] == ["deadline_3d"]
    # 1 day before, and on the day (plus morning summary).
    assert [c["kind"] for c in _run_at(2027, 2, 7)] == ["deadline_1d"]
    kinds = [c["kind"] for c in _run_at(2027, 2, 8)]
    assert "deadline_today" in kinds
    assert "morning_summary" in kinds
    # Same day again: no duplicates.
    assert _run_at(2027, 2, 8) == []


def test_late_run_makes_only_current_step(client):
    _add(client, "Report", "2027-02-03T23:59:00+09:00", "working")
    # First run is 2 days before: only the 3-day step, not 7-day too.
    created = _run_at(2027, 2, 1)
    assert [c["kind"] for c in created] == ["deadline_3d"]


def test_done_gets_no_notification(client):
    _add(client, "Done task", "2027-02-02T23:59:00+09:00", "done")
    _add(client, "Overdue done", "2027-01-20T23:59:00+09:00", "done")
    assert _run_at(2027, 2, 1) == []


def test_submission_check_and_start_reminder(client):
    _add(client, "Overdue", "2027-01-30T23:59:00+09:00", "working")
    _add(client, "Waiting", "2027-02-10T23:59:00+09:00", "waiting_check")
    _add(client, "Not started soon", "2027-02-02T09:00:00+09:00")
    created = _run_at(2027, 2, 1)
    by_title = {}
    for item in created:
        by_title.setdefault(item["title"], []).append(item["kind"])
    assert "submission_check" in by_title["Overdue"]
    assert "submission_check" in by_title["Waiting"]
    assert "start_reminder" in by_title["Not started soon"]
    assert "morning_summary" in _kinds(client)  # overdue exists


def test_stages_setting_is_respected(client):
    client.put("/settings", json={"notification_stages": [1, 0]})
    _add(client, "Report", "2027-02-08T23:59:00+09:00", "working")
    assert _run_at(2027, 2, 1) == []  # 7-day step is off
    created = _run_at(2027, 2, 7)
    assert [c["kind"] for c in created] == ["deadline_1d"]


def test_deadline_move_allows_new_reminder(client):
    todo = client.post(
        "/todos",
        json={"title": "Report", "due_at": "2027-02-08T23:59:00+09:00",
              "status": "working"},
    ).json()
    assert len(_run_at(2027, 2, 1)) == 1
    client.put(
        f"/todos/{todo['id']}", json={"due_at": "2027-02-15T23:59:00+09:00"}
    )
    created = _run_at(2027, 2, 8)
    assert [c["kind"] for c in created] == ["deadline_7d"]


def test_run_endpoint_and_read_flow(client, monkeypatch):
    monkeypatch.setattr(
        clock,
        "now_jst",
        lambda: datetime(2027, 2, 1, 10, 0, tzinfo=clock.JAPAN_TIME),
    )
    _add(client, "Report", "2027-02-08T23:59:00+09:00", "working")
    res = client.post("/notifications/run")
    assert res.status_code == 200
    assert res.json()["created"] == 1
    assert client.post("/notifications/run").json()["created"] == 0

    items = client.get("/notifications").json()
    assert len(items) == 1
    assert items[0]["assignment_title"] == "Report"
    assert items[0]["read_at"] is None
    assert len(client.get("/notifications", params={"unread_only": True}).json()) == 1

    read = client.post(f"/notifications/{items[0]['id']}/read")
    assert read.status_code == 200
    assert read.json()["read_at"] is not None
    assert client.get("/notifications", params={"unread_only": True}).json() == []
    assert client.post("/notifications/9999/read").status_code == 404
    assert client.post("/notifications/read-all").json() == {"updated": 0}
