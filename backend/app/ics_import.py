"""Import deadlines from a generic .ics calendar feed.

This is not Canvas-only. Any LMS or calendar that exports .ics should
work, for example Canvas, Moodle, or manaba. Only the Python standard
library is used. The parser handles the parts of RFC 5545 that feeds
use in practice: folded lines, escaped text, UTC times, TZID times,
floating times, and all-day DATE values. Both VEVENT and VTODO are
read. The deadline is DUE first, then DTEND, then DTSTART.

Subject name is guessed from the title when it has a clear mark, for
example "Homework 1 [CIS 1068]" (Canvas style) or a Japanese bracket
style. If there is no mark, the CATEGORIES property is used. If there
is neither, the assignment simply has no subject.

Recurring events (RRULE) are skipped for now. Assignment deadlines are
single events, and importing only the first occurrence of a recurring
event would make a wrong TODO.
"""

import hashlib
import re
import sqlite3
from dataclasses import dataclass
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

JAPAN_TIME = ZoneInfo("Asia/Tokyo")
SOURCE = "ics"

# Subject marks in SUMMARY. Examples:
# - "Homework 1 [CIS 1068]"  (Canvas style, subject at the end)
# - subject in Japanese brackets at the start or the end of the title
_SUBJECT_SUFFIX_RE = re.compile(r"^(.*\S)\s+\[([^\]]+)\]$")
_SUBJECT_JP_PREFIX_RE = re.compile(r"^\u3010([^\u3011]+)\u3011\s*(\S.*)$")
_SUBJECT_JP_SUFFIX_RE = re.compile(r"^(.*\S)\s*\u3010([^\u3011]+)\u3011$")


def _split_title_subject(summary: str) -> tuple[str, str | None]:
    match = _SUBJECT_JP_PREFIX_RE.match(summary)
    if match:
        return match.group(2).strip(), match.group(1).strip() or None
    match = _SUBJECT_JP_SUFFIX_RE.match(summary)
    if match:
        return match.group(1).strip(), match.group(2).strip() or None
    match = _SUBJECT_SUFFIX_RE.match(summary)
    if match:
        return match.group(1).strip(), match.group(2).strip() or None
    return summary, None


@dataclass
class ParsedEvent:
    external_id: str
    title: str
    due_at: str  # ISO 8601 in Japan time, e.g. 2027-01-20T23:59:00+09:00
    subject_name: str | None = None
    description: str | None = None


def _unfold_lines(text: str) -> list[str]:
    """Join folded lines. A line starting with a space or tab continues
    the previous line, without its first character (RFC 5545 section 3.1)."""
    lines: list[str] = []
    for raw in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if raw[:1] in (" ", "\t") and lines:
            lines[-1] += raw[1:]
        elif raw.strip():
            lines.append(raw)
    return lines


def _unescape_text(value: str) -> str:
    out: list[str] = []
    i = 0
    while i < len(value):
        char = value[i]
        if char == "\\" and i + 1 < len(value):
            nxt = value[i + 1]
            if nxt in ("n", "N"):
                out.append("\n")
            elif nxt in ("\\", ",", ";"):
                out.append(nxt)
            else:
                out.append(nxt)
            i += 2
        else:
            out.append(char)
            i += 1
    return "".join(out)


def _split_unquoted(text: str, separator: str, maxsplit: int = -1) -> list[str]:
    """Split on separator only when it is outside double quotes.

    RFC 5545 parameter values can be quoted and contain ";" or ":",
    for example ATTENDEE;CN="Doe; John":mailto:...
    """
    parts: list[str] = []
    current: list[str] = []
    in_quotes = False
    splits = 0
    for char in text:
        if char == '"':
            in_quotes = not in_quotes
            current.append(char)
        elif char == separator and not in_quotes and (maxsplit < 0 or splits < maxsplit):
            parts.append("".join(current))
            current = []
            splits += 1
        else:
            current.append(char)
    parts.append("".join(current))
    return parts


def _parse_property(line: str) -> tuple[str, dict[str, str], str] | None:
    split = _split_unquoted(line, ":", maxsplit=1)
    if len(split) != 2:
        return None
    left, value = split
    parts = _split_unquoted(left, ";")
    name = parts[0].strip().upper()
    params: dict[str, str] = {}
    for part in parts[1:]:
        if "=" in part:
            key, param_value = part.split("=", 1)
            params[key.strip().upper()] = param_value.strip().strip('"')
    return name, params, value


def _parse_datetime(value: str, params: dict[str, str]) -> tuple[datetime, bool]:
    """Return (datetime in Japan time, is_all_day_date)."""
    value = value.strip()
    if params.get("VALUE", "").upper() == "DATE" or re.fullmatch(r"\d{8}", value):
        day = datetime.strptime(value, "%Y%m%d").date()
        # An all-day deadline is due at the end of that day in Japan time.
        return datetime.combine(day, time(23, 59), tzinfo=JAPAN_TIME), True

    is_utc = value.endswith(("Z", "z"))
    core = value[:-1] if is_utc else value
    fmt = "%Y%m%dT%H%M%S" if len(core) == 15 else "%Y%m%dT%H%M"
    naive = datetime.strptime(core, fmt)

    if is_utc:
        aware = naive.replace(tzinfo=timezone.utc)
    elif "TZID" in params:
        tzid = params["TZID"].strip()
        # Some feeds prefix the zone, like "/tz/Asia/Tokyo". Try the
        # full value first, then shorter suffixes.
        candidates = [tzid]
        parts = tzid.strip("/").split("/")
        for i in range(len(parts)):
            candidates.append("/".join(parts[i:]))
        zone = None
        for candidate in candidates:
            try:
                zone = ZoneInfo(candidate)
                break
            except (ZoneInfoNotFoundError, ValueError):
                continue
        if zone is None:
            raise ValueError(f"unknown TZID: {params['TZID']}")
        aware = naive.replace(tzinfo=zone)
    else:
        # Floating time has no timezone. This app is for Japan, so read
        # it as Japan time.
        aware = naive.replace(tzinfo=JAPAN_TIME)
    return aware.astimezone(JAPAN_TIME), False


def _due_at(props: dict[str, tuple[dict[str, str], str]]) -> str:
    """Pick the deadline: DUE first, then DTEND, then DTSTART."""
    if "DUE" in props:
        params, value = props["DUE"]
        due, _ = _parse_datetime(value, params)
        return due.isoformat()

    if "DTEND" in props:
        params, value = props["DTEND"]
        end, is_date = _parse_datetime(value, params)
        if is_date:
            # All-day DTEND is exclusive: it is the day after the event.
            # _parse_datetime already moved it to 23:59 of that day, so
            # move back one day to the real last day.
            end = end - timedelta(days=1)
            if "DTSTART" in props:
                start_params, start_value = props["DTSTART"]
                start, start_is_date = _parse_datetime(start_value, start_params)
                if start_is_date and end < start:
                    end = start
        return end.isoformat()

    if "DTSTART" in props:
        params, value = props["DTSTART"]
        start, _ = _parse_datetime(value, params)
        return start.isoformat()

    raise ValueError("event has no DUE, DTEND, or DTSTART")


def parse_ics(text: str) -> tuple[list[ParsedEvent], int]:
    """Parse .ics text. Return (events, skipped_count).

    An event is skipped when it has no title, no usable date, is
    cancelled, or is recurring (RRULE / RECURRENCE-ID).
    """
    events: list[ParsedEvent] = []
    skipped = 0
    current: dict[str, tuple[dict[str, str], str]] | None = None
    # Sub-components like VALARM live inside VEVENT and have their own
    # DESCRIPTION etc. Skip their properties so they do not replace
    # the event's own values.
    nested_depth = 0

    for line in _unfold_lines(text):
        parsed = _parse_property(line)
        if parsed is None:
            continue
        name, params, value = parsed
        component = value.strip().upper()

        if name == "BEGIN" and component in ("VEVENT", "VTODO") and current is None:
            current = {}
            nested_depth = 0
            continue
        if current is not None and name == "BEGIN":
            nested_depth += 1
            continue
        if current is not None and name == "END" and nested_depth > 0:
            nested_depth -= 1
            continue
        if name == "END" and component in ("VEVENT", "VTODO"):
            if current is not None:
                event = _build_event(current)
                if event is None:
                    skipped += 1
                else:
                    events.append(event)
            current = None
            continue
        if current is not None and nested_depth == 0:
            # Keep the first value if a property appears twice.
            current.setdefault(name, (params, value))

    return events, skipped


def _build_event(
    props: dict[str, tuple[dict[str, str], str]],
) -> ParsedEvent | None:
    if "RRULE" in props or "RECURRENCE-ID" in props:
        # Recurring events and their modified instances are skipped.
        # Instances share the parent UID, so importing them would make
        # them overwrite each other.
        return None
    status = props.get("STATUS", ({}, ""))[1].strip().upper()
    if status == "CANCELLED":
        return None

    summary = _unescape_text(props.get("SUMMARY", ({}, ""))[1]).strip()
    if not summary:
        return None

    try:
        due_at = _due_at(props)
    except (ValueError, OverflowError):
        return None

    title, subject_name = _split_title_subject(summary)
    if subject_name is None and "CATEGORIES" in props:
        # Some feeds put the course name in CATEGORIES. Use the first one.
        raw = re.split(r"(?<!\\),", props["CATEGORIES"][1])[0]
        subject_name = _unescape_text(raw).strip() or None

    uid = props.get("UID", ({}, ""))[1].strip()
    if uid:
        external_id = uid
    else:
        # No UID: make a stable ID from title and deadline, so importing
        # the same file again does not make a duplicate. If the deadline
        # changes, this ID also changes, so it becomes a new assignment.
        digest = hashlib.sha256(f"{summary}\n{due_at}".encode("utf-8")).hexdigest()
        external_id = f"hash:{digest}"

    description = _unescape_text(props.get("DESCRIPTION", ({}, ""))[1]).strip()
    return ParsedEvent(
        external_id=external_id,
        title=title,
        due_at=due_at,
        subject_name=subject_name,
        description=description or None,
    )


def _find_or_create_subject(conn: sqlite3.Connection, name: str) -> int:
    conn.execute("INSERT OR IGNORE INTO subjects (name) VALUES (?)", (name,))
    row = conn.execute("SELECT id FROM subjects WHERE name = ?", (name,)).fetchone()
    return row[0]


def import_ics_text(conn: sqlite3.Connection, text: str) -> dict:
    """Import .ics text into assignments and return a summary count.

    Re-importing the same file does not make duplicates: rows are matched
    by (source, external_id). Only title, due_at, and subject are updated.
    Status is never changed, so a done assignment stays done.

    When a subject name is ambiguous against registered syllabi, the
    summary also has subject_candidates: the user picks the subject,
    nothing is reassigned automatically.
    """
    from app.syllabus import subject_candidates

    events, skipped = parse_ics(text)
    summary: dict = {
        "created": 0,
        "updated": 0,
        "unchanged": 0,
        "skipped": skipped,
        "subject_candidates": [],
    }

    with conn:
        for event in events:
            subject_id = None
            if event.subject_name:
                subject_id = _find_or_create_subject(conn, event.subject_name)

            row = conn.execute(
                "SELECT id, title, due_at, subject_id FROM assignments"
                " WHERE source = ? AND external_id = ?",
                (SOURCE, event.external_id),
            ).fetchone()

            candidates = subject_candidates(conn, event.subject_name, event.title)
            if row is None:
                cursor = conn.execute(
                    "INSERT INTO assignments"
                    " (subject_id, title, due_at, description, source,"
                    " external_id) VALUES (?, ?, ?, ?, ?, ?)",
                    (
                        subject_id,
                        event.title,
                        event.due_at,
                        event.description,
                        SOURCE,
                        event.external_id,
                    ),
                )
                summary["created"] += 1
                assignment_id = cursor.lastrowid
                current_subject_id = subject_id
            else:
                assignment_id = row[0]
                # If the feed gives no subject, keep the subject already saved.
                new_subject_id = subject_id if subject_id is not None else row[3]
                # If the user already chose a registered subject for an
                # ambiguous feed name, do not overwrite that choice.
                if candidates and row[3] is not None:
                    name_row = conn.execute(
                        "SELECT name FROM subjects WHERE id = ?", (row[3],)
                    ).fetchone()
                    if name_row and name_row[0] in candidates:
                        new_subject_id = row[3]
                current_subject_id = new_subject_id
                if (
                    row[1] == event.title
                    and row[2] == event.due_at
                    and row[3] == new_subject_id
                ):
                    summary["unchanged"] += 1
                else:
                    conn.execute(
                        "UPDATE assignments SET title = ?, due_at = ?,"
                        " subject_id = ?, updated_at = datetime('now')"
                        " WHERE id = ?",
                        (event.title, event.due_at, new_subject_id, row[0]),
                    )
                    summary["updated"] += 1

            if candidates:
                current_name = None
                if current_subject_id is not None:
                    name_row = conn.execute(
                        "SELECT name FROM subjects WHERE id = ?",
                        (current_subject_id,),
                    ).fetchone()
                    current_name = name_row[0] if name_row else None
                # Already assigned to a candidate (user chose before):
                # do not ask again on re-import.
                if current_name not in candidates:
                    summary["subject_candidates"].append(
                        {
                            "assignment_id": assignment_id,
                            "title": event.title,
                            "detected_subject": event.subject_name,
                            "candidates": candidates,
                        }
                    )

    return summary
