"""Optional external lock interface for forced study mode (PR-15).

This app cannot keep a PIN or restrict other apps on the phone.
That part belongs to an external assistant connection, if the user
registers and turns one on. No specific service is assumed.

How it works, using the existing connection base:

- A connection needs the "focus_mode" scope.
- When a focus session starts, completes, or is abandoned, a signed
  webhook event (focus_started / focus_completed / focus_abandoned)
  is sent to enabled webhook connections with that scope. The
  payload has only the session id, planned minutes, start and end
  times, status, assignment id, and event time. Proof text and abandon reasons are not sent.
- The external side can report back whether it locked the device:
  POST /integrations/focus-lock with its token. The app only records
  the reported state; it does not trust it for the unlock rule.
- Reading the current session is also possible through
  GET /integrations/data with the same scope.

Default is off: a new connection is disabled, and a disabled or
unscoped connection receives nothing and can write nothing. When no
connection matches, no data leaves the device at all.
"""

from app.integrations.webhooks import matching_connections, send_to_connections


def focus_targets(conn, event: str) -> list[dict]:
    """Webhook targets for a focus event. Empty means send nothing.

    Call this while the database connection is open, then send after
    closing it, so network I/O does not hold the database.
    """
    return matching_connections(conn, event)


def send_focus_event(targets: list[dict], event: str, payload: dict) -> int:
    if not targets:
        return 0
    try:
        return send_to_connections(targets, event, payload)
    except Exception:
        # The session state is already saved. A broken receiver must
        # not turn a finished start/complete into an error.
        return 0


def session_payload(row) -> dict:
    """The part of a session that may leave the device."""
    return {
        "session_id": row["id"],
        "assignment_id": row["assignment_id"],
        "planned_minutes": row["planned_minutes"],
        "started_at": row["started_at"],
        "ends_at": row["ends_at"],
        "status": row["status"],
    }
