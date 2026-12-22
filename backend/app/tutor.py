"""AI tutor from a TODO (PR-10).

POST /tutor/ask answers a question with context already attached:
subject, assignment, deadline, remaining time, status, and the
registered syllabus of the subject when there is one. The user can
ask with an empty question from a TODO; then the tutor explains how
to start. Without a TODO and without a question there is nothing to
answer, so that is a 422.

The profile (call name, tone, length) is reflected in the prompt.
When no API key is set, this returns 503 and the UI disables the
tutor; the rest of the app is not affected.
"""

from typing import Literal, Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from app import ai, clock
from app.db import get_connection
from app.profile import build_profile_prompt
from app.settings import get_all_settings
from app.syllabus import get_syllabus_for_subject
from app.todos import _fetch_todo

router = APIRouter(prefix="/tutor", tags=["tutor"])

MAX_HISTORY = 10
SYLLABUS_CHARS = 8000
SYLLABUS_PART_CHARS = 2000


class HistoryItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=4000)


class TutorRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    todo_id: Optional[int] = Field(default=None, gt=0)
    subject_name: Optional[str] = Field(default=None, max_length=200)
    question: str = Field(default="", max_length=4000)
    history: list[HistoryItem] = Field(default_factory=list, max_length=50)
    language: Literal["ja", "en"] = "ja"


class TutorOut(BaseModel):
    answer: str
    todo_id: Optional[int] = Field(default=None, gt=0)
    used_syllabus: bool = False


def build_tutor_prompt(todo, syllabus, settings, question, history,
                       language) -> str:
    profile = build_profile_prompt(settings)
    language_name = "Japanese" if language == "ja" else "English"
    lines = [
        "You are a study tutor for a university student.",
        f"Answer in {language_name}.",
        "Help the student think; do not just give a finished answer "
        "to submit as their own work.",
    ]
    if profile:
        lines.append(profile)
    if todo is not None:
        remaining = clock.parse_iso(todo.due_at) - clock.now_jst()
        remaining_hours = round(remaining.total_seconds() / 3600, 1)
        lines += [
            "",
            "Assignment context:",
            f"Subject: {todo.subject_name or 'not set'}",
            f"Assignment: {todo.title}",
            f"Deadline: {todo.due_at} ("
            + (
                f"about {remaining_hours} hours from now)"
                if remaining_hours >= 0
                else f"overdue by about {abs(remaining_hours)} hours)"
            ),
            f"Status: {todo.status}",
        ]
        if todo.description:
            lines.append(f"Detail: {todo.description}")
        if todo.estimated_minutes is not None:
            lines.append(f"Estimated time: {todo.estimated_minutes} minutes")
    if syllabus and any(
        syllabus.get(key) for key in ("grading_text", "schedule_text", "raw_text")
    ):
        lines += ["", "Syllabus of this subject (may be shortened):"]
        if syllabus.get("grading_text"):
            lines.append(
                "Grading policy: " + syllabus["grading_text"][:SYLLABUS_PART_CHARS]
            )
        if syllabus.get("schedule_text"):
            lines.append(
                "Class schedule: " + syllabus["schedule_text"][:SYLLABUS_PART_CHARS]
            )
        if syllabus.get("raw_text"):
            lines.append(syllabus["raw_text"][:SYLLABUS_CHARS])
    for item in history[-MAX_HISTORY:]:
        speaker = "Student" if item.role == "user" else "Tutor"
        lines += ["", f"{speaker}: {item.content[:2000]}"]
    lines += ["", f"Student: {question}"]
    return "\n".join(lines)


@router.post("/ask", response_model=TutorOut)
def ask_tutor(payload: TutorRequest) -> TutorOut:
    question = payload.question.strip()
    if payload.todo_id is None and not question:
        raise HTTPException(
            status_code=422,
            detail="Write a question, or open the tutor from a TODO.",
        )
    with get_connection() as conn:
        todo = _fetch_todo(conn, payload.todo_id) if payload.todo_id is not None else None
        settings = get_all_settings(conn)
        subject_name = (
            todo.subject_name if todo else (payload.subject_name or "").strip() or None
        )
        syllabus = get_syllabus_for_subject(conn, subject_name)
    if not question:
        # Opened from a TODO with no question: explain how to start,
        # considering the deadline (spec completion condition).
        question = (
            "I have not started this assignment yet. Considering the "
            "deadline, tell me what to do first and how to plan the rest."
        )
    prompt = build_tutor_prompt(
        todo, syllabus, settings, question, payload.history, payload.language
    )
    answer = ai.call_llm_purpose(conn, "tutor", prompt)
    return TutorOut(
        answer=answer.strip(),
        todo_id=payload.todo_id,
        used_syllabus=bool(
            syllabus
            and any(
                syllabus.get(key)
                for key in ("grading_text", "schedule_text", "raw_text")
            )
        ),
    )
