import pytest
from fastapi.testclient import TestClient

from app import db
from app.db import get_connection, init_db
from app.ics_import import import_ics_text, parse_ics
from app.main import app


@pytest.fixture()
def conn(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "test.db")
    init_db()
    with get_connection() as connection:
        yield connection


def make_ics(*events: str) -> str:
    body = "\r\n".join(events)
    return f"BEGIN:VCALENDAR\r\nVERSION:2.0\r\n{body}\r\nEND:VCALENDAR\r\n"


def make_event(uid: str, summary: str, dtstart: str, extra: str = "") -> str:
    lines = [
        "BEGIN:VEVENT",
        f"UID:{uid}",
        f"SUMMARY:{summary}",
        dtstart,
    ]
    if extra:
        lines.append(extra)
    lines.append("END:VEVENT")
    return "\r\n".join(lines)


BASIC = make_ics(
    make_event(
        "fake-1@example.com",
        "Homework 1 [CIS 1068]",
        "DTSTART:20270120T145900Z",
        "DTEND:20270120T145900Z",
    )
)


def all_assignments(conn):
    return conn.execute(
        "SELECT title, due_at, status, source, external_id, subject_id"
        " FROM assignments ORDER BY id"
    ).fetchall()


def test_first_import_creates_assignment(conn):
    summary = import_ics_text(conn, BASIC)
    assert summary == {"created": 1, "updated": 0, "unchanged": 0, "skipped": 0, "subject_candidates": []}
    rows = all_assignments(conn)
    assert len(rows) == 1
    assert rows[0][0] == "Homework 1"
    # 14:59 UTC is 23:59 in Japan time on the same day.
    assert rows[0][1] == "2027-01-20T23:59:00+09:00"
    assert rows[0][2] == "not_started"
    assert rows[0][3] == "ics"
    # Subject name in brackets is saved as a subject.
    subject = conn.execute("SELECT name FROM subjects").fetchone()
    assert subject[0] == "CIS 1068"
    assert rows[0][5] is not None


def test_second_identical_import_makes_no_duplicate(conn):
    import_ics_text(conn, BASIC)
    summary = import_ics_text(conn, BASIC)
    assert summary == {"created": 0, "updated": 0, "unchanged": 1, "skipped": 0, "subject_candidates": []}
    assert len(all_assignments(conn)) == 1
    assert conn.execute("SELECT COUNT(*) FROM subjects").fetchone()[0] == 1


def test_changed_due_date_updates_in_place(conn):
    import_ics_text(conn, BASIC)
    changed = make_ics(
        make_event(
            "fake-1@example.com",
            "Homework 1 [CIS 1068]",
            "DTSTART:20270122T145900Z",
            "DTEND:20270122T145900Z",
        )
    )
    summary = import_ics_text(conn, changed)
    assert summary == {"created": 0, "updated": 1, "unchanged": 0, "skipped": 0, "subject_candidates": []}
    rows = all_assignments(conn)
    assert len(rows) == 1
    assert rows[0][1] == "2027-01-22T23:59:00+09:00"


def test_done_status_is_kept_on_reimport(conn):
    import_ics_text(conn, BASIC)
    with conn:
        conn.execute("UPDATE assignments SET status = 'done'")
    changed = BASIC.replace("Homework 1", "Homework 1 (revised)")
    summary = import_ics_text(conn, changed)
    assert summary["updated"] == 1
    row = all_assignments(conn)[0]
    assert row[0] == "Homework 1 (revised)"
    assert row[2] == "done"


def test_tzid_and_floating_time(conn):
    ics = make_ics(
        make_event(
            "fake-tzid@example.com",
            "Quiz",
            "DTSTART;TZID=Asia/Tokyo:20270120T235900",
        ),
        make_event(
            "fake-ny@example.com",
            "Report",
            "DTSTART;TZID=America/New_York:20270120T095900",
        ),
        make_event(
            "fake-floating@example.com",
            "Reading",
            "DTSTART:20270120T235900",
        ),
    )
    summary = import_ics_text(conn, ics)
    assert summary["created"] == 3
    due = {row[0]: row[1] for row in all_assignments(conn)}
    assert due["Quiz"] == "2027-01-20T23:59:00+09:00"
    # 09:59 in New York (EST, UTC-5) is 23:59 in Japan time.
    assert due["Report"] == "2027-01-20T23:59:00+09:00"
    # Floating time is read as Japan time.
    assert due["Reading"] == "2027-01-20T23:59:00+09:00"


def test_all_day_date_and_due(conn):
    ics = make_ics(
        make_event(
            "fake-allday@example.com",
            "Exam day",
            "DTSTART;VALUE=DATE:20270120",
            "DTEND;VALUE=DATE:20270121",
        ),
        "\r\n".join(
            [
                "BEGIN:VTODO",
                "UID:fake-todo@example.com",
                "SUMMARY:Submit form",
                "DUE;VALUE=DATE:20270125",
                "END:VTODO",
            ]
        ),
    )
    summary = import_ics_text(conn, ics)
    assert summary["created"] == 2
    due = {row[0]: row[1] for row in all_assignments(conn)}
    # All-day DTEND is the next day, so the due day is January 20.
    assert due["Exam day"] == "2027-01-20T23:59:00+09:00"
    assert due["Submit form"] == "2027-01-25T23:59:00+09:00"


def test_line_folding_and_escaped_text():
    folded = make_ics(
        "\r\n".join(
            [
                "BEGIN:VEVENT",
                "UID:fake-fold@example.com",
                "SUMMARY:Long homework\\, part 1\\; read chap",
                " ter 3 [MATH 1042]",
                "DTSTART:20270120T145900Z",
                "DESCRIPTION:First line\\nSecond line",
                "END:VEVENT",
            ]
        )
    )
    events, skipped = parse_ics(folded)
    assert skipped == 0
    assert events[0].title == "Long homework, part 1; read chapter 3"
    assert events[0].subject_name == "MATH 1042"
    assert events[0].description == "First line\nSecond line"


def test_missing_uid_uses_stable_hash(conn):
    ics = make_ics(
        "\r\n".join(
            [
                "BEGIN:VEVENT",
                "SUMMARY:No uid homework",
                "DTSTART:20270120T145900Z",
                "END:VEVENT",
            ]
        )
    )
    first = import_ics_text(conn, ics)
    second = import_ics_text(conn, ics)
    assert first["created"] == 1
    assert second == {"created": 0, "updated": 0, "unchanged": 1, "skipped": 0, "subject_candidates": []}
    assert all_assignments(conn)[0][4].startswith("hash:")


def test_bad_and_recurring_events_are_skipped(conn):
    ics = make_ics(
        make_event(
            "fake-weekly@example.com",
            "Weekly class",
            "DTSTART:20270120T010000Z",
            "RRULE:FREQ=WEEKLY",
        ),
        make_event("fake-nodate@example.com", "No date", "DESCRIPTION:hello"),
        make_event(
            "fake-good@example.com",
            "Good homework",
            "DTSTART:20270120T145900Z",
        ),
    )
    summary = import_ics_text(conn, ics)
    assert summary == {"created": 1, "updated": 0, "unchanged": 0, "skipped": 2, "subject_candidates": []}
    assert [row[0] for row in all_assignments(conn)] == ["Good homework"]


def test_import_endpoint(conn):
    with TestClient(app) as client:
        res = client.post(
            "/imports/ics",
            content=BASIC.encode("utf-8"),
            headers={"Content-Type": "text/calendar"},
        )
        assert res.status_code == 200
        assert res.json() == {
            "created": 1,
            "updated": 0,
            "unchanged": 0,
            "skipped": 0,
            "subject_candidates": [],
        }

        res = client.post(
            "/imports/ics",
            content=BASIC.encode("utf-8"),
            headers={"Content-Type": "text/calendar"},
        )
        assert res.status_code == 200
        assert res.json()["created"] == 0
        assert res.json()["unchanged"] == 1

        # Wrong Content-Type is rejected (also blocks simple CSRF posts).
        res = client.post("/imports/ics", content=b"not a calendar")
        assert res.status_code == 415

        res = client.post(
            "/imports/ics",
            content=b"not a calendar",
            headers={"Content-Type": "text/calendar"},
        )
        assert res.status_code == 400


def test_valarm_does_not_replace_event_fields(conn):
    ics = make_ics(
        "\r\n".join(
            [
                "BEGIN:VEVENT",
                "UID:fake-alarm@example.com",
                "BEGIN:VALARM",
                "DESCRIPTION:Alarm text, not the event description",
                "SUMMARY:Alarm summary",
                "TRIGGER:-PT1H",
                "END:VALARM",
                "SUMMARY:Real homework [CIS 1068]",
                "DESCRIPTION:Real description",
                "DTSTART:20270120T145900Z",
                "END:VEVENT",
            ]
        )
    )
    summary = import_ics_text(conn, ics)
    assert summary["created"] == 1
    assert [row[0] for row in all_assignments(conn)] == ["Real homework"]


def test_recurrence_id_instance_is_skipped(conn):
    ics = make_ics(
        make_event(
            "fake-series@example.com",
            "Moved class",
            "DTSTART:20270120T145900Z",
            "RECURRENCE-ID:20270113T145900Z",
        )
    )
    summary = import_ics_text(conn, ics)
    assert summary == {"created": 0, "updated": 0, "unchanged": 0, "skipped": 1, "subject_candidates": []}


def test_utc_rollover_to_next_day_in_japan(conn):
    ics = make_ics(
        make_event(
            "fake-rollover@example.com",
            "Late homework",
            "DTSTART:20270120T160000Z",
        )
    )
    import_ics_text(conn, ics)
    assert all_assignments(conn)[0][1] == "2027-01-21T01:00:00+09:00"


def test_done_status_kept_when_due_date_changes(conn):
    import_ics_text(conn, BASIC)
    conn.execute("UPDATE assignments SET status = 'done'")
    conn.commit()
    changed = BASIC.replace("20270120T145900Z", "20270122T145900Z")
    summary = import_ics_text(conn, changed)
    assert summary["updated"] == 1
    row = all_assignments(conn)[0]
    assert row[1] == "2027-01-22T23:59:00+09:00"
    assert row[2] == "done"


def test_generic_ics_without_subject_mark(conn):
    # Moodle/manaba style: plain title, no subject mark, DTSTART only.
    ics = make_ics(
        make_event(
            "moodle-1@example.ac.jp",
            "レポート提出",
            "DTSTART:20270120T145900Z",
        )
    )
    summary = import_ics_text(conn, ics)
    assert summary["created"] == 1
    row = all_assignments(conn)[0]
    assert row[0] == "レポート提出"
    assert row[1] == "2027-01-20T23:59:00+09:00"
    assert row[5] is None  # no subject, but import still works


def test_japanese_bracket_subject_prefix_and_suffix(conn):
    ics = make_ics(
        make_event(
            "jp-1@example.ac.jp",
            "【線形代数】第3回レポート",
            "DTSTART;TZID=Asia/Tokyo:20270120T235900",
        ),
        make_event(
            "jp-2@example.ac.jp",
            "小テスト【英語コミュニケーション】",
            "DTSTART:20270121T235900",
        ),
    )
    summary = import_ics_text(conn, ics)
    assert summary["created"] == 2
    rows = conn.execute(
        "SELECT a.title, s.name FROM assignments a"
        " LEFT JOIN subjects s ON s.id = a.subject_id ORDER BY a.id"
    ).fetchall()
    assert tuple(rows[0]) == ("第3回レポート", "線形代数")
    assert tuple(rows[1]) == ("小テスト", "英語コミュニケーション")


def test_categories_used_as_subject(conn):
    ics = make_ics(
        make_event(
            "cat-1@example.ac.jp",
            "Assignment 2 due",
            "DTSTART:20270120T145900Z",
            "CATEGORIES:Data Structures,Assignment",
        )
    )
    assert import_ics_text(conn, ics)["created"] == 1
    row = conn.execute(
        "SELECT a.title, s.name FROM assignments a"
        " LEFT JOIN subjects s ON s.id = a.subject_id"
    ).fetchone()
    assert tuple(row) == ("Assignment 2 due", "Data Structures")


def test_vtodo_due_datetime_and_dtstart_only(conn):
    ics = make_ics(
        "\r\n".join(
            [
                "BEGIN:VTODO",
                "UID:todo-due@example.ac.jp",
                "SUMMARY:Submit report",
                "DTSTART:20270110T090000Z",
                "DUE:20270120T145900Z",
                "END:VTODO",
            ]
        ),
        make_event(
            "start-only@example.ac.jp",
            "Class quiz",
            "DTSTART;TZID=Asia/Tokyo:20270122T100000",
        ),
    )
    assert import_ics_text(conn, ics)["created"] == 2
    due = {row[0]: row[1] for row in all_assignments(conn)}
    # DUE wins over DTSTART in a VTODO.
    assert due["Submit report"] == "2027-01-20T23:59:00+09:00"
    # DTSTART only: the start time is used as the deadline.
    assert due["Class quiz"] == "2027-01-22T10:00:00+09:00"


def test_old_canvas_source_rows_are_migrated(conn):
    conn.execute(
        "INSERT INTO assignments (title, due_at, source, external_id)"
        " VALUES ('Homework 1', '2027-01-20T23:59:00+09:00',"
        " 'canvas_ics', 'fake-1@example.com')"
    )
    conn.commit()
    init_db()  # migration runs here
    summary = import_ics_text(conn, BASIC)
    # Same event after migration: no duplicate is made. It counts as
    # updated because the subject is filled in from the title.
    assert summary["created"] == 0
    assert len(all_assignments(conn)) == 1
