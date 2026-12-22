"""Overload warning API (PR-7).

GET /overload compares, for the next 7 days:
- needed: estimated minutes of unfinished assignments due in the
  window (overdue ones are included, they still need work), and
- available: available_minutes_per_day (a setting) times 7.

Assignments with no estimate count as 0 minutes and are reported in
missing_estimate_count, so the warning does not hide them.

The result has a "sources" list: assignments and job hunting
deadlines (PR-12) are summed the same way.
"""

import math
import sqlite3
from datetime import timedelta
from typing import Optional

from fastapi import APIRouter, Query
from pydantic import BaseModel

from app import clock
from app.db import get_connection
from app.settings import get_setting

router = APIRouter(prefix="/overload", tags=["overload"])


class OverloadSource(BaseModel):
    source: str
    minutes: int
    count: int
    missing_estimate_count: int


class OverloadItem(BaseModel):
    id: int
    title: str
    due_at: str
    status: str
    estimated_minutes: Optional[int] = None
    source: str = "assignments"


class OverloadOut(BaseModel):
    days: int
    available_minutes_per_day: int
    available_minutes: int
    needed_minutes: int
    shortage_minutes: int
    shortage_minutes_per_day: int
    is_overloaded: bool
    sources: list[OverloadSource]
    items: list[OverloadItem]


def _assignment_source(conn, now, end) -> tuple[OverloadSource, list[OverloadItem]]:
    rows = conn.execute(
        "SELECT id, title, due_at, status, estimated_minutes FROM assignments"
        " WHERE status != 'done' ORDER BY due_at ASC, id ASC"
    ).fetchall()
    items: list[OverloadItem] = []
    minutes = 0
    missing = 0
    invalid = 0
    for row in rows:
        try:
            due = clock.parse_iso(row[2])
        except (ValueError, OverflowError, TypeError):
            # A broken due date must not hide work: count it as an
            # item with no estimate instead of dropping it silently.
            invalid += 1
            missing += 1
            continue
        if due > end:
            continue  # overdue (due < now) is included on purpose
        items.append(
            OverloadItem(
                id=row[0],
                title=row[1],
                due_at=row[2],
                status=row[3],
                estimated_minutes=row[4],
            )
        )
        if row[4] is None:
            missing += 1
        else:
            minutes += max(0, int(row[4]))
    source = OverloadSource(
        source="assignments",
        minutes=minutes,
        count=len(items) + invalid,
        missing_estimate_count=missing,
    )
    return source, items


def _job_source(conn, now, end) -> tuple[OverloadSource, list[OverloadItem]]:
    """Job hunting deadlines (PR-12), summed like assignments."""
    try:
        rows = conn.execute(
            "SELECT id, company_name, title, due_at, status, estimated_minutes"
            " FROM job_applications WHERE status != 'done'"
            " ORDER BY due_at ASC, id ASC"
        ).fetchall()
    except sqlite3.OperationalError as exc:
        if "no such table" not in str(exc):
            raise
        # Table may not exist in a very old database before init_db.
        return (
            OverloadSource(
                source="job_hunting", minutes=0, count=0,
                missing_estimate_count=0,
            ),
            [],
        )
    items: list[OverloadItem] = []
    minutes = 0
    missing = 0
    invalid = 0
    for row in rows:
        try:
            due = clock.parse_iso(row[3])
        except (ValueError, OverflowError, TypeError):
            invalid += 1
            missing += 1
            continue
        if due > end:
            continue
        items.append(
            OverloadItem(
                id=row[0],
                title=f"{row[1]}: {row[2]}",
                due_at=row[3],
                status=row[4],
                estimated_minutes=row[5],
                source="job_hunting",
            )
        )
        if row[5] is None:
            missing += 1
        else:
            minutes += max(0, int(row[5]))
    source = OverloadSource(
        source="job_hunting",
        minutes=minutes,
        count=len(items) + invalid,
        missing_estimate_count=missing,
    )
    return source, items


COLLECTORS = [_assignment_source, _job_source]


@router.get("", response_model=OverloadOut)
def get_overload(
    days: int = Query(default=7, ge=1, le=31),
    available_minutes_per_day: Optional[int] = Query(default=None, ge=0, le=1440),
) -> OverloadOut:
    now = clock.now_jst()
    end = now + timedelta(days=days)
    with get_connection() as conn:
        if available_minutes_per_day is None:
            try:
                available_minutes_per_day = int(
                    get_setting(conn, "available_minutes_per_day")
                )
            except (TypeError, ValueError):
                available_minutes_per_day = 120
            available_minutes_per_day = max(
                0, min(1440, available_minutes_per_day)
            )
        sources: list[OverloadSource] = []
        items: list[OverloadItem] = []
        for collect in COLLECTORS:
            source, source_items = collect(conn, now, end)
            sources.append(source)
            items.extend(source_items)

    needed = sum(source.minutes for source in sources)
    available = available_minutes_per_day * days
    shortage = max(0, needed - available)
    items.sort(key=lambda item: (clock.parse_iso(item.due_at), item.source, item.id))
    return OverloadOut(
        days=days,
        available_minutes_per_day=available_minutes_per_day,
        available_minutes=available,
        needed_minutes=needed,
        shortage_minutes=shortage,
        shortage_minutes_per_day=math.ceil(shortage / days) if shortage else 0,
        is_overloaded=shortage > 0,
        sources=sources,
        items=items,
    )
