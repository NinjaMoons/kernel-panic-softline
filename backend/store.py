from contextlib import closing, contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3

from .access import AccessMode
from .dataset import Dataset
from .domain import (
    Order, bind_review_basis, calculate_quote, commercial_context, manager_review_pending,
    public_order, standard_estimate,
)
from .metrics import ProviderMeasurement


_automation_center: ContextVar = ContextVar("ik5_automation_center", default=None)


SCHEMA = """
CREATE TABLE IF NOT EXISTS dataset_config (
    singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
    revision TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sessions (
    id TEXT PRIMARY KEY,
    revision INTEGER NOT NULL DEFAULT 0,
    mode TEXT NOT NULL,
    order_state TEXT NOT NULL,
    quote_version INTEGER,
    referred INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS access_config (
    singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
    mode TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS session_owners (
    session_id TEXT PRIMARY KEY REFERENCES sessions(id),
    owner_hash TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY,
    session_id TEXT NOT NULL REFERENCES sessions(id),
    role TEXT NOT NULL,
    text TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY,
    session_id TEXT NOT NULL REFERENCES sessions(id),
    type TEXT NOT NULL,
    detail TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS agent_metrics (
    id INTEGER PRIMARY KEY,
    session_id TEXT NOT NULL REFERENCES sessions(id),
    revision INTEGER NOT NULL,
    mode TEXT NOT NULL,
    agent_ms REAL NOT NULL,
    provider_ms REAL,
    provider_succeeded INTEGER,
    prompt_tokens INTEGER,
    completion_tokens INTEGER,
    estimated_cost_usd TEXT,
    UNIQUE (session_id, revision)
);
CREATE TABLE IF NOT EXISTS quotes (
    session_id TEXT NOT NULL REFERENCES sessions(id),
    version INTEGER NOT NULL,
    payload TEXT NOT NULL,
    PRIMARY KEY (session_id, version)
);
CREATE TABLE IF NOT EXISTS documents (
    session_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    kind TEXT NOT NULL,
    PRIMARY KEY (session_id, version, kind),
    FOREIGN KEY (session_id, version) REFERENCES quotes(session_id, version)
);
CREATE TABLE IF NOT EXISTS requests (
    scope TEXT NOT NULL,
    id TEXT NOT NULL,
    fingerprint TEXT NOT NULL,
    result_id TEXT NOT NULL,
    PRIMARY KEY (scope, id)
);
CREATE TABLE IF NOT EXISTS kb_drafts (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL REFERENCES sessions(id),
    title TEXT NOT NULL,
    body TEXT NOT NULL,
    status TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS messages_session ON messages(session_id, id);
CREATE INDEX IF NOT EXISTS events_session ON events(session_id, id);
"""


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


class Store:
    def __init__(self, path: Path, dataset: Dataset, access_mode: AccessMode = "local"):
        self.path = path
        self.dataset = dataset
        self.access_mode = access_mode

    @contextmanager
    def transaction(self, write=False):
        db = sqlite3.connect(self.path, isolation_level=None, timeout=5)
        db.row_factory = sqlite3.Row
        token = None
        center = getattr(self, "automation", None)
        if center is not None:
            token = _automation_center.set(center)
        try:
            db.execute("PRAGMA foreign_keys = ON")
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            if token is not None:
                _automation_center.reset(token)
            db.close()

    def initialize(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("PRAGMA journal_mode = WAL")
            db.executescript(SCHEMA)
        with self.transaction(write=True) as db:
            row = db.execute("SELECT revision FROM dataset_config WHERE singleton=1").fetchone()
            if row is None:
                if not self.dataset.annual and db.execute("SELECT 1 FROM sessions LIMIT 1").fetchone():
                    raise RuntimeError("Use a separate SQLite file (IK5_DB) for the QA dataset.")
                db.execute("INSERT INTO dataset_config VALUES (1,?)", (self.dataset.revision,))
            elif row["revision"] != self.dataset.revision:
                raise RuntimeError("The dataset has changed. Set IK5_DB to a separate SQLite file.")

            access = db.execute("SELECT mode FROM access_config WHERE singleton=1").fetchone()
            if access is None:
                if self.access_mode == "protected" and db.execute("SELECT 1 FROM sessions LIMIT 1").fetchone():
                    raise RuntimeError("Use a separate SQLite file (IK5_DB) for protected access.")
                db.execute("INSERT INTO access_config VALUES (1,?)", (self.access_mode,))
            elif access["mode"] != self.access_mode:
                raise RuntimeError("The access mode has changed. Set IK5_DB to a separate SQLite file.")


def message(db, session_id: str, role: str, text: str, *, notify=True):
    cursor = db.execute(
        "INSERT INTO messages (session_id,role,text,created_at) VALUES (?,?,?,?)",
        (session_id, role, text, now()),
    )
    center = _automation_center.get()
    if notify and role == "customer" and center is not None:
        center.note_customer_message(db, session_id, int(cursor.lastrowid), text)
    return int(cursor.lastrowid)


def event(db, session_id: str, kind: str, detail: str):
    db.execute(
        "INSERT INTO events (session_id,type,detail,created_at) VALUES (?,?,?,?)",
        (session_id, kind, detail, now()),
    )


def rows(db, query, args=()):
    return [dict(row) for row in db.execute(query, args)]


def record_metrics(
    db, session_id: str, revision: int, mode: str, duration_ms: float,
    provider: ProviderMeasurement | None,
):
    usage = provider.usage if provider is not None else None
    db.execute(
        """INSERT INTO agent_metrics
           (session_id,revision,mode,agent_ms,provider_ms,provider_succeeded,
            prompt_tokens,completion_tokens,estimated_cost_usd)
           VALUES (?,?,?,?,?,?,?,?,?)""",
        (
            session_id, revision, mode, duration_ms,
            provider.elapsed_ms if provider is not None else None,
            provider.succeeded if provider is not None else None,
            usage.prompt_tokens if usage is not None else None,
            usage.completion_tokens if usage is not None else None,
            provider.estimated_cost_usd if provider is not None else None,
        ),
    )


def write_order(db, session, before: Order, after: Order, mode: str, dataset: Dataset):
    session_id = session["id"]
    quote_version = session["quote_version"]
    after = bind_review_basis(before, after, dataset)
    if before != after:
        if quote_version is not None:
            event(db, session_id, "quote_superseded", f"КП версии {quote_version} устарело.")
        quote_version = None
        if quote := calculate_quote(after, dataset):
            quote_version = db.execute(
                "SELECT COALESCE(MAX(version), 0) + 1 FROM quotes WHERE session_id = ?",
                (session_id,),
            ).fetchone()[0]
            db.execute(
                "INSERT INTO quotes VALUES (?,?,?)",
                (session_id, quote_version, json.dumps(quote, ensure_ascii=False)),
            )
            kinds = ["quote"]
            if dataset.payers is None or quote["payer"]:
                kinds.append("invoice")
            db.executemany(
                "INSERT INTO documents VALUES (?,?,?)",
                [(session_id, quote_version, kind) for kind in kinds],
            )
            label = "КП и демо-счёт" if "invoice" in kinds else "КП"
            event(db, session_id, "quote_issued", f"Выпущены {label} версии {quote_version}.")

    review = manager_review_pending(after)
    referred = bool(session["referred"] or review)
    db.execute(
        """UPDATE sessions SET order_state=?, revision=revision+1, mode=?,
           quote_version=?, referred=?, updated_at=? WHERE id=?""",
        (after.model_dump_json(), mode, quote_version, referred, now(), session_id),
    )


def snapshot(db, session, dataset: Dataset, include_events=False):
    session_id = session["id"]
    order = Order.model_validate_json(session["order_state"])
    quote = None
    version = session["quote_version"]
    if version is not None:
        data = db.execute(
            "SELECT payload FROM quotes WHERE session_id=? AND version=?", (session_id, version),
        ).fetchone()[0]
        quote = json.loads(data)
        if "items" not in quote:
            quote["items"] = [{
                "sku": quote.get("sku") or order.sku,
                "name": quote["product"],
                "quantity": quote["quantity"],
                "unit_price": quote["unit_price"],
                "subtotal": quote["subtotal"],
            }]
        quote["version"] = version
        pinned = quote.get("catalog_revision")
        if pinned is not None:
            quote["catalog_fresh"] = pinned == dataset.revision
        quote["documents"] = {"quote": None, "invoice": None}
        for doc in db.execute(
            "SELECT kind FROM documents WHERE session_id=? AND version=?", (session_id, version),
        ):
            kind = doc["kind"]
            quote["documents"][kind] = f"/api/sessions/{session_id}/documents/{version}/{kind}"

    if order.counteroffer is not None:
        status = "offer"
    elif manager_review_pending(order):
        status = "review"
    else:
        status = "ready" if quote else "collecting"
    result = {
        "id": session_id,
        "mode": session["mode"],
        "revision": session["revision"],
        "status": status,
        "order": public_order(order, dataset),
        "standard_estimate": standard_estimate(order, dataset),
        "commercial": commercial_context(order, dataset),
        "quote": quote,
        "messages": rows(
            db, "SELECT role,text,created_at FROM messages WHERE session_id=? ORDER BY id",
            (session_id,),
        ),
    }
    if include_events:
        result["events"] = rows(
            db, "SELECT type,detail,created_at FROM events WHERE session_id=? ORDER BY id",
            (session_id,),
        )
    return result
