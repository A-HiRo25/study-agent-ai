import os
import tempfile

import pytest
from fastapi.testclient import TestClient

_INITIAL_DB = os.path.join(tempfile.gettempdir(), "study_agent_tutor_bootstrap.db")
os.environ["DATABASE_PATH"] = _INITIAL_DB

from app import db, gemini  # noqa: E402
from app.db import init_db  # noqa: E402
from app.main import app  # noqa: E402


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "test.db")
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    init_db()
    with TestClient(app) as test_client:
        yield test_client


def setup_todo_and_key(client):
    todo = client.post(
        "/todos",
        json={
            "title": "Loop homework",
            "due_at": "2027-02-10T23:59:00+09:00",
            "subject_name": "CIS 1068",
        },
    ).json()
    client.put("/settings/api-key", json={"api_key": "fake-key-5678"})
    return todo


def test_tutor_without_key_is_503(client):
    todo = client.post(
        "/todos", json={"title": "x", "due_at": "2027-02-10T00:00:00+09:00"}
    ).json()
    res = client.post("/tutor/ask", json={"todo_id": todo["id"], "question": "hi"})
    assert res.status_code == 503


def test_tutor_empty_question_from_todo(client, monkeypatch):
    todo = setup_todo_and_key(client)
    client.put("/settings", json={"profile_call_name": "Master"})
    seen = {}

    def fake(api_key, prompt, json_mode=False):
        seen["prompt"] = prompt
        return "Start with the first loop."

    monkeypatch.setattr(gemini, "generate_text_with_meta", lambda *a, **k: (fake(a[0], a[1], json_mode=k.get("json_mode", False)), {"model": "fake", "attempts": [{"model": "fake", "status": "ok"}]}))
    res = client.post("/tutor/ask", json={"todo_id": todo["id"], "question": ""})
    assert res.status_code == 200
    assert res.json()["answer"] == "Start with the first loop."
    assert res.json()["used_syllabus"] is False
    # Context and profile are in the prompt.
    assert "Loop homework" in seen["prompt"]
    assert "CIS 1068" in seen["prompt"]
    assert "Master" in seen["prompt"]
    assert "what to do first" in seen["prompt"]


def test_tutor_uses_syllabus_context(client, monkeypatch):
    todo = setup_todo_and_key(client)
    client.post(
        "/syllabi",
        json={
            "subject_name": "CIS 1068",
            "raw_text": "Week 3: loops and arrays.",
            "grading_text": "Homework 60%, final 40%",
        },
    )
    seen = {}
    monkeypatch.setattr(
        gemini,
        "generate_text_with_meta",
        lambda api_key, prompt, json_mode=False, **kw: (
            seen.update(prompt=prompt) or "answer"
        , {"model": "fake", "attempts": [{"model": "fake", "status": "ok"}]}),
    )
    res = client.post(
        "/tutor/ask",
        json={
            "todo_id": todo["id"],
            "question": "How are loops graded?",
            "history": [{"role": "user", "content": "earlier question"}],
        },
    )
    assert res.status_code == 200
    assert res.json()["used_syllabus"] is True
    assert "Week 3: loops" in seen["prompt"]
    assert "Homework 60%" in seen["prompt"]
    assert "earlier question" in seen["prompt"]


def test_tutor_no_todo_no_question_422(client):
    client.put("/settings/api-key", json={"api_key": "fake-key-5678"})
    assert client.post("/tutor/ask", json={"question": "  "}).status_code == 422


def test_tutor_missing_todo_404(client):
    client.put("/settings/api-key", json={"api_key": "fake-key-5678"})
    res = client.post("/tutor/ask", json={"todo_id": 9999, "question": "hi"})
    assert res.status_code == 404
