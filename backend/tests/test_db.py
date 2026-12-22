import pytest

from app import db
from app.db import get_connection, init_db


@pytest.fixture(autouse=True)
def isolated_db(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "test.db")


def test_tables_exist():
    init_db()
    with get_connection() as conn:
        names = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }
    assert {"subjects", "assignments", "study_logs", "notifications"} <= names


def test_assignment_round_trip_and_unique_external_id():
    init_db()
    with get_connection() as conn:
        conn.execute("INSERT INTO subjects (name, code) VALUES ('Math', 'MATH 1042')")
        subject_id = conn.execute("SELECT id FROM subjects").fetchone()[0]
        conn.execute(
            "INSERT INTO assignments (subject_id, title, due_at, source, external_id)"
            " VALUES (?, 'Homework 1', '2027-01-20T23:59:00+09:00', 'canvas_ics', 'abc')",
            (subject_id,),
        )
        conn.commit()
        row = conn.execute("SELECT title, status FROM assignments").fetchone()
        assert row[0] == "Homework 1"
        assert row[1] == "not_started"
        # Same source + external_id must not be inserted twice.
        try:
            conn.execute(
                "INSERT INTO assignments (title, due_at, source, external_id)"
                " VALUES ('Dup', '2027-01-20T23:59:00+09:00', 'canvas_ics', 'abc')"
            )
            conn.commit()
            raised = False
        except Exception:
            raised = True
        assert raised
