"""Share card data (PR-14).

The card image is drawn in the browser with Canvas, and this
endpoint only returns the numbers. Reasons:

- Pillow is not a dependency of this app, and adding it only for
  one image is heavy. The standard library has no text drawing.
- Canvas uses the fonts already on the device, so Japanese subject
  names render correctly. A hand-made bitmap font could not.
- The image is made on the device. Nothing is sent out to make it.

No personal information is included: no name, no profile, no
assignment titles. Subject names are included because the user can
choose to show or hide them on the share page.
"""

from datetime import timedelta

from fastapi import APIRouter

from app import clock
from app.db import get_connection

router = APIRouter(prefix="/share-card", tags=["share-card"])


def build_stats(conn) -> dict:
    today = clock.now_jst().date()
    rows = conn.execute(
        "SELECT l.started_at, l.minutes, s.name AS subject_name"
        " FROM study_logs l"
        " LEFT JOIN subjects s ON s.id = l.subject_id"
        " WHERE l.ended_at IS NOT NULL"
    ).fetchall()

    minutes_by_day: dict = {}
    today_subjects: dict = {}
    today_sessions = 0
    total_minutes = 0
    for row in rows:
        try:
            # parse_iso returns Japan time, so the day matches today.
            day = clock.parse_iso(row["started_at"]).date()
        except (ValueError, OverflowError, TypeError):
            continue  # a broken old row must not break the card
        if day > today:
            continue  # future-dated row: ignore everywhere
        try:
            minutes = max(0, int(row["minutes"] or 0))
        except (TypeError, ValueError):
            minutes = 0
        minutes_by_day[day] = minutes_by_day.get(day, 0) + minutes
        total_minutes += minutes
        if day == today and minutes > 0:
            # A 0-minute record is kept in the log, but it is not a
            # study session for the card.
            today_sessions += 1
            name = (row["subject_name"] or "").strip() or None
            today_subjects[name] = today_subjects.get(name, 0) + minutes

    # Streak: consecutive days with study, ending today. If today has
    # no study yet, the streak through yesterday still counts, so the
    # card does not punish the user in the morning.
    streak = 0
    day = today
    if minutes_by_day.get(day, 0) <= 0:
        day = today - timedelta(days=1)
    while minutes_by_day.get(day, 0) > 0:
        streak += 1
        day -= timedelta(days=1)

    week_minutes = sum(
        minutes_by_day.get(today - timedelta(days=offset), 0)
        for offset in range(7)
    )
    subjects = [
        {"name": name, "minutes": minutes}
        for name, minutes in sorted(
            today_subjects.items(), key=lambda item: (-item[1], item[0] or "")
        )[:3]
    ]
    return {
        "date": today.isoformat(),
        "today_minutes": minutes_by_day.get(today, 0),
        "today_sessions": today_sessions,
        "subjects_today": subjects,
        "streak_days": streak,
        "week_minutes": week_minutes,
        "total_minutes": total_minutes,
    }


@router.get("/stats")
def share_card_stats() -> dict:
    with get_connection() as conn:
        return build_stats(conn)
