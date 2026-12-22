"""Calendar .ics export (PR-13).

One-way push to an outside calendar starts with a file the user can
download and import anywhere, for example Google Calendar. No OAuth
and no outside sending happen here. The design for a later real
one-way sync is in docs/calendar-sync.md.

UIDs are stable, so importing the same file twice does not make
duplicates in a calendar that honors UIDs, and re-importing it into
this app matches the same rows:

- An assignment that came from .ics import keeps its original UID,
  so re-import updates that same assignment.
- Other assignments use "assignment-{id}@study-agent-ai".
- Job hunting entries use "job-{id}@study-agent-ai".

Only the Python standard library is used.
"""

from datetime import timezone

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import Response

from app import clock
from app.db import get_connection

router = APIRouter(prefix="/exports", tags=["exports"])

_KINDS = ("todos", "jobs")


def _escape_text(value: str) -> str:
    """Escape a text value for .ics (RFC 5545 section 3.3.11)."""
    # Drop control characters that TEXT values must not contain.
    value = "".join(
        char for char in value if char in "\t\n\r" or ord(char) >= 0x20
        and ord(char) != 0x7F
    )
    return (
        value.replace("\\", "\\\\")
        .replace(";", "\\;")
        .replace(",", "\\,")
        .replace("\r\n", "\\n")
        .replace("\n", "\\n")
        .replace("\r", "\\n")
    )


def _fold_line(line: str) -> list[str]:
    """Fold one logical line to at most 75 octets per physical line.

    Continuation lines start with one space. Folding is done on the
    UTF-8 bytes but never inside a multi-byte character.
    """
    raw = line.encode("utf-8")
    if len(raw) <= 75:
        return [line]
    parts: list[str] = []
    limit = 75
    while raw:
        cut = min(limit, len(raw))
        # Back up while the byte after the cut is a UTF-8
        # continuation byte (10xxxxxx), so no character is split.
        while 0 < cut < len(raw) and raw[cut] & 0xC0 == 0x80:
            cut -= 1
        parts.append(raw[:cut].decode("utf-8"))
        raw = raw[cut:]
        limit = 74  # continuation lines spend one octet on the space
    return [parts[0]] + [f" {part}" for part in parts[1:]]


def _safe_uid(value: str) -> bool:
    """A UID from an imported file is untrusted. Reuse it only when it
    cannot break .ics line framing (no CR, LF, or control chars)."""
    return bool(value) and value == value.strip() and all(
        ord(char) >= 0x20 and ord(char) != 0x7F for char in value
    )


def _utc_stamp(value: str) -> str:
    """ISO 8601 string -> .ics UTC date-time, e.g. 20270120T145900Z."""
    moment = clock.parse_iso(value).astimezone(timezone.utc)
    return moment.strftime("%Y%m%dT%H%M%SZ")


def _event_lines(uid: str, summary: str, due_at: str, stamp: str,
                 description: str = "", category: str = "",
                 status: str = "") -> list[str]:
    lines = [
        "BEGIN:VEVENT",
        f"UID:{uid}",
        f"DTSTAMP:{stamp}",
        # A deadline is one moment. No DTEND: RFC 5545 says such an
        # event ends at DTSTART, and DTEND must be later than DTSTART.
        # The importer then reads DTSTART as the deadline.
        f"DTSTART:{_utc_stamp(due_at)}",
        f"SUMMARY:{_escape_text(summary)}",
    ]
    if description:
        lines.append(f"DESCRIPTION:{_escape_text(description)}")
    if category:
        lines.append(f"CATEGORIES:{_escape_text(category)}")
    if status:
        # Custom property: the status is not lost, but no standard
        # STATUS value is faked (COMPLETED is not valid for VEVENT).
        lines.append(f"X-STUDY-AGENT-STATUS:{_escape_text(status)}")
    lines.append("END:VEVENT")
    return lines


def build_ics(conn, kinds: set[str], include_done: bool) -> str:
    stamp = clock.now_jst().astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//study-agent-ai//deadlines//EN",
        "CALSCALE:GREGORIAN",
        "X-WR-CALNAME:study-agent-ai deadlines",
    ]
    seen_uids: set[str] = set()

    def unique(uid: str) -> str:
        # An imported UID could collide with a generated one. Keep
        # the first, suffix later ones in a stable order.
        if uid not in seen_uids:
            seen_uids.add(uid)
            return uid
        count = 2
        while f"{uid}-dup{count}" in seen_uids:
            count += 1
        result = f"{uid}-dup{count}"
        seen_uids.add(result)
        return result

    if "todos" in kinds:
        rows = conn.execute(
            "SELECT a.id, a.title, a.due_at, a.status, a.description,"
            " a.source, a.external_id, s.name AS subject_name"
            " FROM assignments a"
            " LEFT JOIN subjects s ON s.id = a.subject_id"
            " ORDER BY a.due_at ASC, a.id ASC"
        ).fetchall()
        for row in rows:
            if row["status"] == "done" and not include_done:
                continue
            try:
                _utc_stamp(row["due_at"])
            except (ValueError, OverflowError, TypeError):
                continue  # one broken row must not break the export
            if (
                row["source"] == "ics"
                and row["external_id"]
                and _safe_uid(row["external_id"])
            ):
                uid = row["external_id"]
            else:
                uid = f"assignment-{row['id']}@study-agent-ai"
            uid = unique(uid)
            lines += _event_lines(
                uid,
                row["title"],
                row["due_at"],
                stamp,
                description=row["description"] or "",
                category=row["subject_name"] or "",
                status=row["status"],
            )
    if "jobs" in kinds:
        rows = conn.execute(
            "SELECT id, company_name, title, due_at, status, note"
            " FROM job_applications ORDER BY due_at ASC, id ASC"
        ).fetchall()
        for row in rows:
            if row["status"] == "done" and not include_done:
                continue
            try:
                _utc_stamp(row["due_at"])
            except (ValueError, OverflowError, TypeError):
                continue
            description = row["note"] or ""
            lines += _event_lines(
                unique(f"job-{row['id']}@study-agent-ai"),
                f"{row['company_name']}: {row['title']}",
                row["due_at"],
                stamp,
                description=description,
                status=row["status"],
            )
    lines.append("END:VCALENDAR")
    physical: list[str] = []
    for line in lines:
        physical += _fold_line(line)
    return "\r\n".join(physical) + "\r\n"


@router.get("/calendar.ics")
def export_calendar(
    include: str = Query(default="todos,jobs"),
    include_done: bool = Query(default=False),
) -> Response:
    kinds = {part.strip() for part in include.split(",") if part.strip()}
    if not kinds or not kinds <= set(_KINDS):
        raise HTTPException(
            status_code=422,
            detail="include must list todos and/or jobs, comma separated.",
        )
    with get_connection() as conn:
        text = build_ics(conn, kinds, include_done)
    return Response(
        content=text,
        media_type="text/calendar; charset=utf-8",
        headers={
            "Content-Disposition": 'attachment; filename="study-agent-ai.ics"'
        },
    )
