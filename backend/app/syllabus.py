"""Syllabus storage (phase 2 add-on, used by PR-10 and PR-11).

One syllabus per subject. The user pastes text, or attaches a text /
PDF file and the text is extracted here. Grading policy and the
class schedule can be kept as separate text fields.

The syllabus is optional: every other feature works without it.
When it exists, the tutor (PR-10) uses it as context, grade weights
can be extracted from it (PR-11), and .ics import can suggest the
registered subject name when the feed name is ambiguous.
"""

import io
import re
import unicodedata
from typing import Optional

from fastapi import APIRouter, HTTPException, Request, Response, status
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.db import get_connection
from app.todos import _clean_subject_name, _get_or_create_subject_id

router = APIRouter(prefix="/syllabi", tags=["syllabi"])

MAX_TEXT_CHARS = 200_000
MAX_TEXT_FILE_BYTES = 2 * 1024 * 1024
MAX_PDF_BYTES = 10 * 1024 * 1024
MAX_PDF_PAGES = 100


class SyllabusIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    subject_name: str = Field(max_length=200)
    raw_text: str = Field(default="", max_length=MAX_TEXT_CHARS)
    grading_text: str = Field(default="", max_length=50_000)
    schedule_text: str = Field(default="", max_length=50_000)

    @field_validator("subject_name")
    @classmethod
    def validate_subject(cls, value: str) -> str:
        cleaned = _clean_subject_name(value)
        if not cleaned:
            raise ValueError("subject_name must not be empty")
        return cleaned


class SyllabusOut(BaseModel):
    id: int
    subject_name: str
    raw_text: str
    grading_text: str
    schedule_text: str
    created_at: str
    updated_at: str


_SELECT = """
    SELECT sy.id, s.name, sy.raw_text, sy.grading_text, sy.schedule_text,
           sy.created_at, sy.updated_at
    FROM syllabi sy JOIN subjects s ON s.id = sy.subject_id
"""


def _row_to_syllabus(row) -> SyllabusOut:
    return SyllabusOut(
        id=row[0],
        subject_name=row[1],
        raw_text=row[2] or "",
        grading_text=row[3] or "",
        schedule_text=row[4] or "",
        created_at=row[5],
        updated_at=row[6],
    )


def _fetch(conn, syllabus_id: int) -> SyllabusOut:
    row = conn.execute(f"{_SELECT} WHERE sy.id = ?", (syllabus_id,)).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Syllabus not found.")
    return _row_to_syllabus(row)


@router.get("", response_model=list[SyllabusOut])
def list_syllabi() -> list[SyllabusOut]:
    with get_connection() as conn:
        rows = conn.execute(f"{_SELECT} ORDER BY s.name ASC").fetchall()
    return [_row_to_syllabus(row) for row in rows]


@router.post("", response_model=SyllabusOut, status_code=status.HTTP_201_CREATED)
def create_syllabus(payload: SyllabusIn) -> SyllabusOut:
    with get_connection() as conn:
        subject_id = _get_or_create_subject_id(conn, payload.subject_name)
        existing = conn.execute(
            "SELECT id FROM syllabi WHERE subject_id = ?", (subject_id,)
        ).fetchone()
        if existing is not None:
            raise HTTPException(
                status_code=409,
                detail="A syllabus for this subject already exists. Edit it instead.",
            )
        cursor = conn.execute(
            "INSERT INTO syllabi (subject_id, raw_text, grading_text, schedule_text)"
            " VALUES (?, ?, ?, ?)",
            (
                subject_id,
                payload.raw_text.strip(),
                payload.grading_text.strip(),
                payload.schedule_text.strip(),
            ),
        )
        return _fetch(conn, cursor.lastrowid)


@router.get("/{syllabus_id}", response_model=SyllabusOut)
def get_syllabus(syllabus_id: int) -> SyllabusOut:
    with get_connection() as conn:
        return _fetch(conn, syllabus_id)


@router.put("/{syllabus_id}", response_model=SyllabusOut)
def update_syllabus(syllabus_id: int, payload: SyllabusIn) -> SyllabusOut:
    with get_connection() as conn:
        _fetch(conn, syllabus_id)
        subject_id = _get_or_create_subject_id(conn, payload.subject_name)
        clash = conn.execute(
            "SELECT id FROM syllabi WHERE subject_id = ? AND id != ?",
            (subject_id, syllabus_id),
        ).fetchone()
        if clash is not None:
            raise HTTPException(
                status_code=409,
                detail="A syllabus for this subject already exists.",
            )
        conn.execute(
            "UPDATE syllabi SET subject_id = ?, raw_text = ?, grading_text = ?,"
            " schedule_text = ?, updated_at = datetime('now') WHERE id = ?",
            (
                subject_id,
                payload.raw_text.strip(),
                payload.grading_text.strip(),
                payload.schedule_text.strip(),
                syllabus_id,
            ),
        )
        return _fetch(conn, syllabus_id)


@router.delete("/{syllabus_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_syllabus(syllabus_id: int) -> Response:
    with get_connection() as conn:
        cursor = conn.execute("DELETE FROM syllabi WHERE id = ?", (syllabus_id,))
        if cursor.rowcount == 0:
            raise HTTPException(status_code=404, detail="Syllabus not found.")
    return Response(status_code=status.HTTP_204_NO_CONTENT)


def extract_pdf_text(body: bytes) -> str:
    try:
        from pypdf import PdfReader
    except ImportError:
        raise HTTPException(
            status_code=501,
            detail="PDF reading is not available on this server. Paste the text instead.",
        ) from None
    try:
        reader = PdfReader(io.BytesIO(body))
        if reader.is_encrypted:
            raise HTTPException(
                status_code=422, detail="This PDF is password protected."
            )
        parts: list[str] = []
        total_chars = 0
        for page in reader.pages[:MAX_PDF_PAGES]:
            part = page.extract_text() or ""
            parts.append(part)
            total_chars += len(part)
            if total_chars > MAX_TEXT_CHARS:
                break
        text = "\n".join(parts)
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(
            status_code=422, detail="Could not read text from this PDF."
        ) from None
    return text


@router.post("/extract-file")
async def extract_file(request: Request) -> dict:
    """Extract text from an attached syllabus file.

    The file is sent as the raw request body. Text files and PDF are
    supported. The extracted text is returned for the user to check
    and save; nothing is stored by this endpoint.
    """
    content_type = (
        request.headers.get("content-type", "").split(";")[0].strip().lower()
    )
    is_pdf = content_type == "application/pdf"
    if not is_pdf and content_type not in (
        "text/plain",
        "text/markdown",
        "text/csv",
    ):
        raise HTTPException(
            status_code=415,
            detail="Only text files (.txt, .md) and PDF are supported.",
        )
    limit = MAX_PDF_BYTES if is_pdf else MAX_TEXT_FILE_BYTES
    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > limit:
            raise HTTPException(status_code=413, detail="File is too large.")
        chunks.append(chunk)
    body = b"".join(chunks)
    if is_pdf:
        from fastapi.concurrency import run_in_threadpool

        text = await run_in_threadpool(extract_pdf_text, body)
    else:
        try:
            text = body.decode("utf-8-sig")
        except UnicodeDecodeError:
            raise HTTPException(
                status_code=422, detail="File must be UTF-8 text."
            ) from None
    text = text.strip()
    if not text:
        raise HTTPException(
            status_code=422, detail="No text could be read from this file."
        )
    return {"text": text[:MAX_TEXT_CHARS], "truncated": len(text) > MAX_TEXT_CHARS}


def get_syllabus_for_subject(conn, subject_name: Optional[str]) -> Optional[dict]:
    """Syllabus dict for a subject name, or None. Used by the tutor."""
    if not subject_name:
        return None
    row = conn.execute(
        f"{_SELECT} WHERE s.name = ?", (subject_name,)
    ).fetchone()
    if row is None:
        return None
    return _row_to_syllabus(row).model_dump()


def _normalize(name: str) -> str:
    name = unicodedata.normalize("NFKC", name)
    return re.sub(r"[^0-9a-z぀-ヿ一-鿿]+", "", name.lower())


def _tokens(name: str) -> set[str]:
    name = unicodedata.normalize("NFKC", name)
    return {
        token
        for token in re.split(r"[^0-9a-z぀-ヿ一-鿿]+", name.lower())
        if len(token) >= 2
    }


def subject_candidates(
    conn, detected_subject: Optional[str], title: str
) -> list[str]:
    """Registered syllabus subjects that might match an .ics event.

    Returns candidates only when the match is ambiguous: the feed
    subject is not exactly a registered subject, but looks close, or
    the feed has no subject and the title mentions a registered one.
    The user chooses; nothing is assigned automatically.
    """
    rows = conn.execute(
        "SELECT s.name FROM syllabi sy JOIN subjects s ON s.id = sy.subject_id"
        " ORDER BY s.name ASC"
    ).fetchall()
    registered = [row[0] for row in rows]
    if detected_subject and detected_subject in registered:
        return []
    candidates: list[str] = []
    detected_norm = _normalize(detected_subject or "")
    detected_tokens = _tokens(detected_subject or "")
    title_norm = _normalize(title)
    for name in registered:
        name_norm = _normalize(name)
        if not name_norm:
            continue
        if detected_norm:
            close = (
                (len(detected_norm) >= 3 and detected_norm in name_norm)
                or (len(name_norm) >= 3 and name_norm in detected_norm)
                or bool(detected_tokens & _tokens(name))
            )
        else:
            close = (len(name_norm) >= 3 and name_norm in title_norm) or bool(
                _tokens(name) & _tokens(title)
            )
        if close:
            candidates.append(name)
    return candidates
