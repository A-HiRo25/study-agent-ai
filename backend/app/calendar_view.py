"""Calendar API (PR-5).

GET /calendar?month=YYYY-MM returns, for one month in Japan time:
- deadlines: assignments due in the month (all statuses)
- job_deadlines: job hunting deadlines in the month (PR-12)
- study_days: study minutes per day, from finished study logs

A study log counts on the day it started, even if it ends after
midnight. A running log (no ended_at and no minutes) is not counted
yet. Writes store Japan time, but reads still parse each time and
compare in Python, so a row in another format cannot fall into the
wrong month. The SQL range is widened by two days for that check.
"""

import re
from datetime import datetime, timedelta

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel

from app.clock import JAPAN_TIME, parse_iso
from app.db import get_connection
from app.todos import SELECT_TODO_SQL, TodoOut, _row_to_todo

router = APIRouter(prefix="/calendar", tags=["calendar"])

_MONTH_RE = re.compile(r"^(\d{4})-(\d{2})$")


class StudyDay(BaseModel):
    date: str  # YYYY-MM-DD in Japan time
    minutes: int
    sessions: int


class JobDeadline(BaseModel):
    id: int
    company_name: str
    stage: str
    title: str
    due_at: str
    status: str
    estimated_minutes: int | None = None


class CalendarOut(BaseModel):
    month: str
    start: str  # first day, YYYY-MM-DD
    end: str  # first day of next month (exclusive), YYYY-MM-DD
    deadlines: list[TodoOut]
    study_days: list[StudyDay]
    job_deadlines: list[JobDeadline] = []


def _month_range(month: str) -> tuple[datetime, datetime]:
    match = _MONTH_RE.match(month.strip())
    if not match:
        raise HTTPException(status_code=422, detail="month must be YYYY-MM.")
    year, mon = int(match.group(1)), int(match.group(2))
    if not 1 <= mon <= 12 or year < 1970 or (year == 9999 and mon == 12):
        raise HTTPException(status_code=422, detail="month is out of range.")
    start = datetime(year, mon, 1, tzinfo=JAPAN_TIME)
    if mon == 12:
        end = datetime(year + 1, 1, 1, tzinfo=JAPAN_TIME)
    else:
        end = datetime(year, mon + 1, 1, tzinfo=JAPAN_TIME)
    return start, end


def _log_minutes(started_at: str, ended_at, minutes) -> int | None:
    if minutes is not None:
        return max(0, int(minutes))
    if ended_at is None:
        return None  # still running
    try:
        seconds = (parse_iso(ended_at) - parse_iso(started_at)).total_seconds()
    except (ValueError, OverflowError):
        return None
    return max(0, round(seconds / 60))


@router.get("", response_model=CalendarOut)
def get_calendar(month: str = Query(...)) -> CalendarOut:
    start, end = _month_range(month)
    wide_start = (start - timedelta(days=2)).isoformat()
    wide_end = (end + timedelta(days=2)).isoformat()
    with get_connection() as conn:
        deadline_rows = conn.execute(
            f"{SELECT_TODO_SQL} WHERE a.due_at >= ? AND a.due_at < ?"
            " ORDER BY a.due_at ASC, a.id ASC",
            (wide_start, wide_end),
        ).fetchall()
        try:
            job_rows = conn.execute(
                "SELECT id, company_name, stage, title, due_at, status,"
                " estimated_minutes FROM job_applications"
                " WHERE due_at >= ? AND due_at < ? ORDER BY due_at ASC, id ASC",
                (wide_start, wide_end),
            ).fetchall()
        except Exception:
            job_rows = []
        log_rows = conn.execute(
            "SELECT started_at, ended_at, minutes FROM study_logs"
            " WHERE started_at >= ? AND started_at < ? ORDER BY started_at ASC",
            (wide_start, wide_end),
        ).fetchall()

    deadlines = []
    for row in deadline_rows:
        try:
            due = parse_iso(row[2])
        except (ValueError, OverflowError):
            continue
        if start <= due < end:
            deadlines.append(_row_to_todo(row))
    deadlines.sort(key=lambda item: (parse_iso(item.due_at), item.id))

    per_day: dict[str, StudyDay] = {}
    for started_at, ended_at, minutes in log_rows:
        log_minutes = _log_minutes(started_at, ended_at, minutes)
        if log_minutes is None:
            continue
        try:
            started = parse_iso(started_at)
        except (ValueError, OverflowError):
            continue
        if not start <= started < end:
            continue
        day = started.date().isoformat()
        entry = per_day.setdefault(day, StudyDay(date=day, minutes=0, sessions=0))
        entry.minutes += log_minutes
        entry.sessions += 1

    job_deadlines = []
    for row in job_rows:
        try:
            due = parse_iso(row[4])
        except (ValueError, OverflowError):
            continue
        if start <= due < end:
            job_deadlines.append(
                JobDeadline(
                    id=row[0],
                    company_name=row[1],
                    stage=row[2],
                    title=row[3],
                    due_at=row[4],
                    status=row[5],
                    estimated_minutes=row[6],
                )
            )
    job_deadlines.sort(key=lambda item: (parse_iso(item.due_at), item.id))

    return CalendarOut(
        month=f"{start.year:04d}-{start.month:02d}",
        start=start.date().isoformat(),
        end=end.date().isoformat(),
        deadlines=deadlines,
        study_days=[per_day[day] for day in sorted(per_day)],
        job_deadlines=job_deadlines,
    )
