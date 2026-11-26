"""SQLite tables for policy, jobs, cases and alerts. Same file as the app store."""

from backend.store import Store


SCHEMA = """
CREATE TABLE IF NOT EXISTS automation_control (
    tenant_id TEXT PRIMARY KEY,
    kill INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS automation_fence (
    tenant_id TEXT NOT NULL,
    capability_id TEXT NOT NULL,
    fence INTEGER NOT NULL,
    PRIMARY KEY (tenant_id, capability_id)
);
CREATE TABLE IF NOT EXISTS automation_policy (
    tenant_id TEXT NOT NULL,
    capability_id TEXT NOT NULL,
    mode TEXT NOT NULL,
    actor TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (tenant_id, capability_id)
);
CREATE TABLE IF NOT EXISTS automation_audit (
    id INTEGER PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    capability_id TEXT NOT NULL,
    actor TEXT NOT NULL,
    change TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS automation_cases (
    tenant_id TEXT NOT NULL,
    case_id TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    domain TEXT NOT NULL,
    state TEXT NOT NULL,
    next_action TEXT NOT NULL DEFAULT '',
    reason TEXT NOT NULL DEFAULT '',
    body TEXT NOT NULL,
    facts TEXT NOT NULL DEFAULT '{}',
    facts_effect TEXT NOT NULL DEFAULT 'none',
    quality TEXT NOT NULL DEFAULT '{}',
    suggestion TEXT NOT NULL DEFAULT '{}',
    sla TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (tenant_id, case_id),
    UNIQUE (tenant_id, idempotency_key)
);
CREATE TABLE IF NOT EXISTS automation_jobs (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    capability_id TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    status TEXT NOT NULL,
    payload TEXT NOT NULL,
    result TEXT,
    attempts INTEGER NOT NULL DEFAULT 0,
    max_attempts INTEGER NOT NULL DEFAULT 3,
    run_after TEXT NOT NULL,
    lease_owner TEXT,
    lease_until TEXT,
    fence INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (tenant_id, capability_id, idempotency_key)
);
CREATE INDEX IF NOT EXISTS automation_jobs_ready
    ON automation_jobs(status, run_after);
CREATE TABLE IF NOT EXISTS automation_alerts (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    subject_id TEXT NOT NULL,
    dedupe_key TEXT NOT NULL,
    status TEXT NOT NULL,
    body TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE (tenant_id, dedupe_key)
);
"""


def ensure_schema(store: Store) -> None:
    store.path.parent.mkdir(parents=True, exist_ok=True)
    with store.transaction(write=True) as db:
        db.executescript(SCHEMA)
