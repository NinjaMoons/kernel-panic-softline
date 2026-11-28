"""Deliver one manager reply into the client session that asked.

The support OperatorCommand supplies request id, revision and reply text.
Troubleshooting Facts stay in the support resolver and are not a license model.
A reply to this client is separate from publishing shared help.
"""

from dataclasses import dataclass, field
from datetime import datetime
from functools import lru_cache
from hashlib import sha256
import json
from uuid import UUID

from pydantic import Field

from backend.intent import fold
from backend.support_workflow.models import OperatorCommand
from backend.support_workflow.resolver import InvalidTransition, RevisionConflict

from .document_sources import CORPUS, REVISION
from .decision import CAPABILITY_LABELS
from .journal import ConsultationJournal, _sources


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
_CATALOG_GAPS = CAPABILITY_LABELS | {
    "цена", "валюта", "наличие", "поставка", "ОС", "тип лицензии", "срок лицензии",
    "число пользователей", "число устройств", "единица для выбранного количества",
    "противоречивые сведения о единице цены",
}


class SoftlineOperatorCommand(OperatorCommand):
    active_seconds: int | None = Field(default=None, strict=True, ge=0, le=86_400)


def _setup_reply_timing(db):
    db.execute("""CREATE TABLE IF NOT EXISTS softline_manager_reply_timing (
        event_id TEXT PRIMARY KEY, case_id TEXT NOT NULL, action_number INTEGER NOT NULL,
        revision INTEGER NOT NULL, waiting_seconds INTEGER NOT NULL, active_seconds INTEGER,
        UNIQUE(case_id, action_number))""")
    # Journal storage is also used without foreign_keys enabled. Erasure, retention and
    # max-entry purges all delete the source rows in this same transaction.
    db.execute("""CREATE TRIGGER IF NOT EXISTS softline_remove_reply_timing AFTER DELETE ON softline_journal
        BEGIN DELETE FROM softline_manager_reply_timing WHERE event_id=OLD.event_id OR case_id=OLD.event_id; END""")


def _timing(db, case_id, actions):
    count, seconds = db.execute("""SELECT COUNT(active_seconds), SUM(active_seconds)
        FROM softline_manager_reply_timing WHERE case_id=? AND action_number<=?""", (case_id, actions)).fetchone()
    complete = bool(actions and count == actions)
    coverage = "all_replies_timed" if complete else "some_replies_timed" if count else "unmeasured"
    return {"active_seconds": seconds if complete else None, "observed_active_seconds": seconds,
            "timed_actions": count, "timing_coverage": coverage}


@dataclass
class _OpenGap:
    oldest_case: str
    count: int = 0
    dialogs: set = field(default_factory=set)


def _catalog_origins(raw):
    origins = {}
    for source in _sources(json.loads(raw)):
        sku, revision, url = source["offer_id"], source["revision"], source["url"]
        if sku and revision and url and url.startswith("https://store.softline.ru/"):
            origins.setdefault(sku, set()).add((revision, url))
    return {sku: next(iter(sources)) for sku, sources in origins.items() if len(sources) == 1}


def _ensure(db):
    db.execute(_CASE_SCHEMA)
    # The journal can evict an event through erasure, retention or its row cap.
    db.execute("""CREATE TRIGGER IF NOT EXISTS softline_manager_case_expire
                  AFTER DELETE ON softline_journal
                  BEGIN DELETE FROM softline_manager_cases WHERE case_id=OLD.event_id; END""")
    db.execute("""DELETE FROM softline_manager_cases WHERE NOT EXISTS
                  (SELECT 1 FROM softline_journal j WHERE j.event_id=softline_manager_cases.case_id)""")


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
        if body.get("outcome") == "manager_reply" or (body.get("telemetry") or {}).get("mode") == "owner_case_status":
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


def _card(row, body, case, document_status: str, timing: dict) -> dict:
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
        **timing,
        "zero_touch": False,
    }


def _metrics(case, event, timing, *, replayed: bool) -> dict:
    return {
        "event_id": event["event_id"],
        "session_id": event["session_id"],
        "answer": event["answer"],
        "revision": case["revision"],
        "human_actions": case["human_actions"],
        "corrections": case["corrections"],
        "waiting_seconds": case["waiting_seconds"],
        **timing,
        "zero_touch": False,
        "replayed": replayed,
    }


class ManagerCases:
    """Owner-scoped case around one journal request. The journal supplies the clock."""

    def __init__(self, journal: ConsultationJournal):
        self.journal = journal
        with journal._db(write=True) as db:
            _ensure(db)
            _setup_reply_timing(db)

    def repeated_catalog_gaps(self, offset=0, limit=20):
        """Counts over current open cases, never clients' questions, terms, answers or values."""
        groups = {}
        origins_for = lru_cache(maxsize=256)(_catalog_origins)
        with self.journal._db() as db:
            rows = db.execute("""
                SELECT j.event_id, j.owner_hash, j.session_id,
                       json_extract(j.payload, '$._manager_context') AS context,
                       (SELECT json_group_array(json_object(
                          'offer_id', json_extract(source.value, '$.offer_id'),
                          'url', json_extract(source.value, '$.url'),
                          'revision', json_extract(source.value, '$.revision')))
                        FROM json_each(j.payload, '$.sources') source WHERE source.type='object') AS sources
                FROM softline_journal j
                LEFT JOIN softline_manager_cases c ON c.case_id=j.event_id
                WHERE j.created_at>=? AND c.reply_request_id IS NULL
                  AND json_extract(j.payload,'$.outcome')='manager_request'
                  AND json_type(j.payload,'$._manager_context')='object'
                ORDER BY j.number
            """, (self.journal._cutoff(self.journal.clock()),))
            for row in rows:
                context = json.loads(row["context"])
                # Revalidate old entries once per source set for this request.
                for sku, (revision, url) in origins_for(row["sources"]).items():
                    fields = context.get(sku)
                    if not isinstance(fields, list):
                        continue
                    for field in {f for f in fields if isinstance(f, str) and f in _CATALOG_GAPS}:
                        key = (sku, field, revision, url)
                        if key not in groups:
                            groups[key] = _OpenGap(row["event_id"])
                        group = groups[key]
                        group.count += 1
                        group.dialogs.add((row["owner_hash"], row["session_id"]))
        repeated = [{"offer_id": sku, "field": field, "catalog_revision": revision, "case_id": group.oldest_case,
                     "open_cases": group.count, "dialogs": len(group.dialogs)}
                    for (sku, field, revision, _), group in groups.items() if len(group.dialogs) >= 2]
        repeated.sort(key=lambda g: (-g["dialogs"], -g["open_cases"], g["offer_id"], g["field"],
                                     g["catalog_revision"], g["case_id"]))
        return {"groups": repeated[offset:offset + limit], "total": len(repeated)}

    def open(self, event_id: UUID) -> dict:
        with self.journal._db(write=True) as db:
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
            timing = _timing(db, row["event_id"], case["human_actions"])
        return _card(row, body, case, _document_status(body.get("sources")), timing)

    def reply(self, event_id: UUID, command: OperatorCommand) -> dict:
        if command.action != "reply":
            raise InvalidTransition("Для этой сессии доступен только ответ клиенту.")
        with self.journal._db(write=True) as db:
            row, body = _load_event(self.journal, db, event_id)
            case = db.execute(
                "SELECT * FROM softline_manager_cases WHERE case_id=?", (row["event_id"],),
            ).fetchone()
            if case is None:
                raise RevisionConflict("Сначала откройте карточку обращения.")
            request_id = str(command.request_id)
            active = getattr(command, "active_seconds", None)
            prior = db.execute("""SELECT t.* FROM softline_journal j
                LEFT JOIN softline_manager_reply_timing t ON t.event_id=j.event_id
                WHERE j.owner_hash=? AND j.session_id=? AND j.request_id=?""",
                (row["owner_hash"], row["session_id"], request_id)).fetchone()
            if prior is not None or case["reply_request_id"] == request_id:
                if prior is None:
                    raise RevisionConflict("Сохранённый ответ больше недоступен.")
                if prior["case_id"] is None:
                    if case["reply_request_id"] != request_id or active is not None:
                        raise RevisionConflict("Запрос уже использован.")
                    receipt_case = case  # Pre-timer deployments kept only the latest case counters.
                else:
                    if (prior["case_id"] != row["event_id"] or active != prior["active_seconds"] or
                            command.revision != prior["revision"] - 1):
                        raise RevisionConflict("Запрос уже использован с другими параметрами.")
                    receipt_case = {"revision": prior["revision"], "human_actions": prior["action_number"],
                                    "corrections": prior["action_number"] - 1, "waiting_seconds": prior["waiting_seconds"]}
                event = self.journal._append(
                    db, row["owner_hash"], row["session_id"], command.request_id, body.get("question") or "",
                    _reply_result(body, command.text, row["session_id"]),
                    "manager_reply",
                    _carried_continuation(self.journal, db, row["owner_hash"], row["session_id"]),
                )
                timing = _timing(db, row["event_id"], receipt_case["human_actions"])
                return _metrics(receipt_case, event, timing, replayed=True)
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
            if not db.execute("SELECT 1 FROM softline_journal WHERE event_id=?", (row["event_id"],)).fetchone():
                raise RevisionConflict("Обращение больше не помещается в журнал. Обновите очередь.")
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
            db.execute("""INSERT INTO softline_manager_reply_timing
                (event_id,case_id,action_number,revision,waiting_seconds,active_seconds) VALUES(?,?,?,?,?,?)""",
                (event["event_id"], row["event_id"], case["human_actions"], case["revision"], waiting, active))
            timing = _timing(db, row["event_id"], case["human_actions"])
        return _metrics(case, event, timing, replayed=False)
