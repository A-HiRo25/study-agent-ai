import os
import tempfile
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient

_INITIAL_DB = os.path.join(tempfile.gettempdir(), "study_agent_share_bootstrap.db")
os.environ["DATABASE_PATH"] = _INITIAL_DB

from app import clock, db  # noqa: E402
from app.db import get_connection, init_db  # noqa: E402
from app.main import app  # noqa: E402

NOW = datetime(2027, 1, 20, 21, 0, tzinfo=clock.JAPAN_TIME)


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "test.db")
    monkeypatch.setattr(clock, "now_jst", lambda: NOW)
    init_db()
    with TestClient(app) as test_client:
        yield test_client


def add_log(days_ago, minutes, subject=None, running=False):
    started = NOW - timedelta(days=days_ago, hours=2)
    with get_connection() as conn:
        subject_id = None
        if subject:
            conn.execute(
                "INSERT OR IGNORE INTO subjects (name) VALUES (?)", (subject,)
            )
            subject_id = conn.execute(
                "SELECT id FROM subjects WHERE name = ?", (subject,)
            ).fetchone()[0]
        conn.execute(
            "INSERT INTO study_logs"
            " (subject_id, started_at, ended_at, minutes)"
            " VALUES (?, ?, ?, ?)",
            (
                subject_id,
                started.isoformat(),
                None if running else (started + timedelta(minutes=minutes)).isoformat(),
                None if running else minutes,
            ),
        )


def test_stats_empty(client):
    stats = client.get("/share-card/stats").json()
    assert stats == {
        "date": "2027-01-20",
        "today_minutes": 0,
        "today_sessions": 0,
        "subjects_today": [],
        "streak_days": 0,
        "week_minutes": 0,
        "total_minutes": 0,
    }


def test_stats_today_subjects_week_total(client):
    add_log(0, 50, "CIS 1068")
    add_log(0, 30, "MATH 1041")
    add_log(0, 10)  # no subject
    add_log(3, 40, "CIS 1068")
    add_log(10, 90, "CIS 1068")  # outside the week
    add_log(0, 999, "CIS 1068", running=True)  # running: not counted
    stats = client.get("/share-card/stats").json()
    assert stats["today_minutes"] == 90
    assert stats["today_sessions"] == 3
    assert stats["subjects_today"] == [
        {"name": "CIS 1068", "minutes": 50},
        {"name": "MATH 1041", "minutes": 30},
        {"name": None, "minutes": 10},
    ]
    assert stats["week_minutes"] == 130
    assert stats["total_minutes"] == 220


def test_streak_counts_back_from_today(client):
    add_log(0, 30)
    add_log(1, 30)
    add_log(2, 30)
    add_log(4, 30)  # gap on day 3
    assert client.get("/share-card/stats").json()["streak_days"] == 3


def test_streak_survives_a_morning_without_study(client):
    add_log(1, 30)
    add_log(2, 30)
    stats = client.get("/share-card/stats").json()
    assert stats["today_minutes"] == 0
    assert stats["streak_days"] == 2


def test_zero_minute_day_does_not_count_for_streak(client):
    add_log(0, 0)
    add_log(1, 30)
    assert client.get("/share-card/stats").json()["streak_days"] == 1


def test_stats_has_no_personal_information(client):
    add_log(0, 30, "CIS 1068")
    stats = client.get("/share-card/stats").json()
    assert set(stats) == {
        "date",
        "today_minutes",
        "today_sessions",
        "subjects_today",
        "streak_days",
        "week_minutes",
        "total_minutes",
    }
