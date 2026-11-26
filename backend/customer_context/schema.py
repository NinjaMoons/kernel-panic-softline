SCHEMA = """
CREATE TABLE IF NOT EXISTS cc_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS cc_organizations (
    id TEXT PRIMARY KEY,
    legal_name TEXT NOT NULL,
    tax_id TEXT,
    created_at TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS cc_org_tax
    ON cc_organizations(tax_id) WHERE tax_id IS NOT NULL;

CREATE TABLE IF NOT EXISTS cc_contacts (
    id TEXT PRIMARY KEY,
    display_name TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS cc_memberships (
    contact_id TEXT NOT NULL REFERENCES cc_contacts(id),
    organization_id TEXT NOT NULL REFERENCES cc_organizations(id),
    role TEXT NOT NULL,
    branch_key TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (contact_id, organization_id)
);

CREATE TABLE IF NOT EXISTS cc_cases (
    id TEXT PRIMARY KEY,
    organization_id TEXT NOT NULL REFERENCES cc_organizations(id),
    branch_key TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL,
    stage TEXT NOT NULL,
    revision INTEGER NOT NULL,
    goal TEXT,
    opened_by TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS cc_participants (
    case_id TEXT NOT NULL REFERENCES cc_cases(id),
    contact_id TEXT NOT NULL REFERENCES cc_contacts(id),
    role TEXT NOT NULL,
    revoked_at TEXT,
    PRIMARY KEY (case_id, contact_id)
);

CREATE TABLE IF NOT EXISTS cc_principals (
    owner_hash TEXT PRIMARY KEY,
    contact_id TEXT NOT NULL UNIQUE REFERENCES cc_contacts(id)
);

CREATE TABLE IF NOT EXISTS cc_session_links (
    case_id TEXT NOT NULL REFERENCES cc_cases(id),
    session_id TEXT NOT NULL,
    linked_by TEXT NOT NULL,
    created_at TEXT NOT NULL,
    owner_hash TEXT NOT NULL,
    PRIMARY KEY (case_id, session_id)
);

CREATE TABLE IF NOT EXISTS cc_order_refs (
    id TEXT PRIMARY KEY,
    case_id TEXT NOT NULL REFERENCES cc_cases(id),
    session_id TEXT NOT NULL,
    order_revision INTEGER,
    quote_version INTEGER,
    superseded_quote_version INTEGER,
    source TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS cc_channels (
    id TEXT PRIMARY KEY,
    case_id TEXT NOT NULL REFERENCES cc_cases(id),
    contact_id TEXT NOT NULL REFERENCES cc_contacts(id),
    kind TEXT NOT NULL,
    address TEXT NOT NULL,
    status TEXT NOT NULL,
    bound_at TEXT NOT NULL,
    revoked_at TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS cc_channel_active
    ON cc_channels(kind, address) WHERE status = 'active';

CREATE TABLE IF NOT EXISTS cc_challenges (
    id TEXT PRIMARY KEY,
    case_id TEXT NOT NULL REFERENCES cc_cases(id),
    contact_id TEXT NOT NULL REFERENCES cc_contacts(id),
    channel_kind TEXT NOT NULL,
    address TEXT NOT NULL,
    token_hash TEXT NOT NULL UNIQUE,
    expires_at TEXT NOT NULL,
    used_at TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS cc_threads (
    id TEXT PRIMARY KEY,
    case_id TEXT NOT NULL REFERENCES cc_cases(id),
    channel_kind TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS cc_messages (
    id TEXT PRIMARY KEY,
    case_id TEXT NOT NULL REFERENCES cc_cases(id),
    thread_id TEXT NOT NULL,
    channel_kind TEXT NOT NULL,
    actor_id TEXT,
    direction TEXT NOT NULL,
    external_id TEXT,
    body TEXT NOT NULL,
    trust TEXT NOT NULL,
    flags TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    UNIQUE (case_id, external_id)
);

CREATE TABLE IF NOT EXISTS cc_facts (
    id TEXT PRIMARY KEY,
    case_id TEXT NOT NULL REFERENCES cc_cases(id),
    fact_key TEXT NOT NULL,
    status TEXT NOT NULL,
    value_json TEXT NOT NULL,
    source_kind TEXT NOT NULL,
    source_id TEXT NOT NULL,
    revision INTEGER NOT NULL,
    supersedes TEXT,
    confidence TEXT NOT NULL,
    valid_from TEXT NOT NULL,
    valid_to TEXT,
    created_by TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS cc_conflicts (
    id TEXT PRIMARY KEY,
    case_id TEXT NOT NULL REFERENCES cc_cases(id),
    fact_key TEXT NOT NULL,
    left_fact_id TEXT NOT NULL,
    right_fact_id TEXT NOT NULL,
    status TEXT NOT NULL,
    resolution TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS cc_proposals (
    id TEXT PRIMARY KEY,
    case_id TEXT NOT NULL REFERENCES cc_cases(id),
    kind TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    status TEXT NOT NULL,
    source_message_id TEXT,
    idempotency_key TEXT,
    core_status TEXT,
    instruction TEXT,
    created_at TEXT NOT NULL,
    actor_id TEXT,
    expected_quote INTEGER,
    expected_revision INTEGER,
    command_json TEXT
);

CREATE TABLE IF NOT EXISTS cc_followups (
    id TEXT PRIMARY KEY,
    case_id TEXT NOT NULL REFERENCES cc_cases(id),
    reason TEXT NOT NULL,
    status TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS cc_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    case_id TEXT,
    actor_id TEXT,
    kind TEXT NOT NULL,
    detail TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS cc_idempotency (
    scope TEXT NOT NULL,
    key TEXT NOT NULL,
    fingerprint TEXT NOT NULL,
    result_json TEXT NOT NULL,
    PRIMARY KEY (scope, key)
);

CREATE TABLE IF NOT EXISTS cc_outbox (
    id TEXT PRIMARY KEY,
    case_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    status TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS cc_external (
    system TEXT NOT NULL,
    external_id TEXT NOT NULL,
    organization_id TEXT,
    case_id TEXT,
    PRIMARY KEY (system, external_id)
);

CREATE TABLE IF NOT EXISTS cc_quarantine (
    id TEXT PRIMARY KEY,
    external_id TEXT NOT NULL UNIQUE,
    reason TEXT NOT NULL,
    from_address TEXT NOT NULL,
    body_hash TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS cc_questions (
    id TEXT PRIMARY KEY,
    case_id TEXT NOT NULL REFERENCES cc_cases(id),
    text TEXT NOT NULL,
    status TEXT NOT NULL,
    source_message_id TEXT,
    created_at TEXT NOT NULL
);
"""


def _add_column(connection, table: str, column: str, definition: str) -> None:
    found = {row[1] for row in connection.execute(f"PRAGMA table_info({table})")}
    if column not in found:
        connection.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")


def migrate(connection) -> bool:
    connection.executescript(SCHEMA)
    _add_column(connection, "cc_session_links", "owner_hash", "TEXT")
    _add_column(connection, "cc_proposals", "actor_id", "TEXT")
    _add_column(connection, "cc_proposals", "expected_quote", "INTEGER")
    _add_column(connection, "cc_proposals", "expected_revision", "INTEGER")
    _add_column(connection, "cc_proposals", "command_json", "TEXT")
    fts = True
    try:
        connection.execute(
            """CREATE VIRTUAL TABLE IF NOT EXISTS cc_messages_fts USING fts5(
                body, message_id UNINDEXED, case_id UNINDEXED, tokenize='unicode61'
            )"""
        )
    except Exception:
        fts = False
    connection.execute(
        "INSERT INTO cc_meta(key, value) VALUES ('schema', '2') ON CONFLICT(key) DO UPDATE SET value='2'"
    )
    connection.execute(
        "INSERT INTO cc_meta(key, value) VALUES ('fts', ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        ("1" if fts else "0",),
    )
    return fts
