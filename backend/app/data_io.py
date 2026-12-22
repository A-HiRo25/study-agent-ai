"""JSON export / import (foundation).

All user data stays local. Export makes one JSON file the user can
keep or move. Import replaces all data with the file content, in one
transaction: if anything is wrong, nothing changes.

Secret settings (API keys) are never exported or imported. The BYOK
key must not travel in this file.

Google Drive saving is not implemented. Later, the same JSON can be
sent to Drive through a small interface: save(name, text) and
load(name) -> text, with OAuth handled outside this module.
"""

import json
import sqlite3

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app import clock
from app.db import get_connection
from app.settings import DEFAULTS, SettingsUpdate

router = APIRouter(tags=["data"])

TABLES = ["subjects", "assignments", "study_logs", "notifications", "syllabi", "grade_items", "job_applications", "focus_sessions"]
MAX_ROWS = 100_000


def _is_secret_key(key: str) -> bool:
    lowered = key.lower()
    return "api_key" in lowered or "secret" in lowered or "token" in lowered


@router.get("/export")
def export_data() -> dict:
    with get_connection() as conn:
        data: dict = {
            "version": 1,
            "exported_at": clock.now_jst().isoformat(),
        }
        for table in TABLES:
            rows = conn.execute(f"SELECT * FROM {table} ORDER BY id").fetchall()
            data[table] = [dict(row) for row in rows]
        settings = {}
        for key, value in conn.execute("SELECT key, value FROM settings"):
            # Only plain app settings travel. Integration state and
            # secrets stay on this device.
            if key not in DEFAULTS or _is_secret_key(key):
                continue
            try:
                settings[key] = json.loads(value)
            except (ValueError, TypeError):
                continue
        data["settings"] = settings
    return data


class ImportPayload(BaseModel):
    version: int
    subjects: list[dict] = Field(default_factory=list)
    assignments: list[dict] = Field(default_factory=list)
    study_logs: list[dict] = Field(default_factory=list)
    notifications: list[dict] = Field(default_factory=list)
    syllabi: list[dict] = Field(default_factory=list)
    grade_items: list[dict] = Field(default_factory=list)
    job_applications: list[dict] = Field(default_factory=list)
    focus_sessions: list[dict] = Field(default_factory=list)
    settings: dict = Field(default_factory=dict)


def _table_columns(conn, table: str) -> list[str]:
    return [row[1] for row in conn.execute(f"PRAGMA table_info({table})")]


def _insert_rows(conn, table: str, rows: list[dict]) -> int:
    if len(rows) > MAX_ROWS:
        raise HTTPException(status_code=422, detail=f"Too many rows in {table}.")
    columns = _table_columns(conn, table)
    for row in rows:
        if not isinstance(row, dict):
            raise HTTPException(status_code=422, detail=f"Bad row in {table}.")
        use = [column for column in columns if column in row]
        if not use:
            raise HTTPException(status_code=422, detail=f"Empty row in {table}.")
        placeholders = ", ".join("?" for _ in use)
        conn.execute(
            f"INSERT INTO {table} ({', '.join(use)}) VALUES ({placeholders})",
            [row[column] for column in use],
        )
    return len(rows)


@router.post("/import")
def import_data(payload: ImportPayload) -> dict:
    if payload.version != 1:
        raise HTTPException(status_code=422, detail="Unsupported export version.")
    counts: dict[str, int] = {}
    try:
        with get_connection() as conn:
            # Delete child tables first, then insert parent tables first.
            # Tables missing from an old export file are kept as they are,
            # so importing an old file does not erase newer data.
            present = [table for table in TABLES if table in payload.model_fields_set]
            # Snapshot kept tables: deleting subjects would cascade
            # into them (for example syllabi), so restore them after.
            kept = {
                table: [dict(row) for row in conn.execute(f"SELECT * FROM {table}")]
                for table in TABLES
                if table not in present
            }
            # Remember subject names so kept child rows (syllabi, grade
            # items) can be re-attached by name if subject IDs change.
            old_subject_names = {
                row[0]: row[1]
                for row in conn.execute("SELECT id, name FROM subjects")
            }
            for table in reversed(present):
                conn.execute(f"DELETE FROM {table}")
            for table in TABLES:
                if table in present:
                    counts[table] = _insert_rows(
                        conn, table, getattr(payload, table)
                    )
                elif kept.get(table):
                    rows = kept[table]
                    if table in ("syllabi", "grade_items"):
                        name_to_id = {
                            row[1]: row[0]
                            for row in conn.execute("SELECT id, name FROM subjects")
                        }
                        remapped = []
                        for row in rows:
                            subject_name = old_subject_names.get(row.get("subject_id"))
                            new_id = name_to_id.get(subject_name)
                            if new_id is not None:
                                remapped.append({**row, "subject_id": new_id})
                        rows = remapped
                    if table == "focus_sessions":
                        # Kept sessions may point at assignments that
                        # the import replaced. Drop dead links.
                        valid = {
                            row[0]
                            for row in conn.execute("SELECT id FROM assignments")
                        }
                        rows = [
                            {
                                **row,
                                "assignment_id": row.get("assignment_id")
                                if row.get("assignment_id") in valid
                                else None,
                            }
                            for row in rows
                        ]
                    conn.execute(f"DELETE FROM {table}")
                    if rows:
                        _insert_rows(conn, table, rows)
            # Only plain settings are replaced. Secret keys and
            # integration state on this device are kept.
            if "settings" in payload.model_fields_set:
                placeholders = ", ".join("?" for _ in DEFAULTS)
                conn.execute(
                    f"DELETE FROM settings WHERE key IN ({placeholders})",
                    list(DEFAULTS),
                )
            # Validate with the same rules as the settings API.
            clean_settings = SettingsUpdate(
                **{
                    key: value
                    for key, value in payload.settings.items()
                    if key in DEFAULTS and not _is_secret_key(key)
                }
            ).model_dump(exclude_none=True)
            imported_settings = 0
            for key, value in clean_settings.items():
                conn.execute(
                    "INSERT INTO settings (key, value) VALUES (?, ?)",
                    (key, json.dumps(value)),
                )
                imported_settings += 1
            counts["settings"] = imported_settings
    except Exception as exc:
        if isinstance(exc, HTTPException):
            raise
        # get_connection rolled back, so old data is still there.
        raise HTTPException(
            status_code=422, detail="Import failed. The file may be broken."
        ) from exc
    return {"imported": counts}
