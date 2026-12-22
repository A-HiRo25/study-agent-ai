import os
import tempfile

import pytest
from fastapi.testclient import TestClient

_INITIAL_DB = os.path.join(tempfile.gettempdir(), "study_agent_export_bootstrap.db")
os.environ["DATABASE_PATH"] = _INITIAL_DB

from app import db  # noqa: E402
from app.db import get_connection, init_db  # noqa: E402
from app.main import app  # noqa: E402


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "test.db")
    init_db()
    with TestClient(app) as test_client:
        yield test_client


def make_todo(client, **overrides):
    payload = {
        "title": "Homework 1",
        "due_at": "2027-01-20T23:59:00+09:00",
        "subject_name": "CIS 1068",
        "description": "Read chapter 1, then write; bring it.",
    }
    payload.update(overrides)
    res = client.post("/todos", json=payload)
    assert res.status_code == 201
    return res.json()


def test_export_todos_and_jobs_with_stable_uids(client):
    todo = make_todo(client)
    job = client.post(
        "/jobs",
        json={
            "company_name": "Example Corp",
            "stage": "test",
            "title": "Web test",
            "due_at": "2027-02-10T23:59:00+09:00",
        },
    ).json()
    res = client.get("/exports/calendar.ics")
    assert res.status_code == 200
    assert res.headers["content-type"].startswith("text/calendar")
    assert "attachment" in res.headers["content-disposition"]
    text = res.text
    assert text.startswith("BEGIN:VCALENDAR\r\n")
    assert text.endswith("END:VCALENDAR\r\n")
    assert f"UID:assignment-{todo['id']}@study-agent-ai" in text
    assert f"UID:job-{job['id']}@study-agent-ai" in text
    # 23:59 Japan time is 14:59 UTC.
    assert "DTSTART:20270120T145900Z" in text
    assert "DTEND:" not in text
    assert "SUMMARY:Homework 1" in text
    assert "CATEGORIES:CIS 1068" in text
    # Comma and semicolon in text are escaped.
    assert "Read chapter 1\\, then write\\; bring it." in text
    assert "SUMMARY:Example Corp: Web test" in text
    # Exporting again gives the same UIDs (no duplicates on re-import).
    again = client.get("/exports/calendar.ics").text
    assert [line for line in text.splitlines() if line.startswith("UID:")] == [
        line for line in again.splitlines() if line.startswith("UID:")
    ]


def test_export_options(client):
    make_todo(client)
    make_todo(client, title="Finished", status="done")
    client.post(
        "/jobs",
        json={
            "company_name": "Example Corp",
            "title": "Entry",
            "due_at": "2027-02-10T23:59:00+09:00",
        },
    )
    only_todos = client.get("/exports/calendar.ics?include=todos").text
    assert "Homework 1" in only_todos
    assert "Example Corp" not in only_todos
    assert "Finished" not in only_todos  # done is left out by default
    with_done = client.get(
        "/exports/calendar.ics?include=todos&include_done=true"
    ).text
    assert "Finished" in with_done
    only_jobs = client.get("/exports/calendar.ics?include=jobs").text
    assert "Homework 1" not in only_jobs
    assert client.get("/exports/calendar.ics?include=other").status_code == 422
    assert client.get("/exports/calendar.ics?include=").status_code == 422


def test_export_escapes_and_folds_long_lines(client):
    long_title = "長いタイトル" * 30 + ",;\\\nnext line"
    make_todo(client, title=long_title, subject_name=None, description=None)
    text = client.get("/exports/calendar.ics?include=todos").text
    for line in text.split("\r\n"):
        assert len(line.encode("utf-8")) <= 75
    # Unfolding gives back the escaped summary.
    unfolded = text.replace("\r\n ", "")
    assert "\\,\\;\\\\\\nnext line" in unfolded


def test_reimport_export_does_not_duplicate(client):
    # An assignment that came from .ics keeps its UID in the export,
    # so importing the export back updates the same row.
    source = (
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\n"
        "UID:feed-event-1@example.com\r\n"
        "DTSTART:20270120T145900Z\r\nDTEND:20270120T145900Z\r\n"
        "SUMMARY:Homework 1 [CIS 1068]\r\n"
        "DESCRIPTION:Read chapter 1.\r\n"
        "END:VEVENT\r\nEND:VCALENDAR\r\n"
    )
    res = client.post(
        "/imports/ics",
        content=source.encode(),
        headers={"Content-Type": "text/calendar"},
    )
    assert res.json()["created"] == 1
    exported = client.get("/exports/calendar.ics?include=todos").text
    assert "UID:feed-event-1@example.com" in exported
    res = client.post(
        "/imports/ics",
        content=exported.encode(),
        headers={"Content-Type": "text/calendar"},
    )
    summary = res.json()
    assert summary["created"] == 0
    assert summary["unchanged"] == 1
    todos = client.get("/todos").json()
    assert len(todos) == 1
    assert todos[0]["subject_name"] == "CIS 1068"
    assert todos[0]["description"] == "Read chapter 1."


def test_reimport_manual_export_dedupes_on_second_import(client):
    make_todo(client)
    exported = client.get("/exports/calendar.ics?include=todos").text
    first = client.post(
        "/imports/ics",
        content=exported.encode(),
        headers={"Content-Type": "text/calendar"},
    ).json()
    assert first["created"] == 1  # manual TODO becomes an .ics row once
    second = client.post(
        "/imports/ics",
        content=exported.encode(),
        headers={"Content-Type": "text/calendar"},
    ).json()
    assert second["created"] == 0
    assert second["unchanged"] == 1
    with get_connection() as conn:
        count = conn.execute("SELECT COUNT(*) FROM assignments").fetchone()[0]
    assert count == 2


def test_export_sanitizes_untrusted_uid(client):
    with get_connection() as conn:
        conn.execute(
            "INSERT INTO assignments (title, due_at, source, external_id)"
            " VALUES (?, ?, 'ics', ?)",
            ("Evil", "2027-01-20T23:59:00+09:00",
             "x\r\nSUMMARY:Injected"),
        )
        conn.execute(
            "INSERT INTO assignments (title, due_at, source, external_id)"
            " VALUES (?, ?, 'ics', 'assignment-3@study-agent-ai')",
            ("Collide", "2027-01-21T23:59:00+09:00"),
        )
    make_todo(client)  # gets id 3; also add a manual row with id 1 shape
    text = client.get("/exports/calendar.ics?include=todos").text
    assert "SUMMARY:Injected" not in text
    uids = [line[4:] for line in text.splitlines() if line.startswith("UID:")]
    assert len(uids) == len(set(uids))


def test_export_skips_broken_due_at(client):
    make_todo(client)
    with get_connection() as conn:
        conn.execute(
            "INSERT INTO assignments (title, due_at) VALUES ('Broken', 'not-a-date')"
        )
    res = client.get("/exports/calendar.ics?include=todos")
    assert res.status_code == 200
    assert "Homework 1" in res.text
    assert "Broken" not in res.text
