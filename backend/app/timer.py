"""Study timer API (PR-6).

The running state lives in study_logs on the server: a row with
ended_at NULL is the running timer. Reloading the page just reads
GET /timer/current again, so the timer comes back. Only one timer
can run at a time. A partial unique index in the database also
guards this, so two start requests at the same time cannot both win.

Stopping saves minutes as round(seconds / 60). A very short session
can save 0 minutes, but the record is still kept.
"""

import sqlite3
from typing import Optional

from fastapi import APIRouter, HTTPException, Query, status
from pydantic import BaseModel, field_validator

from app import clock
from app.db import get_connection
from app.todos import _clean_subject_name, _get_or_create_subject_id

router = APIRouter(prefix="/timer", tags=["timer"])

SELECT_LOG_SQL = """
    SELECT
        l.id, l.assignment_id, a.title, s.name,
        l.started_at, l.ended_at, l.minutes
    FROM study_logs l
    LEFT JOIN assignments a ON a.id = l.assignment_id
    LEFT JOIN subjects s ON s.id = l.subject_id
"""


class TimerStart(BaseModel):
    assignment_id: Optional[int] = None
    subject_name: Optional[str] = None

    @field_validator("subject_name")
    @classmethod
    def validate_subject_name(cls, value: Optional[str]) -> Optional[str]:
        return _clean_subject_name(value)


class TimerOut(BaseModel):
    running: bool
    id: Optional[int] = None
    assignment_id: Optional[int] = None
    assignment_title: Optional[str] = None
    subject_name: Optional[str] = None
    started_at: Optional[str] = None
    ended_at: Optional[str] = None
    minutes: Optional[int] = None
    elapsed_seconds: int = 0


def _row_to_timer(row, now) -> TimerOut:
    if row[5] is None:  # running
        elapsed = max(0, int((now - clock.parse_iso(row[4])).total_seconds()))
    else:
        elapsed = max(
            0,
            int((clock.parse_iso(row[5]) - clock.parse_iso(row[4])).total_seconds()),
        )
    return TimerOut(
        running=row[5] is None,
        id=row[0],
        assignment_id=row[1],
        assignment_title=row[2],
        subject_name=row[3],
        started_at=row[4],
        ended_at=row[5],
        minutes=row[6],
        elapsed_seconds=elapsed,
    )


def _fetch_running(conn):
    return conn.execute(
        f"{SELECT_LOG_SQL} WHERE l.ended_at IS NULL ORDER BY l.id ASC LIMIT 1"
    ).fetchone()


@router.get("/current", response_model=TimerOut)
def current_timer() -> TimerOut:
    now = clock.now_jst()
    with get_connection() as conn:
        row = _fetch_running(conn)
    if row is None:
        return TimerOut(running=False)
    return _row_to_timer(row, now)


@router.post("/start", response_model=TimerOut, status_code=status.HTTP_201_CREATED)
def start_timer(payload: TimerStart) -> TimerOut:
    now = clock.now_jst()
    with get_connection() as conn:
        if _fetch_running(conn) is not None:
            raise HTTPException(status_code=409, detail="A timer is already running.")

        subject_id = None
        if payload.assignment_id is not None:
            assignment = conn.execute(
                "SELECT subject_id FROM assignments WHERE id = ?",
                (payload.assignment_id,),
            ).fetchone()
            if assignment is None:
                raise HTTPException(status_code=404, detail="TODO not found.")
            subject_id = assignment[0]
        # The assignment's subject wins. A typed subject is used only
        # when there is no assignment, or it has no subject yet.
        if payload.subject_name and subject_id is None:
            subject_id = _get_or_create_subject_id(conn, payload.subject_name)

        try:
            cursor = conn.execute(
                "INSERT INTO study_logs (subject_id, assignment_id, started_at)"
                " VALUES (?, ?, ?)",
                (subject_id, payload.assignment_id, now.isoformat()),
            )
        except sqlite3.IntegrityError as exc:
            # Partial unique index: another start won the race.
            raise HTTPException(
                status_code=409, detail="A timer is already running."
            ) from exc
        except sqlite3.OperationalError as exc:
            if "locked" in str(exc).lower():
                raise HTTPException(
                    status_code=409, detail="A timer is already running."
                ) from exc
            raise
        row = conn.execute(
            f"{SELECT_LOG_SQL} WHERE l.id = ?", (cursor.lastrowid,)
        ).fetchone()
    return _row_to_timer(row, now)


@router.post("/stop", response_model=TimerOut)
def stop_timer() -> TimerOut:
    now = clock.now_jst()
    with get_connection() as conn:
        row = _fetch_running(conn)
        if row is None:
            raise HTTPException(status_code=409, detail="No timer is running.")
        seconds = max(0, (now - clock.parse_iso(row[4])).total_seconds())
        minutes = round(seconds / 60)
        # The ended_at IS NULL check makes a double stop save only once:
        # the second stop finds no running row above.
        cursor = conn.execute(
            "UPDATE study_logs SET ended_at = ?, minutes = ?"
            " WHERE id = ? AND ended_at IS NULL",
            (now.isoformat(), minutes, row[0]),
        )
        if cursor.rowcount == 0:
            # Another stop request finished it first.
            raise HTTPException(status_code=409, detail="No timer is running.")
        finished = conn.execute(
            f"{SELECT_LOG_SQL} WHERE l.id = ?", (row[0],)
        ).fetchone()
    return _row_to_timer(finished, now)


@router.get("/logs", response_model=list[TimerOut])
def list_logs(limit: int = Query(default=20, ge=1, le=100)) -> list[TimerOut]:
    now = clock.now_jst()
    with get_connection() as conn:
        rows = conn.execute(
            f"{SELECT_LOG_SQL} WHERE l.ended_at IS NOT NULL"
            " ORDER BY l.started_at DESC, l.id DESC LIMIT ?",
            (limit,),
        ).fetchall()
    return [_row_to_timer(row, now) for row in rows]
