CREATE TABLE IF NOT EXISTS subjects (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    code TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS assignments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    subject_id INTEGER REFERENCES subjects(id) ON DELETE SET NULL,
    title TEXT NOT NULL,
    due_at TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'not_started'
        CHECK (status IN ('not_started', 'working', 'waiting_check', 'done')),
    estimated_minutes INTEGER,
    description TEXT,
    parent_assignment_id INTEGER REFERENCES assignments(id) ON DELETE SET NULL,
    source TEXT NOT NULL DEFAULT 'manual',
    external_id TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (source, external_id)
);

CREATE TABLE IF NOT EXISTS study_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    subject_id INTEGER REFERENCES subjects(id) ON DELETE SET NULL,
    assignment_id INTEGER REFERENCES assignments(id) ON DELETE SET NULL,
    started_at TEXT NOT NULL,
    ended_at TEXT,
    minutes INTEGER,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS notifications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    assignment_id INTEGER REFERENCES assignments(id) ON DELETE CASCADE,
    kind TEXT NOT NULL,
    title TEXT,
    body TEXT,
    scheduled_at TEXT NOT NULL,
    sent_at TEXT,
    read_at TEXT,
    dedupe_key TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (assignment_id, kind, scheduled_at)
);

CREATE INDEX IF NOT EXISTS idx_assignments_due_at ON assignments(due_at);
CREATE INDEX IF NOT EXISTS idx_assignments_status ON assignments(status);
CREATE INDEX IF NOT EXISTS idx_study_logs_started_at ON study_logs(started_at);
CREATE INDEX IF NOT EXISTS idx_notifications_scheduled_at ON notifications(scheduled_at);

-- Only one running timer (ended_at IS NULL) at a time.
CREATE UNIQUE INDEX IF NOT EXISTS idx_study_logs_one_running
    ON study_logs ((1)) WHERE ended_at IS NULL;

-- App settings as JSON values. Secrets (API keys) do not go here
-- through the settings API; see backend/app/settings.py. The BYOK
-- API key row written by app/ai.py holds an encrypted value only.
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);

-- External assistant connections. Many connections can be registered.
-- Each one has its own token (SHA-256 hash only), scopes, and on/off
-- switch. webhook_secret is AES-256-GCM encrypted (app/security.py).
-- Default is off. This table is never exported: it holds secrets.
CREATE TABLE IF NOT EXISTS integration_connections (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    method TEXT NOT NULL DEFAULT 'api'
        CHECK (method IN ('api', 'webhook', 'both')),
    enabled INTEGER NOT NULL DEFAULT 0,
    scopes TEXT NOT NULL DEFAULT '[]',
    token_hash TEXT,
    webhook_url TEXT,
    webhook_secret TEXT,
    last_used_at TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);

-- One syllabus per subject (phase 2 add-on). Text is pasted by the
-- user or extracted from an attached text/PDF file.
CREATE TABLE IF NOT EXISTS syllabi (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    subject_id INTEGER NOT NULL UNIQUE REFERENCES subjects(id) ON DELETE CASCADE,
    raw_text TEXT NOT NULL DEFAULT '',
    grading_text TEXT NOT NULL DEFAULT '',
    schedule_text TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);

-- Grade items per subject (PR-11). earned_points NULL = not scored yet.
CREATE TABLE IF NOT EXISTS grade_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    subject_id INTEGER NOT NULL REFERENCES subjects(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    weight_percent REAL NOT NULL CHECK (weight_percent > 0),
    max_points REAL NOT NULL DEFAULT 100 CHECK (max_points > 0),
    earned_points REAL,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);

-- Job hunting deadlines (PR-12).
CREATE TABLE IF NOT EXISTS job_applications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    company_name TEXT NOT NULL,
    stage TEXT NOT NULL DEFAULT 'entry'
        CHECK (stage IN ('entry', 'screening', 'test', 'interview',
                         'final_interview', 'offer', 'other')),
    title TEXT NOT NULL,
    due_at TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'not_started'
        CHECK (status IN ('not_started', 'working', 'waiting_check', 'done')),
    estimated_minutes INTEGER,
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_job_applications_due_at
    ON job_applications(due_at);

-- Forced study mode sessions (PR-15). The app keeps the state and
-- the unlock rule (planned time passed + progress proof recorded).
-- PIN keeping and restricting other apps are outside the app: they
-- are done by an external assistant connection, if the user turns
-- one on. external_locked is what that connection last reported.
CREATE TABLE IF NOT EXISTS focus_sessions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    assignment_id INTEGER REFERENCES assignments(id) ON DELETE SET NULL,
    planned_minutes INTEGER NOT NULL CHECK (planned_minutes > 0),
    started_at TEXT NOT NULL,
    ends_at TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'active'
        CHECK (status IN ('active', 'completed', 'abandoned')),
    proof_text TEXT,
    proof_at TEXT,
    abandon_reason TEXT,
    external_locked INTEGER,
    external_lock_updated_at TEXT,
    finished_at TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

-- Only one active focus session at a time.
CREATE UNIQUE INDEX IF NOT EXISTS idx_focus_sessions_one_active
    ON focus_sessions ((1)) WHERE status = 'active';
