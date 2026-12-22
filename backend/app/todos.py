from datetime import datetime
from zoneinfo import ZoneInfo

JAPAN_TIME = ZoneInfo("Asia/Tokyo")
from typing import Literal, Optional

from fastapi import APIRouter, HTTPException, Query, Response, status
from pydantic import BaseModel, Field, field_validator

from app.db import get_connection

TodoStatus = Literal["not_started", "working", "waiting_check", "done"]

router = APIRouter(prefix="/todos", tags=["todos"])

SELECT_TODO_SQL = """
    SELECT
        a.id,
        a.title,
        a.due_at,
        a.status,
        s.name AS subject_name,
        a.estimated_minutes,
        a.source,
        a.created_at,
        a.updated_at,
        a.description,
        a.parent_assignment_id
    FROM assignments a
    LEFT JOIN subjects s ON s.id = a.subject_id
"""


def _clean_title(value: str) -> str:
    cleaned = value.strip()
    if not cleaned:
        raise ValueError("title must not be empty")
    return cleaned


def _clean_due_at(value: str) -> str:
    cleaned = value.strip()
    if not cleaned:
        raise ValueError("due_at must not be empty")
    # Convert trailing Z so Python versions before 3.11 can parse it too.
    parse_target = f"{cleaned[:-1]}+00:00" if cleaned.endswith(("Z", "z")) else cleaned
    try:
        parsed = datetime.fromisoformat(parse_target)
    except ValueError as exc:
        raise ValueError("due_at must be a valid ISO 8601 string") from exc
    # Normalize to Japan time, the same format .ics import stores, so
    # deadline sorting and re-import comparison work across sources.
    # A naive value is treated as Japan time.
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=JAPAN_TIME)
    try:
        return parsed.astimezone(JAPAN_TIME).isoformat()
    except OverflowError as exc:
        raise ValueError("due_at is out of range") from exc


def _clean_subject_name(value: Optional[str]) -> Optional[str]:
    if value is None:
        return None
    cleaned = value.strip()
    return cleaned or None


class TodoCreate(BaseModel):
    title: str
    due_at: str
    subject_name: Optional[str] = None
    estimated_minutes: Optional[int] = Field(default=None, ge=0, le=1_000_000)
    description: Optional[str] = Field(default=None, max_length=5000)
    status: TodoStatus = "not_started"

    @field_validator("title")
    @classmethod
    def validate_title(cls, value: str) -> str:
        return _clean_title(value)

    @field_validator("due_at")
    @classmethod
    def validate_due_at(cls, value: str) -> str:
        return _clean_due_at(value)

    @field_validator("subject_name")
    @classmethod
    def validate_subject_name(cls, value: Optional[str]) -> Optional[str]:
        return _clean_subject_name(value)


class TodoUpdate(BaseModel):
    title: Optional[str] = None
    due_at: Optional[str] = None
    status: Optional[TodoStatus] = None
    subject_name: Optional[str] = None
    estimated_minutes: Optional[int] = Field(default=None, ge=0, le=1_000_000)
    description: Optional[str] = Field(default=None, max_length=5000)

    @field_validator("title")
    @classmethod
    def validate_title(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        return _clean_title(value)

    @field_validator("due_at")
    @classmethod
    def validate_due_at(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        return _clean_due_at(value)

    @field_validator("subject_name")
    @classmethod
    def validate_subject_name(cls, value: Optional[str]) -> Optional[str]:
        return _clean_subject_name(value)


class TodoOut(BaseModel):
    id: int
    title: str
    due_at: str
    status: TodoStatus
    subject_name: Optional[str] = None
    estimated_minutes: Optional[int] = None
    source: str
    created_at: str
    updated_at: str
    description: Optional[str] = None
    parent_assignment_id: Optional[int] = None


def _row_to_todo(row) -> TodoOut:
    # Read by index so this works whether row_factory is tuple or sqlite3.Row.
    return TodoOut(
        id=row[0],
        title=row[1],
        due_at=row[2],
        status=row[3],
        subject_name=row[4],
        estimated_minutes=row[5],
        source=row[6],
        created_at=row[7],
        updated_at=row[8],
        description=row[9] if len(row) > 9 else None,
        parent_assignment_id=row[10] if len(row) > 10 else None,
    )


def _get_or_create_subject_id(conn, subject_name: Optional[str]) -> Optional[int]:
    if not subject_name:
        return None
    conn.execute("INSERT OR IGNORE INTO subjects (name) VALUES (?)", (subject_name,))
    row = conn.execute(
        "SELECT id FROM subjects WHERE name = ?", (subject_name,)
    ).fetchone()
    return row[0]


def _fetch_todo(conn, todo_id: int) -> TodoOut:
    row = conn.execute(
        f"{SELECT_TODO_SQL} WHERE a.id = ?",
        (todo_id,),
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="TODO not found.")
    return _row_to_todo(row)


@router.get("", response_model=list[TodoOut])
def list_todos(
    todo_status: Optional[TodoStatus] = Query(default=None, alias="status"),
) -> list[TodoOut]:
    with get_connection() as conn:
        if todo_status is not None:
            rows = conn.execute(
                f"{SELECT_TODO_SQL} WHERE a.status = ? ORDER BY a.due_at ASC, a.id ASC",
                (todo_status,),
            ).fetchall()
        else:
            rows = conn.execute(
                f"{SELECT_TODO_SQL} ORDER BY a.due_at ASC, a.id ASC"
            ).fetchall()
    return [_row_to_todo(row) for row in rows]


@router.post("", response_model=TodoOut, status_code=status.HTTP_201_CREATED)
def create_todo(payload: TodoCreate) -> TodoOut:
    with get_connection() as conn:
        subject_id = _get_or_create_subject_id(conn, payload.subject_name)
        cursor = conn.execute(
            """
            INSERT INTO assignments (
                subject_id, title, due_at, status, estimated_minutes,
                description, source
            )
            VALUES (?, ?, ?, ?, ?, ?, 'manual')
            """,
            (
                subject_id,
                payload.title,
                payload.due_at,
                payload.status,
                payload.estimated_minutes,
                (payload.description or "").strip() or None,
            ),
        )
        return _fetch_todo(conn, cursor.lastrowid)


@router.get("/{todo_id}", response_model=TodoOut)
def get_todo(todo_id: int) -> TodoOut:
    with get_connection() as conn:
        return _fetch_todo(conn, todo_id)


@router.put("/{todo_id}", response_model=TodoOut)
def update_todo(todo_id: int, payload: TodoUpdate) -> TodoOut:
    fields = payload.model_fields_set

    # Reject explicit null for required columns.
    for required_field in ("title", "due_at", "status"):
        if required_field in fields and getattr(payload, required_field) is None:
            raise HTTPException(
                status_code=422,
                detail=f"{required_field} cannot be null.",
            )

    with get_connection() as conn:
        exists = conn.execute(
            "SELECT 1 FROM assignments WHERE id = ?",
            (todo_id,),
        ).fetchone()
        if exists is None:
            raise HTTPException(status_code=404, detail="TODO not found.")

        updates: list[str] = []
        params: list[object] = []

        if "title" in fields:
            updates.append("title = ?")
            params.append(payload.title)
        if "due_at" in fields:
            updates.append("due_at = ?")
            params.append(payload.due_at)
        if "status" in fields:
            updates.append("status = ?")
            params.append(payload.status)
        if "subject_name" in fields:
            subject_id = _get_or_create_subject_id(conn, payload.subject_name)
            updates.append("subject_id = ?")
            params.append(subject_id)
        if "estimated_minutes" in fields:
            updates.append("estimated_minutes = ?")
            params.append(payload.estimated_minutes)
        if "description" in fields:
            updates.append("description = ?")
            params.append((payload.description or "").strip() or None)

        if updates:
            updates.append("updated_at = datetime('now')")
            params.append(todo_id)
            conn.execute(
                f"UPDATE assignments SET {', '.join(updates)} WHERE id = ?",
                params,
            )

        return _fetch_todo(conn, todo_id)


@router.delete("/{todo_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_todo(todo_id: int) -> Response:
    with get_connection() as conn:
        cursor = conn.execute("DELETE FROM assignments WHERE id = ?", (todo_id,))
        if cursor.rowcount == 0:
            raise HTTPException(status_code=404, detail="TODO not found.")
    return Response(status_code=status.HTTP_204_NO_CONTENT)
