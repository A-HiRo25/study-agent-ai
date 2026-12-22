"""External assistant connections (foundation, off by default).

Many connections can be registered. Each connection is for one
external assistant and has its own name, method, token, scopes, and
on/off switch. It is not made for one specific service.

- method "api": the assistant reads data with its token.
- method "webhook": this app sends signed events to a registered URL.
- method "both": both ways.

Rules that always hold:
- A new connection is off. Off means no data is returned and no
  webhook is sent, even with a valid token.
- Only the token hash is stored. The plain token is shown once.
- Only the scopes selected for that connection are shared.
- Secrets are never returned by the API and never exported.

See docs/integration-api.md for the API specification.
"""

import hashlib
import hmac
import json
import secrets
from typing import Literal, Optional

from fastapi import APIRouter, Header, HTTPException, Request, status
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app import auth, clock, db, security
from app.db import get_connection

router = APIRouter(prefix="/integrations", tags=["integrations"])

SCOPES = ("deadlines", "todo_status", "study_logs", "submission_check", "focus_mode")
MAX_CONNECTIONS = 20
Method = Literal["api", "webhook", "both"]


def _clean_scopes(value: Optional[list[str]]) -> Optional[list[str]]:
    if value is None:
        return None
    if not set(value) <= set(SCOPES):
        raise ValueError(f"scopes must be chosen from {', '.join(SCOPES)}")
    return [scope for scope in SCOPES if scope in value]


def _clean_webhook_url(value: Optional[str]) -> Optional[str]:
    if value is None:
        return None
    cleaned = value.strip()
    if not cleaned:
        return None
    # Raises ValueError for non-https, credentialed, localhost,
    # or private-IP URLs (see app/security.py).
    return security.validate_webhook_url(cleaned)


class ConnectionCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=100)
    method: Method = "api"
    scopes: list[str] = Field(default_factory=list)
    webhook_url: Optional[str] = None

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("name must not be empty")
        return cleaned

    @field_validator("scopes")
    @classmethod
    def validate_scopes(cls, value: list[str]) -> list[str]:
        return _clean_scopes(value) or []

    @field_validator("webhook_url")
    @classmethod
    def validate_webhook_url(cls, value: Optional[str]) -> Optional[str]:
        return _clean_webhook_url(value)


class ConnectionUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Optional[str] = Field(default=None, min_length=1, max_length=100)
    method: Optional[Method] = None
    enabled: Optional[bool] = None
    scopes: Optional[list[str]] = None
    webhook_url: Optional[str] = None

    @field_validator("scopes")
    @classmethod
    def validate_scopes(cls, value: Optional[list[str]]) -> Optional[list[str]]:
        return _clean_scopes(value)

    @field_validator("webhook_url")
    @classmethod
    def validate_webhook_url(cls, value: Optional[str]) -> Optional[str]:
        return _clean_webhook_url(value)


def _row_to_connection(row) -> dict:
    return {
        "id": row["id"],
        "name": row["name"],
        "method": row["method"],
        "enabled": bool(row["enabled"]),
        "scopes": json.loads(row["scopes"] or "[]"),
        "webhook_url": row["webhook_url"],
        "token_set": row["token_hash"] is not None,
        "connected": bool(row["enabled"] and row["last_used_at"]),
        "last_used_at": row["last_used_at"],
        "created_at": row["created_at"],
    }


def _fetch(conn, connection_id: int):
    row = conn.execute(
        "SELECT * FROM integration_connections WHERE id = ?",
        (connection_id,),
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Connection not found.")
    return row


def _issue_token(conn, connection_id: int) -> str:
    token = secrets.token_urlsafe(32)
    digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
    conn.execute(
        "UPDATE integration_connections SET token_hash = ?,"
        " updated_at = datetime('now') WHERE id = ?",
        (digest, connection_id),
    )
    user_id = db.current_user_id()
    if user_id is not None:
        auth.register_integration_token(digest, user_id, connection_id)
    return token


@router.get("/connections")
def list_connections() -> list[dict]:
    with get_connection() as conn:
        rows = conn.execute(
            "SELECT * FROM integration_connections ORDER BY id ASC"
        ).fetchall()
    return [_row_to_connection(row) for row in rows]


@router.post("/connections", status_code=status.HTTP_201_CREATED)
def create_connection(payload: ConnectionCreate, request: Request) -> dict:
    if payload.method in ("webhook", "both") and not payload.webhook_url:
        raise HTTPException(
            status_code=422, detail="webhook_url is required for webhook method."
        )
    webhook_secret = (
        secrets.token_urlsafe(32)
        if payload.method in ("webhook", "both")
        else None
    )
    with get_connection() as conn:
        count = conn.execute(
            "SELECT COUNT(*) FROM integration_connections"
        ).fetchone()[0]
        if count >= MAX_CONNECTIONS:
            raise HTTPException(
                status_code=409,
                detail="Too many connections. Delete an old one first.",
            )
        cursor = conn.execute(
            "INSERT INTO integration_connections"
            " (name, method, enabled, scopes, webhook_url, webhook_secret)"
            " VALUES (?, ?, 0, ?, ?, ?)",
            (
                payload.name,
                payload.method,
                json.dumps(payload.scopes),
                payload.webhook_url,
                security.encrypt_secret(webhook_secret, context="webhook_secret")
                if webhook_secret else None,
            ),
        )
        connection_id = cursor.lastrowid
        # Webhook-only connections get no API token.
        token = (
            _issue_token(conn, connection_id)
            if payload.method in ("api", "both")
            else None
        )
        result = _row_to_connection(_fetch(conn, connection_id))
    # Plain secrets are returned only here, once.
    if token:
        result["token"] = token
    if webhook_secret:
        result["webhook_secret"] = webhook_secret
    auth.audit("integration_created", db.current_user_id(),
               auth.client_ip(request), detail=f"connection:{connection_id}")
    return result


@router.put("/connections/{connection_id}")
def update_connection(connection_id: int, payload: ConnectionUpdate,
                      request: Request) -> dict:
    fields = payload.model_fields_set
    with get_connection() as conn:
        row = _fetch(conn, connection_id)
        method = payload.method if "method" in fields else row["method"]
        webhook_url = (
            payload.webhook_url if "webhook_url" in fields else row["webhook_url"]
        )
        if method in ("webhook", "both") and not webhook_url:
            raise HTTPException(
                status_code=422,
                detail="webhook_url is required for webhook method.",
            )
        updates, params = [], []
        if "name" in fields:
            if not payload.name or not payload.name.strip():
                raise HTTPException(status_code=422, detail="name must not be empty.")
            updates.append("name = ?")
            params.append(payload.name.strip())
        if "method" in fields:
            updates.append("method = ?")
            params.append(payload.method)
        if "enabled" in fields:
            updates.append("enabled = ?")
            params.append(1 if payload.enabled else 0)
        if "scopes" in fields:
            updates.append("scopes = ?")
            params.append(json.dumps(payload.scopes or []))
        if "webhook_url" in fields:
            updates.append("webhook_url = ?")
            params.append(payload.webhook_url)
        new_secret = None
        url_changed = (
            "webhook_url" in fields
            and payload.webhook_url != row["webhook_url"]
        )
        if method in ("webhook", "both") and (
            not row["webhook_secret"] or url_changed
        ):
            # A new receiver must not share the old receiver's
            # signing secret; rotate and return it once below.
            new_secret = secrets.token_urlsafe(32)
            updates.append("webhook_secret = ?")
            params.append(security.encrypt_secret(
                new_secret, context="webhook_secret"))
        if method == "api" and row["webhook_secret"]:
            # No longer a webhook: drop the secret.
            updates.append("webhook_secret = NULL")
        if method == "webhook" and row["token_hash"]:
            # Webhook-only: the API token must stop working.
            auth.unregister_integration_token(row["token_hash"])
            updates.append("token_hash = NULL")
            updates.append("last_used_at = NULL")
        if updates:
            updates.append("updated_at = datetime('now')")
            params.append(connection_id)
            conn.execute(
                f"UPDATE integration_connections SET {', '.join(updates)}"
                " WHERE id = ?",
                params,
            )
        result = _row_to_connection(_fetch(conn, connection_id))
        if new_secret:
            result["webhook_secret"] = new_secret
        if "enabled" in fields:
            auth.audit(
                "integration_enabled" if payload.enabled
                else "integration_disabled",
                db.current_user_id(), auth.client_ip(request),
                detail=f"connection:{connection_id}")
        changed = sorted(fields - {"enabled"})
        if changed:
            # Field names only, never values or secrets.
            auth.audit(
                "integration_updated", db.current_user_id(),
                auth.client_ip(request),
                detail=f"connection:{connection_id} fields:{','.join(changed)}")
        return result


@router.delete("/connections/{connection_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_connection(connection_id: int, request: Request):
    from fastapi import Response

    with get_connection() as conn:
        row = _fetch(conn, connection_id)
        old_hash = row["token_hash"]
        conn.execute(
            "DELETE FROM integration_connections WHERE id = ?",
            (connection_id,),
        )
    auth.unregister_integration_token(old_hash)
    auth.audit("integration_deleted", db.current_user_id(),
               auth.client_ip(request), detail=f"connection:{connection_id}")
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/connections/{connection_id}/token")
def rotate_token(connection_id: int, request: Request) -> dict:
    with get_connection() as conn:
        row = _fetch(conn, connection_id)
        if row["method"] not in ("api", "both"):
            raise HTTPException(
                status_code=422, detail="Webhook-only connection has no API token."
            )
        auth.unregister_integration_token(row["token_hash"])
        token = _issue_token(conn, connection_id)
    auth.audit("integration_token_rotated", db.current_user_id(),
               auth.client_ip(request), detail=f"connection:{connection_id}")
    return {"token": token}


@router.delete("/connections/{connection_id}/token")
def revoke_token(connection_id: int, request: Request) -> dict:
    with get_connection() as conn:
        row = _fetch(conn, connection_id)
        auth.unregister_integration_token(row["token_hash"])
        conn.execute(
            "UPDATE integration_connections SET token_hash = NULL,"
            " last_used_at = NULL, updated_at = datetime('now') WHERE id = ?",
            (connection_id,),
        )
    auth.audit("integration_token_revoked", db.current_user_id(),
               auth.client_ip(request), detail=f"connection:{connection_id}")
    return {"token_set": False}


def _authenticate(conn, token: Optional[str]):
    """Find the connection for a token. Off connections get 403."""
    if not token:
        raise HTTPException(status_code=401, detail="Token is required.")
    given = hashlib.sha256(token.encode("utf-8")).hexdigest()
    rows = conn.execute(
        "SELECT * FROM integration_connections WHERE token_hash IS NOT NULL"
    ).fetchall()
    for row in rows:
        if hmac.compare_digest(given, row["token_hash"]):
            if not row["enabled"] or row["method"] not in ("api", "both"):
                # Same answer as a wrong token: do not reveal whether
                # the token exists but the connection is off.
                raise HTTPException(status_code=401, detail="Token is not valid.")
            conn.execute(
                "UPDATE integration_connections SET last_used_at = ?"
                " WHERE id = ?",
                (clock.now_jst().isoformat(), row["id"]),
            )
            return row
    raise HTTPException(status_code=401, detail="Token is not valid.")


@router.get("/data")
def read_data(x_integration_token: Optional[str] = Header(default=None)) -> dict:
    with get_connection() as conn:
        row = _authenticate(conn, x_integration_token)
        scopes = json.loads(row["scopes"] or "[]")
        data: dict = {}
        if "deadlines" in scopes:
            rows = conn.execute(
                "SELECT id, title, due_at, status FROM assignments"
                " ORDER BY due_at ASC, id ASC"
            ).fetchall()
            data["deadlines"] = [dict(item) for item in rows]
        if "todo_status" in scopes:
            rows = conn.execute(
                "SELECT status, COUNT(*) AS count FROM assignments"
                " GROUP BY status"
            ).fetchall()
            data["todo_status"] = {item[0]: item[1] for item in rows}
        if "study_logs" in scopes:
            rows = conn.execute(
                "SELECT started_at, ended_at, minutes FROM study_logs"
                " ORDER BY started_at DESC, id DESC LIMIT 100"
            ).fetchall()
            data["study_logs"] = [dict(item) for item in rows]
        if "focus_mode" in scopes:
            from app.integrations.focus_lock import session_payload

            row = conn.execute(
                "SELECT * FROM focus_sessions WHERE status = 'active'"
                " ORDER BY id ASC LIMIT 1"
            ).fetchone()
            data["focus_mode"] = (
                {"active": True, "session": session_payload(row)}
                if row is not None
                else {"active": False, "session": None}
            )
    return data


class SubmissionCheck(BaseModel):
    assignment_id: int
    submitted: bool


@router.post("/submission-check")
def write_submission_check(
    payload: SubmissionCheck,
    x_integration_token: Optional[str] = Header(default=None),
) -> dict:
    """Write back a submission check result.

    submitted=true marks the assignment done. submitted=false leaves
    the status as it is. Needs the submission_check scope.
    """
    with get_connection() as conn:
        row = _authenticate(conn, x_integration_token)
        scopes = json.loads(row["scopes"] or "[]")
        if "submission_check" not in scopes:
            raise HTTPException(
                status_code=403, detail="submission_check scope is not allowed."
            )
        assignment = conn.execute(
            "SELECT id, status FROM assignments WHERE id = ?",
            (payload.assignment_id,),
        ).fetchone()
        if assignment is None:
            raise HTTPException(status_code=404, detail="TODO not found.")
        if payload.submitted and assignment["status"] != "done":
            conn.execute(
                "UPDATE assignments SET status = 'done',"
                " updated_at = datetime('now') WHERE id = ?",
                (payload.assignment_id,),
            )
        current = conn.execute(
            "SELECT status FROM assignments WHERE id = ?",
            (payload.assignment_id,),
        ).fetchone()[0]
    auth.audit("integration_submission_check", db.current_user_id(),
               detail=f"connection:{row['id']}")
    return {"assignment_id": payload.assignment_id, "status": current}


class FocusLockReport(BaseModel):
    session_id: int
    locked: bool


@router.post("/focus-lock")
def report_focus_lock(
    payload: FocusLockReport,
    x_integration_token: Optional[str] = Header(default=None),
) -> dict:
    """Report whether the external side locked the device (PR-15).

    PIN keeping and app restriction happen on the external side.
    This only records the reported state for display. It never
    changes the unlock rule, which stays in the app. Needs the
    focus_mode scope, and the connection must be on.
    """
    with get_connection() as conn:
        row = _authenticate(conn, x_integration_token)
        try:
            scopes = json.loads(row["scopes"] or "[]")
        except (ValueError, TypeError):
            scopes = []
        if not isinstance(scopes, list) or "focus_mode" not in scopes:
            raise HTTPException(
                status_code=403, detail="focus_mode scope is not allowed."
            )
        session = conn.execute(
            "SELECT status FROM focus_sessions WHERE id = ?",
            (payload.session_id,),
        ).fetchone()
        if session is None:
            raise HTTPException(status_code=404, detail="Focus session not found.")
        if payload.locked and session["status"] != "active":
            # A late "locked" report must not mark a finished
            # session as locked. An unlock acknowledgement is fine.
            raise HTTPException(
                status_code=409, detail="Focus session is not active."
            )
        # The active check is part of the UPDATE, so a session that
        # finishes at the same moment cannot be marked locked.
        guard = " AND status = 'active'" if payload.locked else ""
        cursor = conn.execute(
            "UPDATE focus_sessions SET external_locked = ?,"
            f" external_lock_updated_at = ? WHERE id = ?{guard}",
            (
                1 if payload.locked else 0,
                clock.now_jst().isoformat(),
                payload.session_id,
            ),
        )
        if cursor.rowcount == 0:
            raise HTTPException(
                status_code=409, detail="Focus session is not active."
            )
    auth.audit("integration_focus_lock", db.current_user_id(),
               detail=f"connection:{row['id']}")
    return {"session_id": payload.session_id, "locked": payload.locked}
