"""Assignment breakdown (PR-9).

POST /todos/{id}/breakdown asks the AI to split one assignment into
small steps. The answer must be JSON in a fixed format; it is
checked with pydantic. If the format is wrong, the AI is asked once
more, and if it is still wrong the user sees an error. Nothing is
saved by this endpoint: the user edits the steps on screen first,
then POST /todos/{id}/breakdown/apply registers them together as
subtask TODOs linked to the parent assignment.

Middle deadlines are calculated by this program, not by the AI: the
AI only says how many days before the deadline each step should be
done, and the date is computed here.
"""

import json
from datetime import timedelta
from typing import Literal, Optional

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, field_validator

from app import ai, clock
from app.db import get_connection
from app.profile import build_profile_prompt
from app.settings import get_all_settings
from app.todos import TodoOut, _clean_due_at, _clean_title, _fetch_todo

router = APIRouter(tags=["breakdown"])

MAX_STEPS = 20
INVALID_FORMAT = "AI returned an invalid format. Please try again."


class BreakdownStep(BaseModel):
    model_config = ConfigDict(extra="ignore")

    title: str = Field(max_length=200)
    detail: str = Field(default="", max_length=1000)
    estimated_minutes: int = Field(ge=1, le=100_000, strict=True)
    days_before_due: int = Field(ge=0, le=365, strict=True)

    @field_validator("title")
    @classmethod
    def validate_title(cls, value: str) -> str:
        return _clean_title(value)

    @field_validator("detail")
    @classmethod
    def validate_detail(cls, value: str) -> str:
        return value.strip()


_STEPS_ADAPTER = TypeAdapter(list[BreakdownStep])


def parse_breakdown(text: str) -> list[BreakdownStep]:
    """Parse and validate the AI answer. Raises ValueError if bad."""
    cleaned = text.strip()
    if cleaned.startswith("```"):
        lines = cleaned.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        cleaned = "\n".join(lines).strip()
    try:
        data = json.loads(cleaned)
    except ValueError as exc:
        raise ValueError("not JSON") from exc
    if isinstance(data, dict):
        data = data.get("steps")
    if not isinstance(data, list) or not 1 <= len(data) <= MAX_STEPS:
        raise ValueError("steps must be a list of 1 to 20 items")
    try:
        return _STEPS_ADAPTER.validate_python(data)
    except Exception as exc:
        raise ValueError("step format is wrong") from exc


def build_breakdown_prompt(todo: TodoOut, settings: dict, note: str,
                           language: str) -> str:
    profile = build_profile_prompt(settings)
    remaining = clock.parse_iso(todo.due_at) - clock.now_jst()
    remaining_hours = round(remaining.total_seconds() / 3600, 1)
    language_name = "Japanese" if language == "ja" else "English"
    lines = [
        "You are a study assistant. Split the assignment below into "
        "small steps the student can start one by one.",
        f"Write step titles and details in {language_name}.",
    ]
    if profile:
        lines.append(profile)
    lines += [
        "",
        f"Subject: {todo.subject_name or 'not set'}",
        f"Assignment: {todo.title}",
        f"Deadline: {todo.due_at} (about {remaining_hours} hours from now)",
        f"Status: {todo.status}",
    ]
    if todo.description:
        lines.append(f"Assignment detail: {todo.description}")
    if todo.estimated_minutes is not None:
        lines.append(f"Student estimate: {todo.estimated_minutes} minutes in total")
    if note.strip():
        lines.append(f"Student note: {note.strip()}")
    lines += [
        "",
        "Return only JSON in this format, with no other text:",
        '{"steps": [{"title": "short step name", "detail": "what to do",'
        ' "estimated_minutes": 30, "days_before_due": 2}]}',
        "Make 3 to 10 steps. estimated_minutes is an integer of 1 or more.",
        "days_before_due is an integer of 0 or more: how many days before "
        "the deadline this step should be finished. Earlier steps have "
        "larger values. The last step is usually 0 or 1.",
    ]
    return "\n".join(lines)


class BreakdownRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    note: str = Field(default="", max_length=2000)
    language: Literal["ja", "en"] = "ja"


class StepOut(BaseModel):
    title: str
    detail: str
    estimated_minutes: int
    days_before_due: int
    suggested_due_at: str


class BreakdownOut(BaseModel):
    todo_id: int
    steps: list[StepOut]
    total_estimated_minutes: int


def _suggested_due(todo: TodoOut, days_before_due: int, index: int = 0,
                   total: int = 1) -> str:
    due = clock.parse_iso(todo.due_at)
    suggested = due - timedelta(days=days_before_due)
    now = clock.now_jst()
    if due > now and suggested < now:
        # Do not suggest a middle deadline that is already past.
        # Spread such steps between now and the deadline, in order.
        suggested = now + (due - now) * (index + 1) / (total + 1)
    if suggested > due:
        suggested = due
    return suggested.isoformat()


@router.post("/todos/{todo_id}/breakdown", response_model=BreakdownOut)
def breakdown_todo(todo_id: int, payload: BreakdownRequest) -> BreakdownOut:
    with get_connection() as conn:
        todo = _fetch_todo(conn, todo_id)
        settings = get_all_settings(conn)
    prompt = build_breakdown_prompt(todo, settings, payload.note, payload.language)
    text = ai.call_llm_purpose(conn, "breakdown", prompt, json_mode=True)
    try:
        steps = parse_breakdown(text)
    except ValueError:
        # One retry with a correction note, then show an error.
        retry_prompt = (
            prompt
            + "\n\nYour last answer was not valid JSON in the required "
            "format. Return only the JSON object, with no other text."
        )
        text = ai.call_llm_purpose(conn, "breakdown", retry_prompt, json_mode=True)
        try:
            steps = parse_breakdown(text)
        except ValueError:
            raise HTTPException(status_code=502, detail=INVALID_FORMAT) from None
    return BreakdownOut(
        todo_id=todo_id,
        steps=[
            StepOut(
                title=step.title,
                detail=step.detail,
                estimated_minutes=step.estimated_minutes,
                days_before_due=step.days_before_due,
                suggested_due_at=_suggested_due(
                    todo, step.days_before_due, index, len(steps)
                ),
            )
            for index, step in enumerate(steps)
        ],
        total_estimated_minutes=sum(step.estimated_minutes for step in steps),
    )


class ApplyStep(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(max_length=200)
    detail: str = Field(default="", max_length=1000)
    estimated_minutes: Optional[int] = Field(default=None, ge=0, le=1_000_000)
    due_at: str

    @field_validator("title")
    @classmethod
    def validate_title(cls, value: str) -> str:
        return _clean_title(value)

    @field_validator("due_at")
    @classmethod
    def validate_due_at(cls, value: str) -> str:
        return _clean_due_at(value)


class ApplyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    steps: list[ApplyStep] = Field(min_length=1, max_length=MAX_STEPS)


@router.post(
    "/todos/{todo_id}/breakdown/apply",
    response_model=list[TodoOut],
    status_code=status.HTTP_201_CREATED,
)
def apply_breakdown(todo_id: int, payload: ApplyRequest) -> list[TodoOut]:
    with get_connection() as conn:
        parent = conn.execute(
            "SELECT subject_id FROM assignments WHERE id = ?", (todo_id,)
        ).fetchone()
        if parent is None:
            raise HTTPException(status_code=404, detail="TODO not found.")
        created_ids = []
        for step in payload.steps:
            cursor = conn.execute(
                "INSERT INTO assignments (subject_id, title, due_at, status,"
                " estimated_minutes, description, parent_assignment_id, source)"
                " VALUES (?, ?, ?, 'not_started', ?, ?, ?, 'breakdown')",
                (
                    parent[0],
                    step.title,
                    step.due_at,
                    step.estimated_minutes,
                    step.detail.strip() or None,
                    todo_id,
                ),
            )
            created_ids.append(cursor.lastrowid)
        return [_fetch_todo(conn, created_id) for created_id in created_ids]
