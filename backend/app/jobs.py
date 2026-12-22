"""Job hunting management (PR-12).

Company, selection stage, and deadline are registered here. Job
deadlines appear in the same calendar as assignments and are summed
into the overload warning as their own source, so study and job
hunting load are seen together.
"""

from typing import Literal, Optional

from fastapi import APIRouter, HTTPException, Response, status
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.db import get_connection
from app.todos import TodoStatus, _clean_due_at, _clean_title

router = APIRouter(prefix="/jobs", tags=["jobs"])

JobStage = Literal[
    "entry", "screening", "test", "interview", "final_interview", "offer", "other"
]


class JobIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    company_name: str = Field(max_length=200)
    stage: JobStage = "entry"
    title: str = Field(max_length=200)
    due_at: str
    status: TodoStatus = "not_started"
    estimated_minutes: Optional[int] = Field(default=None, ge=0, le=1_000_000)
    note: str = Field(default="", max_length=2000)

    @field_validator("company_name", "title")
    @classmethod
    def validate_text(cls, value: str) -> str:
        return _clean_title(value)

    @field_validator("due_at")
    @classmethod
    def validate_due_at(cls, value: str) -> str:
        return _clean_due_at(value)


class JobOut(BaseModel):
    id: int
    company_name: str
    stage: JobStage
    title: str
    due_at: str
    status: TodoStatus
    estimated_minutes: Optional[int] = None
    note: str = ""
    created_at: str
    updated_at: str


_SELECT = """
    SELECT id, company_name, stage, title, due_at, status,
           estimated_minutes, note, created_at, updated_at
    FROM job_applications
"""


def _row_to_job(row) -> JobOut:
    return JobOut(
        id=row[0],
        company_name=row[1],
        stage=row[2],
        title=row[3],
        due_at=row[4],
        status=row[5],
        estimated_minutes=row[6],
        note=row[7] or "",
        created_at=row[8],
        updated_at=row[9],
    )


def _fetch(conn, job_id: int) -> JobOut:
    row = conn.execute(f"{_SELECT} WHERE id = ?", (job_id,)).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Job entry not found.")
    return _row_to_job(row)


@router.get("", response_model=list[JobOut])
def list_jobs() -> list[JobOut]:
    with get_connection() as conn:
        rows = conn.execute(
            f"{_SELECT} ORDER BY due_at ASC, id ASC"
        ).fetchall()
    return [_row_to_job(row) for row in rows]


@router.post("", response_model=JobOut, status_code=status.HTTP_201_CREATED)
def create_job(payload: JobIn) -> JobOut:
    with get_connection() as conn:
        cursor = conn.execute(
            "INSERT INTO job_applications"
            " (company_name, stage, title, due_at, status, estimated_minutes, note)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                payload.company_name,
                payload.stage,
                payload.title,
                payload.due_at,
                payload.status,
                payload.estimated_minutes,
                payload.note.strip(),
            ),
        )
        return _fetch(conn, cursor.lastrowid)


@router.put("/{job_id}", response_model=JobOut)
def update_job(job_id: int, payload: JobIn) -> JobOut:
    with get_connection() as conn:
        _fetch(conn, job_id)
        conn.execute(
            "UPDATE job_applications SET company_name = ?, stage = ?, title = ?,"
            " due_at = ?, status = ?, estimated_minutes = ?, note = ?,"
            " updated_at = datetime('now') WHERE id = ?",
            (
                payload.company_name,
                payload.stage,
                payload.title,
                payload.due_at,
                payload.status,
                payload.estimated_minutes,
                payload.note.strip(),
                job_id,
            ),
        )
        return _fetch(conn, job_id)


@router.delete("/{job_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_job(job_id: int) -> Response:
    with get_connection() as conn:
        cursor = conn.execute("DELETE FROM job_applications WHERE id = ?", (job_id,))
        if cursor.rowcount == 0:
            raise HTTPException(status_code=404, detail="Job entry not found.")
    return Response(status_code=status.HTTP_204_NO_CONTENT)
