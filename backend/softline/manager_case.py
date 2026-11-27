"""Deliver one manager reply into the client session that asked.

The support OperatorCommand supplies request id, revision and reply text.
Troubleshooting Facts stay in the support resolver and are not a license model.
A reply to this client is separate from publishing shared help.
"""

from datetime import datetime
from hashlib import sha256
import json
from uuid import UUID

from backend.intent import fold
from backend.support_workflow.models import OperatorCommand
from backend.support_workflow.resolver import InvalidTransition, RevisionConflict

from .document_sources import CORPUS, REVISION
from .journal import ConsultationJournal


_CASE_SCHEMA = """
CREATE TABLE IF NOT EXISTS softline_manager_cases (
    case_id TEXT PRIMARY KEY,
    owner_hash TEXT NOT NULL,
    session_id TEXT NOT NULL,
    revision INTEGER NOT NULL,
    basis_fingerprint TEXT NOT NULL,
    reply_request_id TEXT,
    human_actions INTEGER NOT NULL DEFAULT 0,
    corrections INTEGER NOT NULL DEFAULT 0,
    waiting_seconds INTEGER
)
"""
_DOCUMENT_URLS = {row["url"] for row in CORPUS}


def _ensure(db):
    db.execute(_CASE_SCHEMA)


def _load_event(journal: ConsultationJournal, db, event_id: UUID):
    row = db.execute(
        "SELECT * FROM softline_journal WHERE event_id=? AND created_at>=?",
        (str(event_id), journal._cutoff(journal.clock())),
    ).fetchone()
    if row is None:
        raise LookupError("Обращение менеджеру не найдено.")
    body = json.loads(row["payload"])
    if body.get("outcome") != "manager_request":
        raise LookupError("Обращение менеджеру не найдено.")
    return row, body


def _basis(journal: ConsultationJournal, db, owner_hash: str, session_id: str) -> str:
    rows = db.execute("""
        SELECT event_id, payload FROM softline_journal
        WHERE owner_hash=? AND session_id=? AND created_at>=?
        ORDER BY number
    """, (owner_hash, session_id, journal._cutoff(journal.clock())))
    parts = []
    for row in rows:
        body = json.loads(row["payload"])
        if body.get("outcome") == "manager_reply":
            continue
        parts.append(f"{row['event_id']}\n{body.get('question')}\n{body.get('answer')}")
    return sha256("\n".join(parts).encode()).hexdigest()


def _document_status(sources) -> str:
    cited = [source for source in sources or [] if isinstance(source, dict) and source.get("url") in _DOCUMENT_URLS]
    if not cited:
        return "none"
    if any(source.get("revision") != REVISION for source in cited):
        return "recheck"
    return "current"


def _carried_continuation(journal: ConsultationJournal, db, owner_hash: str, session_id: str):
    row = db.execute("""
        SELECT payload FROM softline_journal
        WHERE owner_hash=? AND session_id=? AND created_at>=?
        ORDER BY number DESC LIMIT 1
    """, (owner_hash, session_id, journal._cutoff(journal.clock()))).fetchone()
    if row is None:
        return None
    value = json.loads(row["payload"]).get("_continuation")
    return value if isinstance(value, dict) else None


def _reply_result(body: dict, text: str, session_id: str) -> dict:
    return {
        "path": "C", "status": "answered", "answer": text,
        "sources": body.get("sources") or [],
        "actor_role": "manager", "addressee_session_id": session_id,
    }


def _waiting(journal: ConsultationJournal, created_at: str) -> int:
    start = datetime.fromisoformat(created_at)
    current = datetime.fromisoformat(journal.clock())
    return max(0, int((current - start).total_seconds()))


def _card(row, body, case, document_status: str) -> dict:
    sources = body.get("sources") if isinstance(body.get("sources"), list) else []
    context = body.get("_manager_context") or {}
    pending = [f"{offer_id} — {', '.join(fields)}" for offer_id, fields in context.items() if fields]
    verified = []
    for source in sources:
        if not isinstance(source, dict) or not source.get("url") or not source.get("revision"):
            continue
        citation = {"url": source["url"], "revision": source["revision"]}
        if source.get("offer_id") in context:
            citation["offer_id"] = source["offer_id"]
        if citation not in verified:
            verified.append(citation)
    return {
        "case_id": row["event_id"],
        "revision": case["revision"],
        "goal": body.get("question"),
        "conditions": [value for value in (body.get("path"), body.get("status")) if value],
        "verified": verified,
        "options": list(dict.fromkeys([*(body.get("offer_ids") or []), *context])),
        "unresolved": ". ".join(pending) if pending else body.get("question"),
        "prepared_answer": None,
        "next_step": "Ответить этому клиенту. Общая справка записывается отдельно и не переносит суммы и разрешения.",
        "document_status": document_status,
        "human_actions": case["human_actions"],
        "corrections": case["corrections"],
        "waiting_seconds": case["waiting_seconds"],
        "active_seconds": None,
        "zero_touch": False,
    }


def _metrics(case, event, *, replayed: bool) -> dict:
    return {
        "event_id": event["event_id"],
        "session_id": event["session_id"],
        "answer": event["answer"],
        "revision": case["revision"],
        "human_actions": case["human_actions"],
        "corrections": case["corrections"],
        "waiting_seconds": case["waiting_seconds"],
        "active_seconds": None,
        "zero_touch": False,
        "replayed": replayed,
    }


class ManagerCases:
    """Owner-scoped case around one journal request. The journal supplies the clock."""

    def __init__(self, journal: ConsultationJournal):
        self.journal = journal

    def open(self, event_id: UUID) -> dict:
        with self.journal._db(write=True) as db:
            _ensure(db)
            row, body = _load_event(self.journal, db, event_id)
            basis = _basis(self.journal, db, row["owner_hash"], row["session_id"])
            case = db.execute(
                "SELECT * FROM softline_manager_cases WHERE case_id=?", (row["event_id"],),
            ).fetchone()
            if case is None:
                db.execute("""
                    INSERT INTO softline_manager_cases
                        (case_id, owner_hash, session_id, revision, basis_fingerprint, human_actions, corrections)
                    VALUES (?,?,?,?,?,0,0)
                """, (row["event_id"], row["owner_hash"], row["session_id"], 0, basis))
            elif case["basis_fingerprint"] != basis:
                db.execute("""
                    UPDATE softline_manager_cases
                    SET revision=revision+1, basis_fingerprint=?
                    WHERE case_id=?
                """, (basis, row["event_id"]))
            case = db.execute(
                "SELECT * FROM softline_manager_cases WHERE case_id=?", (row["event_id"],),
            ).fetchone()
        return _card(row, body, case, _document_status(body.get("sources")))

    def reply(self, event_id: UUID, command: OperatorCommand) -> dict:
        if command.action != "reply":
            raise InvalidTransition("Для этой сессии доступен только ответ клиенту.")
        with self.journal._db(write=True) as db:
            _ensure(db)
            row, body = _load_event(self.journal, db, event_id)
            case = db.execute(
                "SELECT * FROM softline_manager_cases WHERE case_id=?", (row["event_id"],),
            ).fetchone()
            if case is None:
                raise RevisionConflict("Сначала откройте карточку обращения.")
            request_id = str(command.request_id)
            if case["reply_request_id"] == request_id:
                event = self.journal._append(
                    db, row["owner_hash"], row["session_id"], command.request_id, body.get("question") or "",
                    _reply_result(body, command.text, row["session_id"]),
                    "manager_reply",
                    _carried_continuation(self.journal, db, row["owner_hash"], row["session_id"]),
                )
                return _metrics(case, event, replayed=True)
            if case["revision"] != command.revision:
                raise RevisionConflict("Карточка изменилась. Откройте её заново.")
            basis = _basis(self.journal, db, row["owner_hash"], row["session_id"])
            if basis != case["basis_fingerprint"]:
                raise RevisionConflict("Требования клиента уже изменились. Откройте карточку заново.")
            if _document_status(body.get("sources")) == "recheck" and fold(command.text) == fold(body.get("answer") or ""):
                raise RevisionConflict("Применимый документ изменился. Прежний вывод нужно проверить заново.")
            event = self.journal._append(
                db, row["owner_hash"], row["session_id"], command.request_id, body.get("question") or "",
                _reply_result(body, command.text, row["session_id"]),
                "manager_reply",
                _carried_continuation(self.journal, db, row["owner_hash"], row["session_id"]),
            )
            waiting = _waiting(self.journal, row["created_at"])
            correction = 1 if case["reply_request_id"] else 0
            db.execute("""
                UPDATE softline_manager_cases
                SET revision=revision+1, reply_request_id=?, human_actions=human_actions+1,
                    corrections=corrections+?, waiting_seconds=?
                WHERE case_id=?
            """, (request_id, correction, waiting, row["event_id"]))
            case = db.execute(
                "SELECT * FROM softline_manager_cases WHERE case_id=?", (row["event_id"],),
            ).fetchone()
        return _metrics(case, event, replayed=False)
