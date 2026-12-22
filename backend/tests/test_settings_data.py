import os
import tempfile

import pytest
from fastapi.testclient import TestClient

os.environ.setdefault(
    "DATABASE_PATH",
    os.path.join(tempfile.gettempdir(), "study_agent_settings_bootstrap.db"),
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


def test_settings_defaults_and_update(client):
    data = client.get("/settings").json()
    assert data == {
        "language": "auto",
        "theme": "system",
        "week_start": 0,
        "notification_stages": [7, 3, 1, 0],
        "available_minutes_per_day": 120,
        "profile_display_name": "",
        "profile_call_name": "",
        "profile_tone": "polite",
        "profile_length": "short",
        "profile_custom_instructions": "",
        "profile_grade_major": "",
    }
    updated = client.put(
        "/settings",
        json={"language": "ja", "theme": "dark", "week_start": 1,
              "notification_stages": [3, 1, 3]},
    ).json()
    assert updated["language"] == "ja"
    assert updated["theme"] == "dark"
    assert updated["week_start"] == 1
    assert updated["notification_stages"] == [3, 1]
    assert updated["available_minutes_per_day"] == 120  # untouched


def test_settings_reject_unknown_and_secret_keys(client):
    assert client.put("/settings", json={"gemini_api_key": "x"}).status_code == 422
    assert client.put("/settings", json={"language": "fr"}).status_code == 422
    assert client.put("/settings", json={"week_start": 2}).status_code == 422
    assert (
        client.put("/settings", json={"notification_stages": [5]}).status_code
        == 422
    )
    assert (
        client.put(
            "/settings", json={"available_minutes_per_day": 2000}
        ).status_code
        == 422
    )


def test_export_import_round_trip(client):
    client.post(
        "/todos",
        json={"title": "Homework", "due_at": "2027-02-05T23:59:00+09:00",
              "subject_name": "Math", "estimated_minutes": 60},
    )
    client.put("/settings", json={"language": "ja"})
    exported = client.get("/export").json()
    assert exported["version"] == 1
    assert exported["assignments"][0]["title"] == "Homework"
    assert exported["settings"] == {"language": "ja"}

    # Wipe by importing an empty export, then restore.
    empty = {"version": 1, "subjects": [], "assignments": [],
             "study_logs": [], "notifications": [], "settings": {}}
    assert client.post("/import", json=empty).status_code == 200
    assert client.get("/todos").json() == []

    assert client.post("/import", json=exported).status_code == 200
    todos = client.get("/todos").json()
    assert len(todos) == 1
    assert todos[0]["subject_name"] == "Math"
    assert client.get("/settings").json()["language"] == "ja"


def test_import_bad_data_keeps_old_data(client):
    client.post(
        "/todos",
        json={"title": "Keep me", "due_at": "2027-02-05T23:59:00+09:00"},
    )
    bad = {
        "version": 1,
        "subjects": [],
        # subject_id 999 does not exist: foreign key error.
        "assignments": [
            {"id": 1, "subject_id": 999, "title": "Bad",
             "due_at": "2027-02-05T23:59:00+09:00"}
        ],
        "study_logs": [],
        "notifications": [],
        "settings": {},
    }
    assert client.post("/import", json=bad).status_code == 422
    todos = client.get("/todos").json()
    assert [todo["title"] for todo in todos] == ["Keep me"]

    assert client.post("/import", json={"version": 2}).status_code == 422


def test_export_never_includes_secret_settings(client):
    with get_connection() as conn:
        conn.execute(
            "INSERT INTO settings (key, value) VALUES ('gemini_api_key', '\"x\"')"
        )
    exported = client.get("/export").json()
    assert "gemini_api_key" not in exported["settings"]
    # Import does not write secret keys, and does not delete the
    # secret already on this device either.
    payload = {"version": 1, "settings": {"gemini_api_key": "y", "theme": "dark"}}
    assert client.post("/import", json=payload).status_code == 200
    with get_connection() as conn:
        rows = dict(conn.execute("SELECT key, value FROM settings"))
    assert rows["theme"] == '"dark"'
    assert rows["gemini_api_key"] == '"x"'  # kept, not overwritten


def test_profile_settings_and_prompt(client):
    from app.profile import build_profile_prompt

    assert build_profile_prompt(client.get("/settings").json()) == (
        "Use polite language.\nKeep answers short."
    )
    updated = client.put(
        "/settings",
        json={
            "profile_display_name": "Taro",
            "profile_call_name": "Taro-san",
            "profile_tone": "casual",
            "profile_length": "detailed",
            "profile_grade_major": "3rd year, Computer Science",
            "profile_custom_instructions": "Use examples from daily life.",
        },
    ).json()
    prompt = build_profile_prompt(updated)
    assert "Call the user Taro-san." in prompt
    assert "casual" in prompt
    assert "Explain in detail." in prompt
    assert "Computer Science" in prompt
    assert "daily life" in prompt
    # Profile is part of the JSON export.
    exported = client.get("/export").json()
    assert exported["settings"]["profile_call_name"] == "Taro-san"
    assert (
        client.put("/settings", json={"profile_tone": "rude"}).status_code
        == 422
    )
