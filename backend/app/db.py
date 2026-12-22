import contextvars
import os
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

DB_PATH = Path(os.environ.get("DATABASE_PATH", "data/app.db"))

# Database files hold private data; make everything this process
# creates owner-only by default (DB, WAL/SHM, key file, exports).
os.umask(0o077)

# Per-user database isolation. The auth middleware sets these for the
# current request; when unset (local single-user mode, scripts, and
# existing tests) every connection uses the legacy DB_PATH file.
_current_db_path: contextvars.ContextVar[Path | None] = contextvars.ContextVar(
    "current_db_path", default=None
)
_current_user_id: contextvars.ContextVar[int | None] = contextvars.ContextVar(
    "current_user_id", default=None
)


def data_dir() -> Path:
    return DB_PATH.parent


def auth_db_path() -> Path:
    return DB_PATH.parent / "auth.db"


def user_db_path(user_id: int) -> Path:
    # user_id is a server-generated integer; never build this path
    # from user input, so path traversal is not possible here.
    return DB_PATH.parent / "users" / f"{int(user_id)}.db"


def current_user_id() -> int | None:
    return _current_user_id.get()


def set_current_user(user_id: int | None):
    """Point get_connection() at one user's DB. Returns reset tokens."""
    if user_id is None:
        return (_current_db_path.set(None), _current_user_id.set(None))
    return (
        _current_db_path.set(user_db_path(user_id)),
        _current_user_id.set(int(user_id)),
    )


def reset_current_user(tokens) -> None:
    _current_db_path.reset(tokens[0])
    _current_user_id.reset(tokens[1])


@contextmanager
def get_connection(path: Path | None = None) -> Iterator[sqlite3.Connection]:
    """Yield a connection, commit on success, and always close it.

    Plain ``with sqlite3.connect(...) as conn`` only commits or rolls
    back; it does not close. This wrapper closes too, so connections
    do not leak until garbage collection.
    """
    target = Path(path) if path is not None else (_current_db_path.get() or DB_PATH)
    target.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(target)
    for suffix in ("", "-wal", "-shm"):
        try:
            os.chmod(str(target) + suffix, 0o600)
        except OSError:
            pass
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=5000")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA secure_delete=ON")
        conn.execute("PRAGMA trusted_schema=OFF")
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


SCHEMA_PATH = Path(__file__).with_name("schema.sql")


def init_db(path: Path | None = None) -> None:
    with get_connection(path) as conn:
        # WAL is persistent in the database file, so set it once here
        # instead of on every connection (it can take a write lock).
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute(
            "CREATE TABLE IF NOT EXISTS app_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)"
        )
        has_logs = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table'"
            " AND name = 'study_logs'"
        ).fetchone()
        if has_logs:
            # Before the one-running-timer index is created: if old data
            # somehow has several running logs, keep the earliest and
            # close the rest at their start time (0 minutes).
            conn.execute(
                "UPDATE study_logs SET ended_at = started_at, minutes = 0"
                " WHERE ended_at IS NULL AND id NOT IN"
                " (SELECT MIN(id) FROM study_logs WHERE ended_at IS NULL)"
            )
        conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
        # The .ics importer is generic now, not Canvas-only. Move old
        # rows to the new source name so re-import does not duplicate.
        conn.execute(
            "UPDATE assignments SET source = 'ics' WHERE source = 'canvas_ics'"
            " AND NOT EXISTS (SELECT 1 FROM assignments AS other"
            " WHERE other.source = 'ics'"
            " AND other.external_id = assignments.external_id)"
        )
        # Column migration for databases made before PR-8.
        columns = {
            row[1] for row in conn.execute("PRAGMA table_info(notifications)")
        }
        for column in ("title", "body", "read_at", "dedupe_key"):
            if column not in columns:
                conn.execute(
                    f"ALTER TABLE notifications ADD COLUMN {column} TEXT"
                )
        # Column migration for databases made before PR-9 (breakdown
        # subtasks link to their parent assignment).
        assignment_columns = {
            row[1] for row in conn.execute("PRAGMA table_info(assignments)")
        }
        if "description" not in assignment_columns:
            conn.execute("ALTER TABLE assignments ADD COLUMN description TEXT")
        if "parent_assignment_id" not in assignment_columns:
            conn.execute(
                "ALTER TABLE assignments ADD COLUMN parent_assignment_id INTEGER"
                " REFERENCES assignments(id) ON DELETE SET NULL"
            )
        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_notifications_dedupe"
            " ON notifications (dedupe_key) WHERE dedupe_key IS NOT NULL"
        )
        conn.execute(
            "INSERT OR REPLACE INTO app_meta (key, value) VALUES ('schema_version', '10')"
        )
