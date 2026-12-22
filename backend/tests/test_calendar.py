import os
import tempfile

import pytest
from fastapi.testclient import TestClient

os.environ.setdefault(
    "DATABASE_PATH",
    os.path.join(tempfile.gettempdir(), "study_agent_calendar_bootstrap.db"),
)

from app import db  # noqa: E402
from app.db import get_connection, init_db  # noqa: E402
from app.main import app  # noqa: E402


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "test.db")
    init_db()
    with TestClient(app) as test_client:
        yield test_client


def _add_todo(client, title, due_at, status="not_started"):
    res = client.post(
        "/todos", json={"title": title, "due_at": due_at, "status": status}
    )
    assert res.status_code == 201
    return res.json()


def _add_log(started_at, ended_at, minutes):
    with get_connection() as conn:
        conn.execute(
            "INSERT INTO study_logs (started_at, ended_at, minutes)"
            " VALUES (?, ?, ?)",
            (started_at, ended_at, minutes),
        )


def test_calendar_returns_only_month_deadlines(client):
    _add_todo(client, "In month", "2027-02-10T12:00:00+09:00")
    _add_todo(client, "Done in month", "2027-02-01T00:00:00+09:00", "done")
    _add_todo(client, "Next month", "2027-03-01T00:00:00+09:00")
    _add_todo(client, "Last month", "2027-01-31T23:59:00+09:00")

    res = client.get("/calendar", params={"month": "2027-02"})
    assert res.status_code == 200
    data = res.json()
    assert data["month"] == "2027-02"
    assert data["start"] == "2027-02-01"
    assert data["end"] == "2027-03-01"
    assert [d["title"] for d in data["deadlines"]] == ["Done in month", "In month"]


def test_calendar_december_rolls_to_next_year(client):
    res = client.get("/calendar", params={"month": "2027-12"})
    assert res.status_code == 200
    assert res.json()["end"] == "2028-01-01"


def test_calendar_study_days_sum_per_day(client):
    _add_log("2027-02-03T10:00:00+09:00", "2027-02-03T10:30:00+09:00", 30)
    _add_log("2027-02-03T20:00:00+09:00", "2027-02-03T20:45:00+09:00", 45)
    # minutes is null: count from start and end (60 minutes).
    _add_log("2027-02-04T23:30:00+09:00", "2027-02-05T00:30:00+09:00", None)
    # Running log is not counted yet.
    _add_log("2027-02-05T09:00:00+09:00", None, None)
    # Other month is not counted.
    _add_log("2027-03-01T09:00:00+09:00", "2027-03-01T10:00:00+09:00", 60)

    data = client.get("/calendar", params={"month": "2027-02"}).json()
    assert data["study_days"] == [
        {"date": "2027-02-03", "minutes": 75, "sessions": 2},
        {"date": "2027-02-04", "minutes": 60, "sessions": 1},
    ]


def test_calendar_empty_month(client):
    data = client.get("/calendar", params={"month": "2027-02"}).json()
    assert data["deadlines"] == []
    assert data["study_days"] == []


@pytest.mark.parametrize("month", ["2027-13", "2027-00", "2027/02", "Feb 2027", ""])
def test_calendar_bad_month(client, month):
    assert client.get("/calendar", params={"month": month}).status_code == 422


def test_calendar_handles_utc_stored_log(client):
    # 2027-01-31 16:00 UTC is 2027-02-01 01:00 in Japan time.
    _add_log("2027-01-31T16:00:00+00:00", "2027-01-31T17:00:00+00:00", 60)
    data = client.get("/calendar", params={"month": "2027-02"}).json()
    assert data["study_days"] == [
        {"date": "2027-02-01", "minutes": 60, "sessions": 1}
    ]
