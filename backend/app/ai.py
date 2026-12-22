"""BYOK API key handling and AI calls (PR-9, used again in PR-10).

The user enters their own Gemini API key in settings. It is stored
AES-256-GCM encrypted (see app/security.py) in the settings table,
under a key that the settings API and the JSON export never return.
Plain-text values written by older versions are re-encrypted on
first read. An environment
variable (GEMINI_API_KEY) is a fallback for people who run the app
themselves. When no key is set, AI features return 503 and the rest
of the app keeps working.

The key is never written to a log, a response, or an export file.
Responses only say whether a key is set, where it came from, and a
masked form (last 4 characters) so the user can tell keys apart.
"""

import json
import os

from fastapi import APIRouter, HTTPException, Request

from app import auth, db, gemini, security
from app.db import get_connection

router = APIRouter(prefix="/settings", tags=["ai"])

KEY_SETTING = "gemini_api_key"
NOT_CONFIGURED = "AI is not set up. Add your API key in Settings."


def _stored_key(conn) -> str | None:
    row = conn.execute(
        "SELECT value FROM settings WHERE key = ?", (KEY_SETTING,)
    ).fetchone()
    if row is None:
        return None
    try:
        value = json.loads(row[0])
    except (ValueError, TypeError):
        return None
    if not isinstance(value, str) or not value.strip():
        return None
    value = value.strip()
    if security.is_encrypted(value):
        try:
            return security.decrypt_secret(value, context=KEY_SETTING)
        except ValueError:
            return None
    # Legacy plain-text key: migrate it to encrypted storage now.
    try:
        conn.execute(
            "UPDATE settings SET value = ?, updated_at = datetime('now')"
            " WHERE key = ?",
            (json.dumps(security.encrypt_secret(value, context=KEY_SETTING)),
             KEY_SETTING),
        )
        conn.commit()
    except Exception:
        pass
    return value


def resolve_api_key(conn) -> tuple[str | None, str | None]:
    """Return (key, source). Source is 'stored', 'environment', or None."""
    stored = _stored_key(conn)
    if stored:
        return stored, "stored"
    env_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if env_key:
        # In account mode the operator key must not be shared with
        # every registered user (billing/quota theft, masked-key
        # disclosure). Local single-user mode keeps the fallback;
        # a hosted single-operator deployment can opt in with
        # ALLOW_SHARED_GEMINI_KEY=1.
        if not auth.auth_required() or \
                security.env_flag("ALLOW_SHARED_GEMINI_KEY"):
            return env_key, "environment"
    return None, None


def mask_key(key: str) -> str:
    if len(key) <= 8:
        return "••••••••"
    return "••••••••" + key[-4:]


def key_status(conn) -> dict:
    key, source = resolve_api_key(conn)
    return {
        "configured": key is not None,
        "source": source,
        "masked": mask_key(key) if key else None,
    }


def require_api_key(conn) -> str:
    key, _source = resolve_api_key(conn)
    if not key:
        raise HTTPException(status_code=503, detail=NOT_CONFIGURED)
    return key


def call_ai(api_key: str, prompt: str, json_mode: bool = False) -> str:
    try:
        return gemini.generate_text(api_key, prompt, json_mode=json_mode)
    except gemini.AiError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from None


def call_llm_purpose(conn, purpose: str, prompt: str,
                     json_mode: bool = False) -> str:
    """Call the routed LLM providers for one purpose, with fallback.

    No key for any candidate means 503 (AI not set up). Other
    failures are 502 with a safe message only.
    """
    from app import llm_providers

    try:
        # Open a fresh connection: callers may have closed theirs,
        # and the last-used model record must commit.
        with get_connection() as fresh:
            text, _meta = llm_providers.call_llm(
                fresh, purpose, prompt, json_mode=json_mode
            )
        return text
    except llm_providers.LlmError as exc:
        if "not set up" in str(exc).lower() or "no api key" in str(exc).lower():
            raise HTTPException(status_code=503, detail=NOT_CONFIGURED) from None
        raise HTTPException(status_code=502, detail=str(exc)) from None


@router.get("/api-key")
def read_api_key_status() -> dict:
    with get_connection() as conn:
        return key_status(conn)


@router.put("/api-key")
async def save_api_key(request: Request) -> dict:
    # Parse by hand so a validation error can never echo the key back.
    try:
        payload = await security.read_json_capped(request, 4096)
    except ValueError:
        raise HTTPException(
            status_code=413, detail="Request body is too large."
        ) from None
    value = payload.get("api_key") if isinstance(payload, dict) else None
    if (
        not isinstance(value, str)
        or not value.strip()
        or len(value.strip()) > 512
        or any(not 33 <= ord(ch) <= 126 for ch in value.strip())
    ):
        raise HTTPException(status_code=422, detail="API key is not valid.")
    with get_connection() as conn:
        conn.execute(
            "INSERT INTO settings (key, value, updated_at)"
            " VALUES (?, ?, datetime('now'))"
            " ON CONFLICT(key) DO UPDATE SET value = excluded.value,"
            " updated_at = excluded.updated_at",
            (KEY_SETTING, json.dumps(security.encrypt_secret(
                value.strip(), context=KEY_SETTING))),
        )
        result = key_status(conn)
    auth.audit("api_key_set", db.current_user_id(), auth.client_ip(request))
    return result


@router.delete("/api-key")
def delete_api_key(request: Request) -> dict:
    with get_connection() as conn:
        conn.execute("DELETE FROM settings WHERE key = ?", (KEY_SETTING,))
        # An environment key may still be active after deletion.
        result = key_status(conn)
    auth.audit("api_key_deleted", db.current_user_id(), auth.client_ip(request))
    return result
