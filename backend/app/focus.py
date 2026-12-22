"""Forced study mode (PR-15).

The app keeps the session state and the unlock rule:

- A session has a planned length. Only one session is active.
- It can be completed only when both are true: the planned time
  has passed, and a progress proof (what was done) is recorded.
- Giving up early is possible, but a reason must be recorded.
  A web app cannot truly lock the phone, so pretending there is
  no exit would only trap the state, not the user.

PIN keeping and restricting other apps are outside the app. They
are an optional external assistant connection (see
app/integrations/focus_lock.py), off by default. When no enabled
connection has the focus_mode scope, nothing is sent out.
"""

import math
import sqlite3
from datetime import timedelta
from typing import Optional

from fastapi import APIRouter, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app import clock
from app.db import get_connection
from app.integrations.focus_lock import (
    focus_targets,
    send_focus_event,
    session_payload,
)

router = APIRouter(prefix="/focus", tags=["focus"])

_SELECT = """
    SELECT f.*, a.title AS assignment_title
    FROM focus_sessions f
    LEFT JOIN assignments a ON a.id = f.assignment_id
"""


class FocusStart(BaseModel):
    model_config = ConfigDict(extra="forbid")

    planned_minutes: int = Field(ge=1, le=480)
    assignment_id: Optional[int] = None


class ProofIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    proof_text: str = Field(min_length=1, max_length=2000)

    @field_validator("proof_text")
    @classmethod
    def validate_proof(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("proof_text must not be empty")
        return cleaned


class AbandonIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str = Field(min_length=1, max_length=2000)

    @field_validator("reason")
    @classmethod
    def validate_reason(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("reason must not be empty")
        return cleaned


def _unlock_reasons(row, now) -> list[str]:
    """Why the session cannot be completed yet. Empty means it can."""
    reasons = []
    if now < clock.parse_iso(row["ends_at"]):
        reasons.append("time_not_passed")
    if not (row["proof_text"] or "").strip():
        reasons.append("proof_missing")
    return reasons


def _row_to_session(row, now) -> dict:
    reasons = _unlock_reasons(row, now) if row["status"] == "active" else []
    return {
        "id": row["id"],
        "assignment_id": row["assignment_id"],
        "assignment_title": row["assignment_title"],
        "planned_minutes": row["planned_minutes"],
        "started_at": row["started_at"],
        "ends_at": row["ends_at"],
        "status": row["status"],
        "proof_text": row["proof_text"],
        "proof_at": row["proof_at"],
        "abandon_reason": row["abandon_reason"],
        "external_locked": (
            None if row["external_locked"] is None else bool(row["external_locked"])
        ),
        "external_lock_updated_at": row["external_lock_updated_at"],
        "finished_at": row["finished_at"],
        "remaining_seconds": max(
            0, math.ceil((clock.parse_iso(row["ends_at"]) - now).total_seconds())
        )
        if row["status"] == "active"
        else 0,
        "can_complete": row["status"] == "active" and not reasons,
        "unlock_reasons": reasons,
    }


def _fetch_active(conn):
    return conn.execute(
        f"{_SELECT} WHERE f.status = 'active' ORDER BY f.id ASC LIMIT 1"
    ).fetchone()


def _fetch(conn, session_id: int):
    return conn.execute(f"{_SELECT} WHERE f.id = ?", (session_id,)).fetchone()


@router.get("/current")
def current_focus() -> dict:
    now = clock.now_jst()
    with get_connection() as conn:
        row = _fetch_active(conn)
    if row is None:
        return {"active": False, "session": None}
    return {"active": True, "session": _row_to_session(row, now)}


@router.post("/start", status_code=status.HTTP_201_CREATED)
def start_focus(payload: FocusStart) -> dict:
    now = clock.now_jst()
    ends_at = now + timedelta(minutes=payload.planned_minutes)
    with get_connection() as conn:
        if _fetch_active(conn) is not None:
            raise HTTPException(
                status_code=409, detail="A focus session is already active."
            )
        if payload.assignment_id is not None:
            found = conn.execute(
                "SELECT id FROM assignments WHERE id = ?",
                (payload.assignment_id,),
            ).fetchone()
            if found is None:
                raise HTTPException(status_code=404, detail="TODO not found.")
        try:
            cursor = conn.execute(
                "INSERT INTO focus_sessions"
                " (assignment_id, planned_minutes, started_at, ends_at)"
                " VALUES (?, ?, ?, ?)",
                (
                    payload.assignment_id,
                    payload.planned_minutes,
                    now.isoformat(),
                    ends_at.isoformat(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            if "foreign key" in str(exc).lower():
                raise HTTPException(
                    status_code=404, detail="TODO not found."
                ) from exc
            raise HTTPException(
                status_code=409, detail="A focus session is already active."
            ) from exc
        row = _fetch(conn, cursor.lastrowid)
        targets = focus_targets(conn, "focus_started")
        event_payload = {**session_payload(row), "event_at": now.isoformat()}
        result = _row_to_session(row, now)
    send_focus_event(targets, "focus_started", event_payload)
    return result


@router.post("/proof")
def record_proof(payload: ProofIn) -> dict:
    now = clock.now_jst()
    with get_connection() as conn:
        row = _fetch_active(conn)
        if row is None:
            raise HTTPException(status_code=409, detail="No focus session is active.")
        cursor = conn.execute(
            "UPDATE focus_sessions SET proof_text = ?, proof_at = ?"
            " WHERE id = ? AND status = 'active'",
            (payload.proof_text, now.isoformat(), row["id"]),
        )
        if cursor.rowcount == 0:
            raise HTTPException(status_code=409, detail="No focus session is active.")
        return _row_to_session(_fetch(conn, row["id"]), now)


def _finish(new_status: str, event: str, reason: Optional[str] = None) -> dict:
    now = clock.now_jst()
    with get_connection() as conn:
        row = _fetch_active(conn)
        if row is None:
            raise HTTPException(status_code=409, detail="No focus session is active.")
        if new_status == "completed":
            reasons = _unlock_reasons(row, now)
            if reasons:
                raise HTTPException(
                    status_code=409,
                    detail={
                        "message": "Unlock conditions are not met yet.",
                        "reasons": reasons,
                    },
                )
        cursor = conn.execute(
            "UPDATE focus_sessions SET status = ?, abandon_reason = ?,"
            " finished_at = ? WHERE id = ? AND status = 'active'",
            (new_status, reason, now.isoformat(), row["id"]),
        )
        if cursor.rowcount == 0:
            raise HTTPException(status_code=409, detail="No focus session is active.")
        finished = _fetch(conn, row["id"])
        targets = focus_targets(conn, event)
        event_payload = {**session_payload(finished), "event_at": now.isoformat()}
        result = _row_to_session(finished, now)
    send_focus_event(targets, event, event_payload)
    return result


@router.post("/complete")
def complete_focus() -> dict:
    return _finish("completed", "focus_completed")


@router.post("/abandon")
def abandon_focus(payload: AbandonIn) -> dict:
    return _finish("abandoned", "focus_abandoned", reason=payload.reason)


@router.get("/history")
def focus_history(limit: int = Query(default=20, ge=1, le=100)) -> list[dict]:
    now = clock.now_jst()
    with get_connection() as conn:
        rows = conn.execute(
            f"{_SELECT} WHERE f.status != 'active'"
            " ORDER BY f.id DESC LIMIT ?",
            (limit,),
        ).fetchall()
    return [_row_to_session(row, now) for row in rows]
