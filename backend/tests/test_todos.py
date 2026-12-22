import os
import tempfile

import pytest
from fastapi.testclient import TestClient

_INITIAL_DB = os.path.join(tempfile.gettempdir(), "study_agent_todos_bootstrap.db")
os.environ["DATABASE_PATH"] = _INITIAL_DB

from app import db  # noqa: E402
from app.db import init_db  # noqa: E402
from app.main import app  # noqa: E402


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "test.db")
    init_db()
    with TestClient(app) as test_client:
        yield test_client


def test_create_and_get_todo(client):
    res = client.post(
        "/todos",
        json={
            "title": "  Homework 1  ",
            "due_at": "2027-02-01T14:00:00Z",
            "subject_name": "  CIS 1068  ",
            "estimated_minutes": 45,
        },
    )
    assert res.status_code == 201
    created = res.json()
    assert created["title"] == "Homework 1"
    assert created["due_at"] == "2027-02-01T23:00:00+09:00"  # normalized to Japan time
    assert created["subject_name"] == "CIS 1068"
    assert created["estimated_minutes"] == 45
    assert created["status"] == "not_started"
    assert created["source"] == "manual"

    get_res = client.get(f"/todos/{created['id']}")
    assert get_res.status_code == 200
    assert get_res.json()["id"] == created["id"]


def test_list_sorted_by_due_at_and_filtered_by_status(client):
    later = client.post(
        "/todos",
        json={"title": "Later", "due_at": "2027-03-01T10:00:00Z"},
    ).json()
    sooner = client.post(
        "/todos",
        json={
            "title": "Sooner",
            "due_at": "2027-01-15T10:00:00Z",
            "status": "working",
        },
    ).json()

    list_res = client.get("/todos")
    assert list_res.status_code == 200
    ids = [item["id"] for item in list_res.json()]
    assert ids == [sooner["id"], later["id"]]

    filtered_res = client.get("/todos", params={"status": "working"})
    assert filtered_res.status_code == 200
    assert [item["id"] for item in filtered_res.json()] == [sooner["id"]]

    invalid_filter = client.get("/todos", params={"status": "invalid"})
    assert invalid_filter.status_code == 422


def test_status_change_and_partial_edit(client):
    created = client.post(
        "/todos",
        json={
            "title": "Lab 1",
            "due_at": "2027-02-10T12:00:00Z",
            "subject_name": "Physics",
            "estimated_minutes": 30,
        },
    ).json()

    # Change status only; other fields stay unchanged.
    status_res = client.put(
        f"/todos/{created['id']}",
        json={"status": "waiting_check"},
    )
    assert status_res.status_code == 200
    updated = status_res.json()
    assert updated["status"] == "waiting_check"
    assert updated["title"] == "Lab 1"
    assert updated["subject_name"] == "Physics"
    assert updated["estimated_minutes"] == 30

    # Edit title, due date, subject, and clear estimated_minutes.
    edit_res = client.put(
        f"/todos/{created['id']}",
        json={
            "title": "Lab 1 revised",
            "due_at": "2027-02-12T15:30:00+09:00",
            "subject_name": "Math",
            "estimated_minutes": None,
            "status": "done",
        },
    )
    assert edit_res.status_code == 200
    edited = edit_res.json()
    assert edited["title"] == "Lab 1 revised"
    assert edited["due_at"] == "2027-02-12T15:30:00+09:00"
    assert edited["subject_name"] == "Math"
    assert edited["estimated_minutes"] is None
    assert edited["status"] == "done"

    # Clear subject_name.
    clear_subject = client.put(
        f"/todos/{created['id']}",
        json={"subject_name": ""},
    )
    assert clear_subject.status_code == 200
    assert clear_subject.json()["subject_name"] is None


def test_delete_and_404(client):
    created = client.post(
        "/todos",
        json={"title": "Temp task", "due_at": "2027-04-01T09:00:00Z"},
    ).json()

    delete_res = client.delete(f"/todos/{created['id']}")
    assert delete_res.status_code == 204

    assert client.get(f"/todos/{created['id']}").status_code == 404
    assert client.put(f"/todos/{created['id']}", json={"status": "done"}).status_code == 404
    assert client.delete(f"/todos/{created['id']}").status_code == 404


@pytest.mark.parametrize(
    "payload",
    [
        {"title": "   ", "due_at": "2027-02-01T10:00:00Z"},
        {"title": "Bad date", "due_at": "not-a-date"},
        {"title": "Bad status", "due_at": "2027-02-01T10:00:00Z", "status": "paused"},
        {"title": "Negative min", "due_at": "2027-02-01T10:00:00Z", "estimated_minutes": -1},
    ],
)
def test_create_validation_errors(client, payload):
    assert client.post("/todos", json=payload).status_code == 422


def test_update_validation_errors(client):
    created = client.post(
        "/todos",
        json={"title": "Valid", "due_at": "2027-02-01T10:00:00Z"},
    ).json()

    assert client.put(f"/todos/{created['id']}", json={"title": ""}).status_code == 422
    assert client.put(f"/todos/{created['id']}", json={"title": None}).status_code == 422
    assert client.put(f"/todos/{created['id']}", json={"due_at": None}).status_code == 422
    assert client.put(f"/todos/{created['id']}", json={"status": None}).status_code == 422
    assert client.put(f"/todos/{created['id']}", json={"status": "todo"}).status_code == 422
    assert client.put(f"/todos/{created['id']}", json={"due_at": "bad"}).status_code == 422
    assert (
        client.put(f"/todos/{created['id']}", json={"estimated_minutes": -5}).status_code
        == 422
    )
