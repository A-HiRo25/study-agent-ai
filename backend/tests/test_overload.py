import os
import tempfile
from datetime import datetime

import pytest
from fastapi.testclient import TestClient

os.environ.setdefault(
    "DATABASE_PATH",
    os.path.join(tempfile.gettempdir(), "study_agent_overload_bootstrap.db"),
)

from app import clock, db  # noqa: E402
from app.db import init_db  # noqa: E402
from app.main import app  # noqa: E402


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "test.db")
    init_db()
    monkeypatch.setattr(
        clock,
        "now_jst",
        lambda: datetime(2027, 2, 1, 10, 0, 0, tzinfo=clock.JAPAN_TIME),
    )
    with TestClient(app) as test_client:
        yield test_client


def _add(client, title, due_at, minutes=None, status="not_started"):
    payload = {"title": title, "due_at": due_at, "status": status}
    if minutes is not None:
        payload["estimated_minutes"] = minutes
    assert client.post("/todos", json=payload).status_code == 201


def test_overload_shortage(client):
    _add(client, "Big report", "2027-02-05T23:59:00+09:00", 600)
    _add(client, "Quiz", "2027-02-03T23:59:00+09:00", 300)
    data = client.get(
        "/overload", params={"available_minutes_per_day": 60}
    ).json()
    assert data["needed_minutes"] == 900
    assert data["available_minutes"] == 420
    assert data["shortage_minutes"] == 480
    assert data["shortage_minutes_per_day"] == 69  # ceil(480 / 7)
    assert data["is_overloaded"] is True
    assert data["sources"][0]["source"] == "assignments"
    assert [item["title"] for item in data["items"]] == ["Quiz", "Big report"]


def test_overload_ok_and_window_rules(client):
    _add(client, "Small", "2027-02-02T23:59:00+09:00", 30)
    _add(client, "Far away", "2027-03-01T23:59:00+09:00", 9999)
    _add(client, "Already done", "2027-02-02T23:59:00+09:00", 9999, "done")
    _add(client, "Overdue", "2027-01-30T23:59:00+09:00", 60)
    _add(client, "No estimate", "2027-02-04T23:59:00+09:00")
    data = client.get("/overload").json()  # default 120 min/day from settings
    assert data["available_minutes_per_day"] == 120
    assert data["needed_minutes"] == 90
    assert data["is_overloaded"] is False
    assert data["shortage_minutes"] == 0
    assert data["sources"][0]["missing_estimate_count"] == 1
    titles = [item["title"] for item in data["items"]]
    assert titles == ["Overdue", "Small", "No estimate"]


def test_overload_uses_saved_setting(client):
    client.put("/settings", json={"available_minutes_per_day": 30})
    _add(client, "Report", "2027-02-05T23:59:00+09:00", 300)
    data = client.get("/overload").json()
    assert data["available_minutes"] == 210
    assert data["is_overloaded"] is True


def test_overload_bad_params(client):
    assert client.get("/overload", params={"days": 0}).status_code == 422
    assert (
        client.get(
            "/overload", params={"available_minutes_per_day": -1}
        ).status_code
        == 422
    )
