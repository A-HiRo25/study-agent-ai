"""App settings API (foundation for later phases).

Settings are stored as JSON values in the settings table. Only the
keys below are accepted. In particular, an API key is NOT accepted
here: the Gemini BYOK key has its own endpoint (backend/app/ai.py)
so it is never returned in a response or written to a log. This
endpoint must stay free of secrets.
"""

import json
from typing import Literal, Optional

from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.db import get_connection

router = APIRouter(prefix="/settings", tags=["settings"])

DEFAULTS: dict = {
    "language": "auto",  # auto = follow browser language
    "theme": "system",  # light / dark / system
    "week_start": 0,  # 0 = Sunday, 1 = Monday
    "notification_stages": [7, 3, 1, 0],  # days before deadline
    "available_minutes_per_day": 120,
    # User profile. Local data, included in JSON export. Used in LLM
    # prompts only as far as needed (see backend/app/profile.py).
    "profile_display_name": "",
    "profile_call_name": "",
    "profile_tone": "polite",  # polite / casual
    "profile_length": "short",  # short / detailed
    "profile_custom_instructions": "",
    "profile_grade_major": "",
}


class SettingsUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    language: Optional[Literal["auto", "ja", "en"]] = None
    theme: Optional[Literal["light", "dark", "system"]] = None
    week_start: Optional[Literal[0, 1]] = None
    notification_stages: Optional[list[int]] = None
    available_minutes_per_day: Optional[int] = Field(default=None, ge=0, le=1440)
    profile_display_name: Optional[str] = Field(default=None, max_length=100)
    profile_call_name: Optional[str] = Field(default=None, max_length=100)
    profile_tone: Optional[Literal["polite", "casual"]] = None
    profile_length: Optional[Literal["short", "detailed"]] = None
    profile_custom_instructions: Optional[str] = Field(
        default=None, max_length=2000
    )
    profile_grade_major: Optional[str] = Field(default=None, max_length=200)

    @field_validator("notification_stages")
    @classmethod
    def validate_stages(cls, value: Optional[list[int]]) -> Optional[list[int]]:
        if value is None:
            return None
        allowed = {7, 3, 1, 0}
        if not set(value) <= allowed:
            raise ValueError("notification_stages must be chosen from 7, 3, 1, 0")
        return sorted(set(value), reverse=True)


def get_all_settings(conn) -> dict:
    merged = dict(DEFAULTS)
    try:
        rows = conn.execute("SELECT key, value FROM settings").fetchall()
    except Exception:
        return merged
    for key, value in rows:
        if key in DEFAULTS:
            try:
                merged[key] = json.loads(value)
            except (ValueError, TypeError):
                pass
    return merged


def get_setting(conn, key: str):
    return get_all_settings(conn)[key]


@router.get("")
def read_settings() -> dict:
    with get_connection() as conn:
        return get_all_settings(conn)


@router.put("")
def update_settings(payload: SettingsUpdate) -> dict:
    fields = payload.model_fields_set
    with get_connection() as conn:
        for key in fields:
            value = getattr(payload, key)
            if value is None:
                conn.execute("DELETE FROM settings WHERE key = ?", (key,))
            else:
                conn.execute(
                    "INSERT INTO settings (key, value, updated_at)"
                    " VALUES (?, ?, datetime('now'))"
                    " ON CONFLICT(key) DO UPDATE SET value = excluded.value,"
                    " updated_at = excluded.updated_at",
                    (key, json.dumps(value)),
                )
        return get_all_settings(conn)
