import json
import os
import tempfile

import pytest
from fastapi.testclient import TestClient

_INITIAL_DB = os.path.join(tempfile.gettempdir(), "study_agent_ai_bootstrap.db")
os.environ["DATABASE_PATH"] = _INITIAL_DB

from app import db, gemini  # noqa: E402
from app.db import init_db  # noqa: E402
from app.main import app  # noqa: E402

FAKE_KEY = "fake-test-key-1234"


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "test.db")
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    init_db()
    with TestClient(app) as test_client:
        yield test_client


def make_todo(client, **overrides):
    payload = {
        "title": "Report",
        "due_at": "2027-02-10T23:59:00+09:00",
        "subject_name": "CIS 1068",
        "estimated_minutes": 180,
    }
    payload.update(overrides)
    return client.post("/todos", json=payload).json()


def set_key(client):
    res = client.put("/settings/api-key", json={"api_key": FAKE_KEY})
    assert res.status_code == 200
    return res


def test_api_key_status_masked_and_delete(client):
    assert client.get("/settings/api-key").json() == {
        "configured": False,
        "source": None,
        "masked": None,
    }
    res = set_key(client)
    body = res.json()
    assert body["configured"] is True
    assert body["source"] == "stored"
    assert body["masked"].endswith("1234")
    assert FAKE_KEY not in res.text
    # Settings and export must never contain the key.
    assert FAKE_KEY not in client.get("/settings").text
    assert FAKE_KEY not in client.get("/export").text

    res = client.delete("/settings/api-key")
    assert res.json()["configured"] is False


def test_api_key_env_fallback(client, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "env-key-9999")
    body = client.get("/settings/api-key").json()
    assert body == {
        "configured": True,
        "source": "environment",
        "masked": "••••••••9999",
    }
    # Stored key wins over the environment key.
    set_key(client)
    assert client.get("/settings/api-key").json()["source"] == "stored"
    # Deleting the stored key falls back to the environment key.
    assert client.delete("/settings/api-key").json()["source"] == "environment"


def test_api_key_invalid_never_echoed(client):
    for bad in ["", "  ", "has space", "x" * 600]:
        res = client.put("/settings/api-key", json={"api_key": bad})
        assert res.status_code == 422
        if bad.strip():
            assert bad.strip() not in res.text
    # Sending the key to the wrong endpoint must not echo it either.
    res = client.put("/settings", json={"gemini_api_key": FAKE_KEY})
    assert res.status_code == 422
    assert FAKE_KEY not in res.text


def test_breakdown_without_key_is_503_and_app_still_works(client):
    todo = make_todo(client)
    res = client.post(f"/todos/{todo['id']}/breakdown", json={})
    assert res.status_code == 503
    assert client.get("/todos").status_code == 200
    assert client.get("/health").status_code == 200


def test_breakdown_success_with_mock(client, monkeypatch):
    todo = make_todo(client)
    set_key(client)
    client.put(
        "/settings",
        json={"profile_call_name": "Master", "profile_tone": "casual"},
    )
    seen = {}

    def fake_generate(api_key, prompt, json_mode=False):
        seen["api_key"] = api_key
        seen["prompt"] = prompt
        seen["json_mode"] = json_mode
        return json.dumps(
            {
                "steps": [
                    {
                        "title": "Read the task",
                        "detail": "Check requirements",
                        "estimated_minutes": 20,
                        "days_before_due": 3,
                    },
                    {
                        "title": "Write draft",
                        "detail": "",
                        "estimated_minutes": 90,
                        "days_before_due": 1,
                    },
                ]
            }
        )

    monkeypatch.setattr(gemini, "generate_text_with_meta", lambda *a, **k: (fake_generate(a[0], a[1], json_mode=k.get("json_mode", False)), {"model": "fake", "attempts": [{"model": "fake", "status": "ok"}]}))
    res = client.post(
        f"/todos/{todo['id']}/breakdown",
        json={"note": "I am weak at writing", "language": "en"},
    )
    assert res.status_code == 200
    body = res.json()
    assert body["total_estimated_minutes"] == 110
    assert [step["title"] for step in body["steps"]] == [
        "Read the task",
        "Write draft",
    ]
    # Middle deadline is calculated here: 3 days before 2027-02-10.
    assert body["steps"][0]["suggested_due_at"].startswith("2027-02-07")
    assert seen["api_key"] == FAKE_KEY
    assert seen["json_mode"] is True
    assert "Master" in seen["prompt"]  # profile call name
    assert "casual" in seen["prompt"]  # profile tone
    assert "CIS 1068" in seen["prompt"]
    assert FAKE_KEY not in res.text
    assert FAKE_KEY not in seen["prompt"]
    # Preview only: nothing saved yet.
    assert len(client.get("/todos").json()) == 1


def test_breakdown_invalid_output_retries_then_errors(client, monkeypatch):
    todo = make_todo(client)
    set_key(client)
    calls = []

    def fake_generate(api_key, prompt, json_mode=False):
        calls.append(prompt)
        return "sorry, no JSON here"

    monkeypatch.setattr(gemini, "generate_text_with_meta", lambda *a, **k: (fake_generate(a[0], a[1], json_mode=k.get("json_mode", False)), {"model": "fake", "attempts": [{"model": "fake", "status": "ok"}]}))
    res = client.post(f"/todos/{todo['id']}/breakdown", json={})
    assert res.status_code == 502
    assert "invalid format" in res.json()["detail"]
    assert len(calls) == 2  # first try + one retry


def test_breakdown_bad_step_values_rejected(client, monkeypatch):
    todo = make_todo(client)
    set_key(client)
    bad = json.dumps(
        {"steps": [{"title": "", "estimated_minutes": 0, "days_before_due": -1}]}
    )
    monkeypatch.setattr(
        gemini, "generate_text", lambda *a, **k: bad
    )
    res = client.post(f"/todos/{todo['id']}/breakdown", json={})
    assert res.status_code == 502


def test_breakdown_upstream_error_is_502_without_key(client, monkeypatch):
    todo = make_todo(client)
    set_key(client)

    def fake_generate(api_key, prompt, json_mode=False):
        raise gemini.AiError("AI request failed (429).")

    monkeypatch.setattr(gemini, "generate_text_with_meta", lambda *a, **k: (fake_generate(a[0], a[1], json_mode=k.get("json_mode", False)), {"model": "fake", "attempts": [{"model": "fake", "status": "ok"}]}))
    res = client.post(f"/todos/{todo['id']}/breakdown", json={})
    assert res.status_code == 502
    assert FAKE_KEY not in res.text


def test_breakdown_apply_registers_subtasks(client):
    todo = make_todo(client)
    res = client.post(
        f"/todos/{todo['id']}/breakdown/apply",
        json={
            "steps": [
                {
                    "title": "Read the task",
                    "detail": "Check requirements",
                    "estimated_minutes": 20,
                    "due_at": "2027-02-07T23:59:00+09:00",
                },
                {
                    "title": "Write draft",
                    "estimated_minutes": 90,
                    "due_at": "2027-02-09T23:59:00+09:00",
                },
            ]
        },
    )
    assert res.status_code == 201
    created = res.json()
    assert len(created) == 2
    assert created[0]["parent_assignment_id"] == todo["id"]
    assert created[0]["subject_name"] == "CIS 1068"
    assert created[0]["description"] == "Check requirements"
    assert created[0]["source"] == "breakdown"
    assert len(client.get("/todos").json()) == 3


def test_breakdown_missing_todo_404(client):
    set_key(client)
    assert client.post("/todos/9999/breakdown", json={}).status_code == 404
    res = client.post(
        "/todos/9999/breakdown/apply",
        json={"steps": [{"title": "x", "due_at": "2027-02-07T00:00:00+09:00"}]},
    )
    assert res.status_code == 404
