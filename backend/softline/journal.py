"""Optional local audit. Call only with an owner obtained from protected Access."""

from collections.abc import Mapping
from contextlib import closing, contextmanager
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
import json
import math
from pathlib import Path
import re
import sqlite3
from urllib.parse import urlsplit
from uuid import UUID, uuid4

from backend.access import digest
from backend.store import now


_EMAIL = re.compile(r"(?<![\w.])[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_PHONE = re.compile(r"(?<!\w)(?:\+7|8|7)[ ().-]*(?:\d[ ().-]*){9}\d(?!\d)")
_LOCAL_PHONE = re.compile(r"(?<!\w)(?:\(\d{3}\)|\d{3})[ .-]+\d{3}[ .-]+\d{2}[ .-]+\d{2}(?!\d)")
_INTERNATIONAL_PHONE = re.compile(r"(?<!\w)\+[1-9](?:[ ().-]*\d){7,14}(?!\d)")
_CARD = re.compile(r"(?<!\d)(?:\d[ -]?){12,18}\d(?!\d)")
_URL = re.compile(r"https?://[^\s<>]+", re.I)
_KEY = re.compile(r"(?<!\w)(?:sk-(?:proj-)?|gh[pousr]_|github_pat_)[\w-]{18,}", re.I)
_BEARER = re.compile(r"\b(?:bearer|basic)\s+[a-z0-9._+/=-]{4,}", re.I)
_HEADER = re.compile(r"\b(?:cookie|set-cookie|authorization)\s*:\s*[^\r\n]+", re.I)
_CREDENTIAL = re.compile(
    r"""\b((?:(?:api[ _-]?key|secret|token|password|парол\w*|токен\w*|ключ API)\s*[:=–—-]\s*"""
    r"""|(?:api[ _-]?key|password|пароль|ключ API)\s+))(?:"[^"\r\n]*"|'[^'\r\n]*'|[^\s,;]+)""",
    re.I,
)
_PEM = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*?(?:-----END [A-Z0-9 ]*PRIVATE KEY-----|\Z)",
    re.I | re.S,
)
_OWNER = re.compile(r"[0-9a-f]{64}")
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_:.-]{0,159}")
_TRUSTED_SOURCES = {"store.softline.ru", "docs.softline.com"}
_PATHS = {"A", "B", "C"}
_ACTORS = {"client", "manager"}
_STATUSES = {"answered", "results", "clarify", "unknown"}
_OUTCOMES = _STATUSES | {"fallback", "error", "manager_request", "manager_reply"}
_TELEMETRY = {
    "mode": {"catalog_rules", "local_model", "model_fallback", "reviewed_knowledge", "question_hint"},
    "model_status": {
        "busy", "cooldown", "timeout", "private_input", "ok", "invalid", "provider_or_schema_error",
        "unverified_plan", "clarify", "unconfirmed",
    },
    "model_action": {"discover", "find_product", "inspect_offer", "clarify"},
    "model_tool": {"discover", "find_product", "inspect_offer"},
}
_SCHEMA = """
CREATE TABLE IF NOT EXISTS softline_journal (
    number INTEGER PRIMARY KEY,
    event_id TEXT NOT NULL UNIQUE,
    owner_hash TEXT NOT NULL,
    session_id TEXT NOT NULL,
    request_id TEXT NOT NULL,
    created_at TEXT NOT NULL,
    fingerprint TEXT NOT NULL,
    payload TEXT NOT NULL,
    UNIQUE(owner_hash, session_id, request_id)
);
CREATE INDEX IF NOT EXISTS softline_journal_age ON softline_journal(created_at);
CREATE INDEX IF NOT EXISTS softline_journal_session ON softline_journal(owner_hash, session_id, number);
CREATE TABLE IF NOT EXISTS softline_journal_erased (
    scope_digest TEXT PRIMARY KEY,
    erased_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS softline_journal_erased_age ON softline_journal_erased(erased_at);
"""


class JournalConflict(ValueError):
    """A request identifier was already used with a different visible event."""


class JournalSessionErased(JournalConflict):
    """The owner cleared this session while it was still usable."""


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _redact(value, limit):
    if not isinstance(value, str):
        return ""
    text = value[:16_000]
    for pattern, replacement in (
        (_PEM, "[credential]"), (_HEADER, "[credential]"), (_URL, "[url]"), (_BEARER, "[credential]"),
        (_CREDENTIAL, r"\1[credential]"), (_KEY, "[credential]"), (_EMAIL, "[email]"),
        (_INTERNATIONAL_PHONE, "[phone]"), (_PHONE, "[phone]"), (_LOCAL_PHONE, "[phone]"), (_CARD, "[number]"),
    ):
        text = pattern.sub(replacement, text)
    return text.replace("\x00", "")[:limit]


def _identifier(value):
    if isinstance(value, str) and _ID.fullmatch(value) and _redact(value, len(value)) == value:
        return value
    return None


def _source_url(value):
    if not isinstance(value, str) or len(value) > 1024:
        return None
    try:
        url = urlsplit(value)
        if (
            url.scheme not in {"http", "https"} or url.netloc.lower() not in _TRUSTED_SOURCES
            or url.path.startswith("//") or any(char in url.path for char in ('%', '@', '\\'))
            or _redact(url.path, len(url.path)) != url.path
        ):
            return None
        return url._replace(query="", fragment="").geturl()
    except ValueError:
        return None


def _enum(value, choices):
    return value if isinstance(value, str) and value in choices else None


def _count(value):
    return value if type(value) is int and 0 <= value <= 10_000_000 else None


def _milliseconds(value):
    if type(value) in (int, float) and 0 <= value <= 3_600_000 and math.isfinite(value):
        return round(value, 3)
    return None


def _cost(value):
    if not isinstance(value, str) or not re.fullmatch(r"\d{1,8}(?:\.\d{1,12})?", value):
        return None
    try:
        return str(Decimal(value))
    except InvalidOperation:
        return None


def _approved_telemetry(raw):
    raw = raw if isinstance(raw, Mapping) else {}
    return {
        **{key: _enum(raw.get(key), choices) for key, choices in _TELEMETRY.items()},
        **{key: _count(raw.get(key)) for key in ("retrieval_calls", "model_calls", "input_tokens", "output_tokens")},
        **{key: _milliseconds(raw.get(key)) for key in ("retrieval_ms", "model_ms", "elapsed_ms")},
        "model": _identifier(raw.get("model")),
        "provider_cost_usd": _cost(raw.get("provider_cost_usd")),
    }


def _sources(raw):
    if not isinstance(raw, list):
        return []
    sources = []
    for source in raw[:12]:
        if not isinstance(source, Mapping):
            continue
        url, revision = _source_url(source.get("url")), _identifier(source.get("revision"))
        if url or revision:
            sources.append({"offer_id": _identifier(source.get("offer_id")), "url": url, "revision": revision})
    return sources


def _event(question, result, outcome):
    result = result if isinstance(result, Mapping) else {}
    telemetry = _approved_telemetry(result.get("telemetry"))
    status = _enum(result.get("status"), _STATUSES)
    if outcome is None:
        outcome = "fallback" if telemetry["mode"] == "model_fallback" else status or "error"
    if _enum(outcome, _OUTCOMES) is None:
        raise ValueError("Unsupported journal outcome")
    offers = result.get("offers")
    ids = (
        [_identifier(row.get("offer_id")) for row in offers[:12] if isinstance(row, Mapping)]
        if isinstance(offers, list) else []
    )
    body = {
        "question": _redact(question, 2000),
        "answer": _redact(result.get("answer"), 3000) or None,
        "path": _enum(result.get("path"), _PATHS),
        "status": status,
        "outcome": outcome,
        "offer_ids": list(dict.fromkeys(value for value in ids if value)),
        "sources": _sources(result.get("sources")),
        "telemetry": telemetry,
    }
    actor = _enum(result.get("actor_role"), _ACTORS)
    addressee = _identifier(result.get("addressee_session_id"))
    if actor and addressee:
        body["actor_role"] = actor
        body["addressee_session_id"] = addressee
    return body


def _scope(owner, session_id):
    if not isinstance(owner, str) or not _OWNER.fullmatch(owner):
        raise ValueError("Journal requires a server-verified owner")
    return digest("softline-journal:" + owner), str(UUID(str(session_id)))


def _erased_scope(owner_hash, session_id):
    return digest(f"softline-journal-erased:{owner_hash}:{session_id}")


def _public(row):
    body = json.loads(row["payload"])
    body.pop("_continuation", None)
    return {
        "event_id": row["event_id"], "session_id": row["session_id"], "request_id": row["request_id"],
        "created_at": row["created_at"], **body,
    }


class ConsultationJournal:
    """An owner-scoped SQLite journal. No auth or manager routes are mounted here."""

    def __init__(self, path: Path, *, retention_days=7, max_entries=5000, clock=now, memory_idle_seconds=None):
        if (
            type(retention_days) is not int or not 1 <= retention_days <= 30
            or type(max_entries) is not int or not 1 <= max_entries <= 100_000
        ):
            raise ValueError("Journal retention limits must be bounded")
        self.path = Path(path)
        self.retention = timedelta(days=retention_days)
        self.max_entries = max_entries
        self.clock = clock
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path, timeout=5)) as db:
            db.executescript(_SCHEMA)
        self.memory = None
        if memory_idle_seconds is not None:
            from .session_memory import SessionMemory
            self.memory = SessionMemory(self, idle_seconds=memory_idle_seconds)
        self.purge()

    @contextmanager
    def _db(self, *, write=False):
        with closing(sqlite3.connect(self.path, timeout=5, isolation_level=None)) as db:
            db.row_factory = sqlite3.Row
            if write:
                db.execute("PRAGMA secure_delete = ON")
                db.execute("BEGIN IMMEDIATE")
            try:
                yield db
            except BaseException:
                if write:
                    db.rollback()
                raise
            else:
                if write:
                    db.commit()

    def _cutoff(self, timestamp):
        return (datetime.fromisoformat(timestamp) - self.retention).isoformat()

    def _purge(self, db, cutoff):
        db.execute("DELETE FROM softline_journal_erased WHERE erased_at < ?", (cutoff,))
        expired = db.execute("DELETE FROM softline_journal WHERE created_at < ?", (cutoff,)).rowcount
        overflow = db.execute("""
            DELETE FROM softline_journal WHERE number IN (
                SELECT number FROM softline_journal ORDER BY number DESC LIMIT -1 OFFSET ?
            )
        """, (self.max_entries,)).rowcount
        from .memory_layers import drop_orphaned_clusters
        drop_orphaned_clusters(db)
        return expired + overflow

    def purge(self):
        with self._db(write=True) as db:
            return self._purge(db, self._cutoff(self.clock()))

    def _append(self, db, owner_hash, session_id, request_id, question, result, outcome, continuation=None):
        request_id = str(UUID(str(request_id)))
        body = _event(question, result, outcome)
        payload = _json({**body, "_continuation": continuation} if continuation is not None else body)
        fingerprint = digest(_json({key: value for key, value in body.items() if key != "telemetry"}))
        timestamp = self.clock()
        cutoff = self._cutoff(timestamp)
        erased = db.execute(
            "SELECT 1 FROM softline_journal_erased WHERE scope_digest = ? AND erased_at >= ?",
            (_erased_scope(owner_hash, session_id), cutoff),
        ).fetchone()
        if erased:
            raise JournalSessionErased("Journal session was erased")
        existing = db.execute("""
            SELECT * FROM softline_journal
            WHERE owner_hash = ? AND session_id = ? AND request_id = ? AND created_at >= ?
        """, (owner_hash, session_id, request_id, cutoff)).fetchone()
        if existing:
            if existing["fingerprint"] != fingerprint:
                raise JournalConflict("Journal request already used")
            return _public(existing)
        db.execute("DELETE FROM softline_journal WHERE created_at < ?", (cutoff,))
        event_id = str(uuid4())
        db.execute("""
            INSERT INTO softline_journal (
                event_id, owner_hash, session_id, request_id, created_at, fingerprint, payload
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
        """, (event_id, owner_hash, session_id, request_id, timestamp, fingerprint, payload))
        self._purge(db, cutoff)
        if self.memory is not None:
            self.memory.enqueue(db, owner_hash, session_id, event_id, timestamp)
        return {"event_id": event_id, "session_id": session_id, "request_id": request_id, "created_at": timestamp, **body}

    def record(self, owner, session_id, request_id, question, result=None, *, outcome=None, continuation=None):
        owner_hash, session_id = _scope(owner, session_id)
        with self._db(write=True) as db:
            return self._append(
                db, owner_hash, session_id, request_id, question, result, outcome, continuation,
            )

    def events(self, owner, session_id, *, limit=50):
        owner_hash, session_id = _scope(owner, session_id)
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("Journal page limit must be between 1 and 100")
        with self._db() as db:
            rows = db.execute("""
                SELECT * FROM softline_journal
                WHERE owner_hash = ? AND session_id = ? AND created_at >= ?
                ORDER BY number DESC LIMIT ?
            """, (owner_hash, session_id, self._cutoff(self.clock()), limit))
            return [_public(row) for row in rows]

    def latest_continuation(self, owner, session_id):
        owner_hash, session_id = _scope(owner, session_id)
        with self._db() as db:
            latest = db.execute("""
                SELECT event_id, payload FROM softline_journal
                WHERE owner_hash = ? AND session_id = ? AND created_at >= ?
                ORDER BY number DESC LIMIT 1
            """, (owner_hash, session_id, self._cutoff(self.clock()))).fetchone()
        if latest is None:
            return None
        continuation = json.loads(latest["payload"]).get("_continuation")
        return {**continuation, "event_id": latest["event_id"]} if isinstance(continuation, dict) else None

    def erase_session(self, owner, session_id):
        owner_hash, session_id = _scope(owner, session_id)
        scope = _erased_scope(owner_hash, session_id)
        timestamp = self.clock()
        with self._db(write=True) as db:
            db.execute("DELETE FROM softline_journal_erased WHERE erased_at < ?", (self._cutoff(timestamp),))
            saved = db.execute(
                "SELECT 1 FROM softline_journal_erased WHERE scope_digest = ?", (scope,),
            ).fetchone()
            if not saved:
                if db.execute("SELECT COUNT(*) FROM softline_journal_erased").fetchone()[0] >= self.max_entries:
                    raise sqlite3.OperationalError("Journal erase markers are at capacity")
                db.execute("INSERT INTO softline_journal_erased VALUES (?, ?)", (scope, timestamp))
            deleted = db.execute(
                "DELETE FROM softline_journal WHERE owner_hash = ? AND session_id = ?",
                (owner_hash, session_id),
            ).rowcount
            from .memory_layers import drop_orphaned_clusters
            drop_orphaned_clusters(db)
            return deleted

    def recent(self, *, limit=50):
        """Read redacted recent events after the caller checks manager access."""
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("Journal page limit must be between 1 and 100")
        with self._db() as db:
            rows = db.execute("""
                SELECT * FROM softline_journal WHERE created_at >= ?
                ORDER BY number DESC LIMIT ?
            """, (self._cutoff(self.clock()), limit))
            return [_public(row) for row in rows]

    def manager_event(self, event_id: UUID):
        """Read one retained event after manager authorization by the caller."""
        with self._db() as db:
            row = db.execute(
                "SELECT * FROM softline_journal WHERE event_id=? AND created_at>=?",
                (str(event_id), self._cutoff(self.clock())),
            ).fetchone()
            return _public(row) if row else None
