import os
import tempfile
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

_INITIAL_DB = os.path.join(tempfile.gettempdir(), "study_agent_jobs_bootstrap.db")
os.environ["DATABASE_PATH"] = _INITIAL_DB

from app import clock, db  # noqa: E402
from app.db import init_db  # noqa: E402
from app.main import app  # noqa: E402


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "test.db")
    init_db()
    with TestClient(app) as test_client:
        yield test_client


def make_job(client, **overrides):
    payload = {
        "company_name": "Example Corp",
        "stage": "test",
        "title": "Web test",
        "due_at": "2027-02-10T23:59:00+09:00",
        "estimated_minutes": 120,
    }
    payload.update(overrides)
    res = client.post("/jobs", json=payload)
    assert res.status_code == 201
    return res.json()


def test_job_crud(client):
    created = make_job(client)
    assert created["company_name"] == "Example Corp"
    assert client.get("/jobs").json()[0]["id"] == created["id"]
    updated = client.put(
        f"/jobs/{created['id']}",
        json={
            "company_name": "Example Corp",
            "stage": "interview",
            "title": "First interview",
            "due_at": "2027-02-15T10:00:00+09:00",
            "status": "working",
        },
    )
    assert updated.json()["stage"] == "interview"
    assert client.delete(f"/jobs/{created['id']}").status_code == 204
    assert client.delete(f"/jobs/{created['id']}").status_code == 404
    bad = client.post(
        "/jobs",
        json={
            "company_name": "X",
            "stage": "unknown",
            "title": "Y",
            "due_at": "2027-02-10T00:00:00+09:00",
        },
    )
    assert bad.status_code == 422


def test_job_in_calendar(client):
    make_job(client)
    data = client.get("/calendar?month=2027-02").json()
    assert len(data["job_deadlines"]) == 1
    assert data["job_deadlines"][0]["company_name"] == "Example Corp"
    assert client.get("/calendar?month=2027-03").json()["job_deadlines"] == []


def test_job_in_overload(client, monkeypatch):
    now = clock.now_jst()
    monkeypatch.setattr(clock, "now_jst", lambda: now)
    due = (now + timedelta(days=2)).isoformat()
    make_job(client, due_at=due, estimated_minutes=600)
    client.post(
        "/todos",
        json={"title": "Homework", "due_at": due, "estimated_minutes": 600},
    )
    # Done job entries and far-future ones do not count.
    make_job(client, due_at=due, estimated_minutes=999, status="done", title="Done")
    far = (now + timedelta(days=30)).isoformat()
    make_job(client, due_at=far, estimated_minutes=999, title="Far")
    make_job(client, due_at=due, estimated_minutes=None, title="No estimate")
    data = client.get("/overload?days=7&available_minutes_per_day=60").json()
    sources = {source["source"]: source for source in data["sources"]}
    assert sources["assignments"]["minutes"] == 600
    assert sources["job_hunting"]["minutes"] == 600
    assert sources["job_hunting"]["missing_estimate_count"] == 1
    assert data["needed_minutes"] == 1200
    assert data["is_overloaded"] is True
    job_items = [i for i in data["items"] if i["source"] == "job_hunting"]
    assert job_items[0]["title"].startswith("Example Corp:")
