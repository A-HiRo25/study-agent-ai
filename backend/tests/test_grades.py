import json
import os
import tempfile

import pytest
from fastapi.testclient import TestClient

_INITIAL_DB = os.path.join(tempfile.gettempdir(), "study_agent_grades_bootstrap.db")
os.environ["DATABASE_PATH"] = _INITIAL_DB

from app import db, gemini  # noqa: E402
from app.db import init_db  # noqa: E402
from app.grades import calculate, grade_letter  # noqa: E402
from app.main import app  # noqa: E402


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "test.db")
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    init_db()
    with TestClient(app) as test_client:
        yield test_client


def item(name, weight, earned=None, max_points=100):
    return {
        "name": name,
        "weight_percent": weight,
        "max_points": max_points,
        "earned_points": earned,
    }


def test_calculate_needed_for_a():
    # Homework 60% scored 80, final 40% remaining. Target 90:
    # earned weighted = 48, need (90-48)/40 = 105 -> not reachable.
    summary = calculate([item("HW", 60, 80), item("Final", 40)], 90)
    assert summary["weight_ok"] is True
    assert summary["current_pace_percent"] == 80
    assert summary["projected_percent"] == 80
    assert summary["projected_grade"] == "B"
    assert summary["needed_remaining_percent"] == 105
    assert summary["reachable"] is False
    # Target 80 needs (80-48)/40 = 80 on the final.
    summary80 = calculate([item("HW", 60, 80), item("Final", 40)], 80)
    assert summary80["needed_remaining_percent"] == 80
    assert summary80["reachable"] is True


def test_calculate_weight_warning_and_normalize():
    # Total 80, not 100: warning, and percents normalize by 80.
    summary = calculate([item("HW", 40, 100), item("Final", 40)], 90)
    assert summary["total_weight"] == 80
    assert summary["weight_ok"] is False
    assert summary["min_percent"] == 50
    assert summary["max_percent"] == 100
    assert summary["needed_remaining_percent"] == 80


def test_calculate_already_secured_and_all_scored():
    summary = calculate([item("HW", 95, 100), item("Final", 5)], 90)
    assert summary["already_secured"] is True
    assert summary["needed_remaining_percent"] == 0
    done = calculate([item("HW", 50, 90), item("Final", 50, 80)], 90)
    assert done["needed_remaining_percent"] is None
    assert done["reachable"] is False
    assert done["projected_percent"] == 85


def test_calculate_max_points_and_no_scores():
    # Quiz max 20, earned 10 = 50%.
    summary = calculate(
        [item("Quiz", 10, 10, max_points=20), item("Final", 90)], 90
    )
    assert summary["current_pace_percent"] == 50
    empty = calculate([item("Final", 100)], 90)
    assert empty["current_pace_percent"] is None
    assert empty["projected_percent"] is None
    assert empty["needed_remaining_percent"] == 90
    assert calculate([], 90)["weight_ok"] is False


def test_grade_letter():
    assert [grade_letter(p) for p in (95, 85, 75, 65, 55)] == list("ABCDF")
    assert grade_letter(None) is None


def test_grade_item_crud_and_summary(client):
    created = client.post(
        "/grades/items",
        json={
            "subject_name": "CIS 1068",
            "name": "Homework",
            "weight_percent": 60,
            "earned_points": 80,
        },
    )
    assert created.status_code == 201
    client.post(
        "/grades/items",
        json={"subject_name": "CIS 1068", "name": "Final", "weight_percent": 40},
    )
    groups = client.get("/grades?target=90").json()
    assert groups[0]["subject_name"] == "CIS 1068"
    assert groups[0]["summary"]["needed_remaining_percent"] == 105
    item_id = created.json()["id"]
    updated = client.put(
        f"/grades/items/{item_id}",
        json={
            "subject_name": "CIS 1068",
            "name": "Homework",
            "weight_percent": 60,
            "earned_points": 100,
        },
    )
    assert updated.json()["earned_points"] == 100
    assert client.delete(f"/grades/items/{item_id}").status_code == 204
    assert client.delete(f"/grades/items/{item_id}").status_code == 404
    bad = client.post(
        "/grades/items",
        json={"subject_name": "X", "name": "Y", "weight_percent": 0},
    )
    assert bad.status_code == 422


def make_syllabus(client):
    return client.post(
        "/syllabi",
        json={
            "subject_name": "CIS 1068",
            "raw_text": "Homework 60%. Final exam 40%. Week 1 intro.",
        },
    ).json()


def test_extract_grades_preview_then_apply(client, monkeypatch):
    syllabus = make_syllabus(client)
    # No key: extraction disabled, manual grades still work.
    res = client.post(f"/syllabi/{syllabus['id']}/extract-grades", json={})
    assert res.status_code == 503
    client.put("/settings/api-key", json={"api_key": "fake-key-5678"})
    monkeypatch.setattr(
        gemini,
        "generate_text_with_meta",
        lambda api_key, prompt, json_mode=False, **kw: (json.dumps(
            {
                "items": [
                    {"name": "Homework", "weight_percent": 60, "max_points": 100},
                    {"name": "Final exam", "weight_percent": 40, "max_points": 100},
                ],
                "grading_text": "Homework 60%, final 40%",
                "schedule_text": "Week 1 intro",
            }
        ), {"model": "fake", "attempts": [{"model": "fake", "status": "ok"}]}),
    )
    preview = client.post(f"/syllabi/{syllabus['id']}/extract-grades", json={})
    assert preview.status_code == 200
    assert preview.json()["summary"]["weight_ok"] is True
    # Preview does not save anything.
    assert client.get("/grades").json() == []
    applied = client.post(
        f"/syllabi/{syllabus['id']}/apply-grades",
        json={
            "items": preview.json()["items"],
            "grading_text": preview.json()["grading_text"],
            "schedule_text": preview.json()["schedule_text"],
        },
    )
    assert applied.status_code == 200
    assert len(applied.json()["items"]) == 2
    saved = client.get(f"/syllabi/{syllabus['id']}").json()
    assert saved["grading_text"] == "Homework 60%, final 40%"
    # Enter a score, re-apply same names: score is kept.
    hw = applied.json()["items"][0]
    client.put(
        f"/grades/items/{hw['id']}",
        json={
            "subject_name": "CIS 1068",
            "name": "Homework",
            "weight_percent": 60,
            "earned_points": 90,
        },
    )
    again = client.post(
        f"/syllabi/{syllabus['id']}/apply-grades",
        json={"items": preview.json()["items"]},
    )
    assert again.json()["items"][0]["earned_points"] == 90


def test_extract_grades_invalid_output(client, monkeypatch):
    syllabus = make_syllabus(client)
    client.put("/settings/api-key", json={"api_key": "fake-key-5678"})
    monkeypatch.setattr(
        gemini, "generate_text", lambda *a, **k: '{"items": [{"name": "x"}]}'
    )
    res = client.post(f"/syllabi/{syllabus['id']}/extract-grades", json={})
    assert res.status_code == 502
