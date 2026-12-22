"""Notification foundation (PR-8). No external sending here.

POST /notifications/run checks assignments and records notifications:
- step reminders: 7 / 3 / 1 days before and on the day
  (which steps are on comes from the notification_stages setting)
- submission check: overdue and not done, or waiting_check
- start reminder: not started and the deadline is close
- morning summary: once a day, today's and overdue deadlines

Done assignments get no notifications. If the check runs late, only
the current step is made, not all missed steps at once.

The same notification is never made twice: dedupe_key is unique and
inserts use INSERT OR IGNORE. The key includes the deadline, so if
the deadline moves, a new reminder can be made for the new date.

Notifications are shown in the app. Sending to external assistants
goes through integrations/webhooks.py, only for enabled connections.
"""

from datetime import datetime, time, timedelta
from typing import Optional

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel

from app import clock
from app.db import get_connection
from app.integrations.webhooks import matching_connections, send_to_connections
from app.settings import get_setting

router = APIRouter(prefix="/notifications", tags=["notifications"])

STAGE_KINDS = {
    7: "deadline_7d",
    3: "deadline_3d",
    1: "deadline_1d",
    0: "deadline_today",
}


class NotificationOut(BaseModel):
    id: int
    assignment_id: Optional[int] = None
    assignment_title: Optional[str] = None
    due_at: Optional[str] = None
    kind: str
    title: str
    body: str
    scheduled_at: str
    read_at: Optional[str] = None
    created_at: str


SELECT_SQL = """
    SELECT n.id, n.assignment_id, a.title, a.due_at, n.kind,
           n.title, n.body, n.scheduled_at, n.read_at, n.created_at
    FROM notifications n
    LEFT JOIN assignments a ON a.id = n.assignment_id
"""


def _row_to_notification(row) -> NotificationOut:
    return NotificationOut(
        id=row[0],
        assignment_id=row[1],
        assignment_title=row[2],
        due_at=row[3],
        kind=row[4],
        title=row[5] or "",
        body=row[6] or "",
        scheduled_at=row[7],
        read_at=row[8],
        created_at=row[9],
    )


def _insert(conn, assignment_id, kind, title, body, scheduled_at, dedupe_key, now):
    cursor = conn.execute(
        "INSERT OR IGNORE INTO notifications"
        " (assignment_id, kind, title, body, scheduled_at, sent_at, dedupe_key)"
        " VALUES (?, ?, ?, ?, ?, ?, ?)",
        (
            assignment_id,
            kind,
            title,
            body,
            scheduled_at.isoformat(),
            now.isoformat(),
            dedupe_key,
        ),
    )
    return cursor.rowcount > 0


def _at_9(day) -> datetime:
    return datetime.combine(day, time(9, 0), tzinfo=clock.JAPAN_TIME)


def generate_notifications(conn, now: datetime) -> list[dict]:
    """Create due notifications. Return the ones created this run."""
    raw_stages = get_setting(conn, "notification_stages") or []
    stages = [stage for stage in raw_stages if stage in STAGE_KINDS]
    rows = conn.execute(
        "SELECT id, title, due_at, status, estimated_minutes FROM assignments"
        " WHERE status != 'done' ORDER BY due_at ASC, id ASC"
    ).fetchall()

    created: list[dict] = []
    today_items = []
    overdue_items = []

    for assignment_id, title, due_at, status, estimated in rows:
        try:
            due = clock.parse_iso(due_at)
        except (ValueError, OverflowError, TypeError):
            continue
        days_left = (due.date() - now.date()).days
        if due < now:
            overdue_items.append(title)
        elif days_left == 0:
            today_items.append(title)

        # Step reminder: only the current step, not missed steps.
        if due > now and days_left >= 0 and stages:
            current_stage = min(
                (stage for stage in stages if stage >= days_left), default=None
            )
            if current_stage is not None:
                scheduled = _at_9(due.date() - timedelta(days=current_stage))
                if now >= scheduled:
                    kind = STAGE_KINDS[current_stage]
                    if _insert(
                        conn,
                        assignment_id,
                        kind,
                        f"Deadline reminder: {title}",
                        f"Due {due_at}.",
                        scheduled,
                        f"{kind}:{assignment_id}:{due.isoformat()}",
                        now,
                    ):
                        created.append(
                            {"kind": kind, "assignment_id": assignment_id,
                             "title": title, "due_at": due_at}
                        )

        # Submission check.
        if status == "waiting_check" or due < now:
            if _insert(
                conn,
                assignment_id,
                "submission_check",
                f"Did you submit it? {title}",
                f"Due {due_at}. Mark it done if you submitted it.",
                now,
                f"submission_check:{assignment_id}:{due.isoformat()}",
                now,
            ):
                created.append(
                    {"kind": "submission_check", "assignment_id": assignment_id,
                     "title": title, "due_at": due_at}
                )

        # Start reminder: not started and time is getting short.
        if status == "not_started" and due > now:
            limit = max(
                timedelta(hours=24),
                timedelta(minutes=2 * (estimated or 0)),
            )
            if due - now <= limit:
                if _insert(
                    conn,
                    assignment_id,
                    "start_reminder",
                    f"Start soon: {title}",
                    f"Due {due_at}. It is not started yet.",
                    now,
                    f"start_reminder:{assignment_id}:{due.isoformat()}",
                    now,
                ):
                    created.append(
                        {"kind": "start_reminder", "assignment_id": assignment_id,
                         "title": title, "due_at": due_at}
                    )

    # Morning summary, once a day, only when there is something to say.
    if today_items or overdue_items:
        parts = []
        if today_items:
            more = " and more" if len(today_items) > 5 else ""
            parts.append(
                f"{len(today_items)} due today: {', '.join(today_items[:5])}{more}"
            )
        if overdue_items:
            more = " and more" if len(overdue_items) > 5 else ""
            parts.append(
                f"{len(overdue_items)} overdue: {', '.join(overdue_items[:5])}{more}"
            )
        if _insert(
            conn,
            None,
            "morning_summary",
            "Today's deadlines",
            ". ".join(parts) + ".",
            now,
            f"morning_summary:{now.date().isoformat()}",
            now,
        ):
            created.append(
                {"kind": "morning_summary", "assignment_id": None,
                 "title": "Today's deadlines", "due_at": None}
            )
    return created


@router.post("/run")
def run_notifications() -> dict:
    now = clock.now_jst()
    with get_connection() as conn:
        created = generate_notifications(conn, now)
    # Webhooks go out after the database commit, and only to enabled
    # connections with the deadlines scope. Failures are ignored.
    if created:
        with get_connection() as conn:
            targets = {
                event: matching_connections(conn, event)
                for event in ("deadline_approaching", "submission_check")
            }
        for item in created:
            if item["kind"] == "morning_summary":
                continue
            event = (
                "submission_check"
                if item["kind"] == "submission_check"
                else "deadline_approaching"
            )
            send_to_connections(targets[event], event, item)
        # Web Push after commit. Payload has no personal data, and
        # unconfigured push is a quiet no-op.
        try:
            from app.push import send_push_for_notification

            with get_connection() as conn:
                send_push_for_notification(conn, {"count": len(created)})
        except Exception:
            pass
    return {"created": len(created), "notifications": created}


@router.get("", response_model=list[NotificationOut])
def list_notifications(
    unread_only: bool = Query(default=False),
    limit: int = Query(default=50, ge=1, le=200),
) -> list[NotificationOut]:
    sql = SELECT_SQL
    if unread_only:
        sql += " WHERE n.read_at IS NULL"
    sql += " ORDER BY n.id DESC LIMIT ?"
    with get_connection() as conn:
        rows = conn.execute(sql, (limit,)).fetchall()
    return [_row_to_notification(row) for row in rows]


@router.post("/read-all")
def mark_all_read() -> dict:
    now = clock.now_jst()
    with get_connection() as conn:
        cursor = conn.execute(
            "UPDATE notifications SET read_at = ? WHERE read_at IS NULL",
            (now.isoformat(),),
        )
    return {"updated": cursor.rowcount}


@router.post("/{notification_id}/read", response_model=NotificationOut)
def mark_read(notification_id: int) -> NotificationOut:
    now = clock.now_jst()
    with get_connection() as conn:
        cursor = conn.execute(
            "UPDATE notifications SET read_at = ?"
            " WHERE id = ? AND read_at IS NULL",
            (now.isoformat(), notification_id),
        )
        row = conn.execute(
            f"{SELECT_SQL} WHERE n.id = ?", (notification_id,)
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Notification not found.")
        _ = cursor
    return _row_to_notification(row)
