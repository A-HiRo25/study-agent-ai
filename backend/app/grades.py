"""Grade weights and target-grade backward calculation (PR-11).

Each subject has grade items: name, weight percent, max points, and
earned points (null while the item is not scored yet). All
calculation is deterministic program logic; the LLM is only used to
extract a first draft of the items from a syllabus, and that draft
is shown for the user to check and edit before anything is saved.

Backward calculation, for a target percent:
- needed average on the remaining items
  = (target% of total weight - earned weighted points)
    / remaining weight
- If that is over 100, the target is not reachable.
- If it is 0 or less, the target is already secured.
- Current pace is the average score percent of scored items; the
  projected final percent assumes the same pace on the rest.
- If total weight is not 100%, a warning flag is set. Calculation
  still works by normalizing with the actual total weight.
"""

import json
from typing import Literal, Optional

from fastapi import APIRouter, HTTPException, Query, Response, status
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    TypeAdapter,
    field_validator,
    model_validator,
)

from app import ai
from app.db import get_connection
from app.profile import build_profile_prompt
from app.settings import get_all_settings
from app.syllabus import _fetch as fetch_syllabus
from app.todos import _clean_subject_name, _get_or_create_subject_id

router = APIRouter(tags=["grades"])

MAX_ITEMS = 50


def grade_letter(percent: Optional[float]) -> Optional[str]:
    if percent is None:
        return None
    if percent >= 90:
        return "A"
    if percent >= 80:
        return "B"
    if percent >= 70:
        return "C"
    if percent >= 60:
        return "D"
    return "F"


def calculate(items: list[dict], target_percent: float = 90.0) -> dict:
    """Deterministic summary. Items need weight/max/earned fields."""
    total_weight = sum(float(item["weight_percent"]) for item in items)
    scored = [item for item in items if item.get("earned_points") is not None]
    scored_weight = sum(float(item["weight_percent"]) for item in scored)
    remaining_weight = total_weight - scored_weight
    earned_weighted = sum(
        float(item["weight_percent"])
        * float(item["earned_points"])
        / float(item["max_points"])
        for item in scored
    )
    pace = (
        earned_weighted / scored_weight * 100 if scored_weight > 0 else None
    )
    if total_weight > 0:
        min_percent = earned_weighted / total_weight * 100
        max_percent = (earned_weighted + remaining_weight) / total_weight * 100
        projected = (
            (earned_weighted + remaining_weight * pace / 100)
            / total_weight
            * 100
            if pace is not None
            else None
        )
    else:
        min_percent = max_percent = projected = None

    needed = None
    reachable = False
    secured = False
    if total_weight > 0:
        target_weighted = target_percent / 100 * total_weight
        if remaining_weight > 0:
            needed = (target_weighted - earned_weighted) / remaining_weight * 100
            secured = needed <= 0.005
            reachable = needed <= 100.005
            if secured:
                needed = 0.0
        else:
            secured = reachable = (
                min_percent is not None and min_percent >= target_percent - 0.005
            )

    def rounded(value: Optional[float]) -> Optional[float]:
        return round(value, 2) if value is not None else None

    return {
        "total_weight": rounded(total_weight),
        "weight_ok": abs(total_weight - 100) < 0.01,
        "scored_weight": rounded(scored_weight),
        "remaining_weight": rounded(remaining_weight),
        "earned_weighted_points": rounded(earned_weighted),
        "current_pace_percent": rounded(pace),
        "projected_percent": rounded(projected),
        "projected_grade": grade_letter(rounded(projected)),
        "min_percent": rounded(min_percent),
        "max_percent": rounded(max_percent),
        "target_percent": target_percent,
        "needed_remaining_percent": rounded(needed),
        "reachable": reachable,
        "already_secured": secured,
    }


class GradeItemIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    subject_name: str = Field(max_length=200)
    name: str = Field(max_length=200)
    weight_percent: float = Field(gt=0, le=100)
    max_points: float = Field(default=100, gt=0, le=100_000)
    earned_points: Optional[float] = Field(default=None, ge=0)

    @field_validator("subject_name")
    @classmethod
    def validate_subject(cls, value: str) -> str:
        cleaned = _clean_subject_name(value)
        if not cleaned:
            raise ValueError("subject_name must not be empty")
        return cleaned

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("name must not be empty")
        return cleaned

    @model_validator(mode="after")
    def validate_earned(self):
        # Extra credit up to twice the max is allowed.
        if (
            self.earned_points is not None
            and self.earned_points > self.max_points * 2
        ):
            raise ValueError("earned_points is too large")
        return self


class GradeItemOut(BaseModel):
    id: int
    subject_name: str
    name: str
    weight_percent: float
    max_points: float
    earned_points: Optional[float] = None


_SELECT = """
    SELECT g.id, s.name, g.name, g.weight_percent, g.max_points, g.earned_points
    FROM grade_items g JOIN subjects s ON s.id = g.subject_id
"""


def _row_to_item(row) -> GradeItemOut:
    return GradeItemOut(
        id=row[0],
        subject_name=row[1],
        name=row[2],
        weight_percent=row[3],
        max_points=row[4],
        earned_points=row[5],
    )


def _subject_summary(conn, subject_name: str, target: float) -> dict:
    rows = conn.execute(
        f"{_SELECT} WHERE s.name = ? ORDER BY g.id ASC", (subject_name,)
    ).fetchall()
    items = [_row_to_item(row) for row in rows]
    return {
        "subject_name": subject_name,
        "items": [item.model_dump() for item in items],
        "summary": calculate([item.model_dump() for item in items], target),
    }


@router.get("/grades")
def list_grades(target: float = Query(default=90, ge=0, le=100)) -> list[dict]:
    with get_connection() as conn:
        names = [
            row[0]
            for row in conn.execute(
                "SELECT DISTINCT s.name FROM grade_items g"
                " JOIN subjects s ON s.id = g.subject_id ORDER BY s.name ASC"
            )
        ]
        return [_subject_summary(conn, name, target) for name in names]


@router.post(
    "/grades/items", response_model=GradeItemOut,
    status_code=status.HTTP_201_CREATED,
)
def create_grade_item(payload: GradeItemIn) -> GradeItemOut:
    with get_connection() as conn:
        subject_id = _get_or_create_subject_id(conn, payload.subject_name)
        cursor = conn.execute(
            "INSERT INTO grade_items"
            " (subject_id, name, weight_percent, max_points, earned_points)"
            " VALUES (?, ?, ?, ?, ?)",
            (
                subject_id,
                payload.name,
                payload.weight_percent,
                payload.max_points,
                payload.earned_points,
            ),
        )
        row = conn.execute(
            f"{_SELECT} WHERE g.id = ?", (cursor.lastrowid,)
        ).fetchone()
        return _row_to_item(row)


@router.put("/grades/items/{item_id}", response_model=GradeItemOut)
def update_grade_item(item_id: int, payload: GradeItemIn) -> GradeItemOut:
    with get_connection() as conn:
        exists = conn.execute(
            "SELECT 1 FROM grade_items WHERE id = ?", (item_id,)
        ).fetchone()
        if exists is None:
            raise HTTPException(status_code=404, detail="Grade item not found.")
        subject_id = _get_or_create_subject_id(conn, payload.subject_name)
        conn.execute(
            "UPDATE grade_items SET subject_id = ?, name = ?,"
            " weight_percent = ?, max_points = ?, earned_points = ?,"
            " updated_at = datetime('now') WHERE id = ?",
            (
                subject_id,
                payload.name,
                payload.weight_percent,
                payload.max_points,
                payload.earned_points,
                item_id,
            ),
        )
        row = conn.execute(f"{_SELECT} WHERE g.id = ?", (item_id,)).fetchone()
        return _row_to_item(row)


@router.delete("/grades/items/{item_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_grade_item(item_id: int) -> Response:
    with get_connection() as conn:
        cursor = conn.execute("DELETE FROM grade_items WHERE id = ?", (item_id,))
        if cursor.rowcount == 0:
            raise HTTPException(status_code=404, detail="Grade item not found.")
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# --- Extract grade weights from a syllabus (preview, then apply) ---


class ExtractedItem(BaseModel):
    model_config = ConfigDict(extra="ignore")

    name: str = Field(max_length=200)
    weight_percent: float = Field(gt=0, le=100)
    max_points: float = Field(default=100, gt=0, le=100_000)

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("name must not be empty")
        return cleaned


class ExtractedSyllabus(BaseModel):
    model_config = ConfigDict(extra="ignore")

    items: list[ExtractedItem] = Field(min_length=1, max_length=MAX_ITEMS)
    grading_text: str = Field(default="", max_length=50_000)
    schedule_text: str = Field(default="", max_length=50_000)


_EXTRACT_ADAPTER = TypeAdapter(ExtractedSyllabus)


def parse_extraction(text: str) -> ExtractedSyllabus:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        lines = cleaned.splitlines()[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        cleaned = "\n".join(lines).strip()
    try:
        data = json.loads(cleaned)
        return _EXTRACT_ADAPTER.validate_python(data)
    except Exception as exc:
        raise ValueError("extraction format is wrong") from exc


class ExtractRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    language: Literal["ja", "en"] = "ja"


@router.post("/syllabi/{syllabus_id}/extract-grades")
def extract_grades(syllabus_id: int, payload: ExtractRequest) -> dict:
    with get_connection() as conn:
        syllabus = fetch_syllabus(conn, syllabus_id)
        settings = get_all_settings(conn)
    source_text = "\n".join(
        part
        for part in (syllabus.grading_text, syllabus.raw_text)
        if part.strip()
    ).strip()
    if not source_text:
        raise HTTPException(
            status_code=422, detail="This syllabus has no text to extract from."
        )
    profile = build_profile_prompt(settings)
    language_name = "Japanese" if payload.language == "ja" else "English"
    prompt = "\n".join(
        [
            "Extract the grade weights from this syllabus.",
            f"Write item names and texts in {language_name}.",
            profile,
            "",
            f"Subject: {syllabus.subject_name}",
            "Syllabus:",
            source_text[:20000],
            "",
            "Return only JSON in this format, with no other text:",
            '{"items": [{"name": "Final exam", "weight_percent": 40,'
            ' "max_points": 100}], "grading_text": "short grading policy",'
            ' "schedule_text": "class schedule, one line per class"}',
            "weight_percent is how much the item counts toward the final"
            " grade. Use only numbers written in the syllabus. If a max"
            " score is not written, use 100.",
        ]
    )
    text = ai.call_llm_purpose(conn, "syllabus", prompt, json_mode=True)
    try:
        extracted = parse_extraction(text)
    except ValueError:
        text = ai.call_llm_purpose(
            conn, "syllabus",
            prompt
            + "\n\nYour last answer was not valid JSON in the required "
            "format. Return only the JSON object.",
            json_mode=True,
        )
        try:
            extracted = parse_extraction(text)
        except ValueError:
            raise HTTPException(
                status_code=502,
                detail="AI returned an invalid format. Please try again.",
            ) from None
    result = extracted.model_dump()
    result["subject_name"] = syllabus.subject_name
    result["summary"] = calculate(
        [
            {**item, "earned_points": None}
            for item in result["items"]
        ]
    )
    # Preview only: nothing is saved until the user applies it.
    return result


class ApplyGradesRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[ExtractedItem] = Field(min_length=1, max_length=MAX_ITEMS)
    grading_text: Optional[str] = Field(default=None, max_length=50_000)
    schedule_text: Optional[str] = Field(default=None, max_length=50_000)


@router.post("/syllabi/{syllabus_id}/apply-grades")
def apply_grades(syllabus_id: int, payload: ApplyGradesRequest) -> dict:
    """Save checked items, replacing the subject's current grade items.

    Earned points of items with the same name are kept, so re-applying
    an extraction does not erase scores the user already entered.
    """
    with get_connection() as conn:
        syllabus = fetch_syllabus(conn, syllabus_id)
        subject_id = _get_or_create_subject_id(conn, syllabus.subject_name)
        old_rows = conn.execute(
            "SELECT name, earned_points FROM grade_items WHERE subject_id = ?",
            (subject_id,),
        ).fetchall()
        # Keep scores only for names that are unique on both sides,
        # so duplicate names cannot mis-assign earned points.
        new_names = [item.name for item in payload.items]
        old_earned = {
            name: earned
            for name, earned in old_rows
            if [row[0] for row in old_rows].count(name) == 1
            and new_names.count(name) == 1
        }
        conn.execute("DELETE FROM grade_items WHERE subject_id = ?", (subject_id,))
        for item in payload.items:
            conn.execute(
                "INSERT INTO grade_items"
                " (subject_id, name, weight_percent, max_points, earned_points)"
                " VALUES (?, ?, ?, ?, ?)",
                (
                    subject_id,
                    item.name,
                    item.weight_percent,
                    item.max_points,
                    (
                        min(old_earned[item.name], item.max_points * 2)
                        if old_earned.get(item.name) is not None
                        else None
                    ),
                ),
            )
        if payload.grading_text is not None or payload.schedule_text is not None:
            conn.execute(
                "UPDATE syllabi SET grading_text = ?, schedule_text = ?,"
                " updated_at = datetime('now') WHERE id = ?",
                (
                    (payload.grading_text or "").strip()
                    if payload.grading_text is not None
                    else syllabus.grading_text,
                    (payload.schedule_text or "").strip()
                    if payload.schedule_text is not None
                    else syllabus.schedule_text,
                    syllabus_id,
                ),
            )
        return _subject_summary(conn, syllabus.subject_name, 90)
