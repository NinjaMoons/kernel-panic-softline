"""Idempotent consultation turns inside the existing private journal database."""

from dataclasses import dataclass, field
from datetime import datetime, timedelta
import json
import sqlite3
from uuid import UUID, uuid4

from backend.access import digest
from .journal import ConsultationJournal, JournalConflict, JournalSessionErased, _erased_scope, _json, _redact, _scope, saved_receipt


_VISIBLE_TOOLS = frozenset({"search", "read", "check", "draft", "handoff"})
_TABLE = """
CREATE TABLE IF NOT EXISTS softline_request_claims (
    owner_hash TEXT NOT NULL, session_id TEXT NOT NULL, request_id TEXT NOT NULL,
    fingerprint TEXT NOT NULL, token TEXT NOT NULL, created_at TEXT NOT NULL,
    base_event_id TEXT, status TEXT NOT NULL, event_id TEXT, response TEXT, last_tool TEXT,
    PRIMARY KEY (owner_hash, session_id, request_id)
)
"""


def _installed(db):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='softline_request_claims'").fetchone()


def erase_claims(db, owner_hash, session_id):
    if _installed(db):
        db.execute("DELETE FROM softline_request_claims WHERE owner_hash=? AND session_id=?", (owner_hash, session_id))


def purge_claims(db, cutoff):
    if _installed(db):
        db.execute("""DELETE FROM softline_request_claims WHERE created_at < ? OR
                   (event_id IS NOT NULL AND NOT EXISTS (
                       SELECT 1 FROM softline_journal j WHERE j.event_id=softline_request_claims.event_id))""", (cutoff,))


class ClaimConflict(JournalConflict):
    def __init__(self, kind):
        super().__init__(kind)
        self.kind = kind


@dataclass(frozen=True)
class TurnClaim:
    owner_hash: str = field(repr=False)
    session_id: str
    request_id: str
    token: str = field(repr=False)
    base_event_id: str | None
    result: dict | None = field(default=None, repr=False)
    previous_result: dict | None = field(default=None, repr=False)

    @property
    def key(self):
        return self.owner_hash, self.session_id, self.request_id


def _private_response(value):
    from .journal import _source_url, _sources

    def scrub(item):
        if isinstance(item, dict):
            return {key: scrub(field) for key, field in item.items()}
        if isinstance(item, list):
            return [scrub(field) for field in item]
        if isinstance(item, str):
            if item.startswith(("https://", "http://")) and (url := _source_url(item)):
                return url
            return _redact(item, len(item))
        return item

    cleaned = scrub(value)
    if not isinstance(value, dict):
        return cleaned
    cards = {(source["offer_id"], source["url"]) for source in _sources(value.get("sources"))
             if source["offer_id"] and source["url"] and source["revision"]}
    for key in ("sources", "offers"):
        if not isinstance(value.get(key), list):
            continue
        for raw, safe in zip(value[key], cleaned[key]):
            if (isinstance(raw, dict) and isinstance(raw.get("offer_id"), str) and isinstance(raw.get("url"), str)
                    and (raw["offer_id"], raw["url"]) in cards):
                safe["url"] = raw["url"]
    return cleaned


class RequestClaims:
    def __init__(self, journal: ConsultationJournal, *, pending_seconds=600):
        if type(pending_seconds) is not int or not 1 <= pending_seconds <= 3600:
            raise ValueError("invalid_claim_timeout")
        self.journal = journal
        self.pending_seconds = pending_seconds
        with journal._db(write=True) as db:
            db.execute(_TABLE)
            columns = {row["name"] for row in db.execute("PRAGMA table_info(softline_request_claims)")}
            if "last_tool" not in columns:
                db.execute("ALTER TABLE softline_request_claims ADD COLUMN last_tool TEXT")
            db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS softline_one_pending_turn
                       ON softline_request_claims(owner_hash, session_id) WHERE status='pending'""")
            db.execute("""CREATE INDEX IF NOT EXISTS softline_claims_age
                       ON softline_request_claims(created_at)""")

    def _assert_active(self, db, owner_hash, session_id, cutoff):
        if db.execute("SELECT 1 FROM softline_journal_erased WHERE scope_digest=? AND erased_at>=?",
                      (_erased_scope(owner_hash, session_id), cutoff)).fetchone():
            raise JournalSessionErased("Journal session was erased")

    @staticmethod
    def _revision(db, owner_hash, session_id, cutoff):
        row = db.execute("""SELECT event_id FROM softline_journal
                         WHERE owner_hash=? AND session_id=? AND created_at>=? ORDER BY number DESC LIMIT 1""",
                         (owner_hash, session_id, cutoff)).fetchone()
        return row["event_id"] if row else None

    def receipt(self, owner, session, request):
        """Read the committed client response without claiming or executing a turn."""
        owner_hash, session_id = _scope(owner, session)
        cutoff = self.journal._cutoff(self.journal.clock())
        with self.journal._db() as db:
            row = db.execute("""
                SELECT c.response FROM softline_request_claims c
                JOIN softline_journal j ON j.event_id=c.event_id
                WHERE c.owner_hash=? AND c.session_id=? AND c.request_id=?
                  AND c.status='completed' AND j.created_at>=?
            """, (owner_hash, session_id, str(UUID(str(request))), cutoff)).fetchone()
        return json.loads(row["response"]) if row else None

    def observed_tool(self, claim, name):
        """Publish only an executed tool name. Neither arguments nor intermediate answers are stored."""
        if name not in _VISIBLE_TOOLS:
            return
        try:
            with self.journal._db() as db:
                db.execute("PRAGMA busy_timeout=40")
                db.execute("""UPDATE softline_request_claims SET last_tool=?
                              WHERE owner_hash=? AND session_id=? AND request_id=? AND token=?
                              AND status='pending' AND last_tool IS NOT ?""", (name, *claim.key, claim.token, name))
        except sqlite3.Error:
            # A busy journal may skip a transient display update; finish() commits the authoritative receipt.
            return

    def progress(self, owner, session, request):
        owner_hash, session_id = _scope(owner, session)
        now = self.journal.clock()
        with self.journal._db() as db:
            row = db.execute("""SELECT status,last_tool,created_at FROM softline_request_claims
                WHERE owner_hash=? AND session_id=? AND request_id=? AND created_at>=?""",
                (owner_hash, session_id, str(UUID(str(request))), self.journal._cutoff(now))).fetchone()
        if row is None:
            return None
        status = row["status"]
        age = datetime.fromisoformat(now) - datetime.fromisoformat(row["created_at"])
        if status == "pending" and age.total_seconds() >= self.pending_seconds:
            status = "indeterminate"
        return {"status": status, "last_tool": row["last_tool"] if row["last_tool"] in _VISIBLE_TOOLS else None}

    def begin(self, scope, message, selected=None, *, expected_event_id=None, client_state=None):
        """Short transaction; the caller executes any network work only after begin returns."""
        owner, session, request = scope
        owner_hash, session_id = _scope(owner, session)
        request_id = str(UUID(str(request)))
        expected = str(UUID(str(expected_event_id))) if expected_event_id is not None else None
        fingerprint_data = [message, selected, expected]
        if client_state is not None:
            # The structured planner consumes caller state. The native agent uses server-owned history.
            fingerprint_data.append(client_state)
        fingerprint = digest(_json(fingerprint_data))
        key = (owner_hash, session_id, request_id)
        now = self.journal.clock()
        cutoff = self.journal._cutoff(now)
        lease = (datetime.fromisoformat(now) - timedelta(seconds=self.pending_seconds)).isoformat()
        with self.journal._db(write=True) as db:
            self._assert_active(db, owner_hash, session_id, cutoff)
            purge_claims(db, cutoff)
            db.execute("""UPDATE softline_request_claims SET status='indeterminate'
                       WHERE owner_hash=? AND session_id=? AND status='pending' AND created_at<=?""",
                       (owner_hash, session_id, lease))
            row = db.execute("""SELECT * FROM softline_request_claims
                             WHERE owner_hash=? AND session_id=? AND request_id=?""", key).fetchone()
            if row:
                if row["fingerprint"] != fingerprint:
                    raise ClaimConflict("input_conflict")
                if row["status"] == "completed":
                    return TurnClaim(*key, row["token"], row["base_event_id"], json.loads(row["response"]))
                raise ClaimConflict("request_in_progress" if row["status"] == "pending" else "indeterminate")
            if db.execute("""SELECT 1 FROM softline_journal WHERE owner_hash=? AND session_id=?
                          AND request_id=? AND created_at>=?""", (*key, cutoff)).fetchone():
                # Pre-migration entries lack the input fingerprint and full response.
                raise ClaimConflict("legacy_request")
            if db.execute("""SELECT 1 FROM softline_request_claims WHERE owner_hash=? AND session_id=?
                          AND status='pending'""", (owner_hash, session_id)).fetchone():
                raise ClaimConflict("session_busy")
            base = self._revision(db, owner_hash, session_id, cutoff)
            if expected is not None and expected != base:
                raise ClaimConflict("stale_revision")
            # Status checks advance the journal revision and can be replayed, but are
            # not purchase decisions. Resume from the last substantive owner turn.
            previous = db.execute("""SELECT c.response FROM softline_request_claims c JOIN softline_journal j
                                  ON j.event_id=c.event_id WHERE c.owner_hash=? AND c.session_id=?
                                  AND c.status='completed'
                                  AND json_extract(j.payload,'$.telemetry.mode') IS NOT 'owner_case_status'
                                  ORDER BY j.number DESC LIMIT 1""",
                                  (owner_hash, session_id)).fetchone()
            last = json.loads(previous["response"]) if previous else None
            if last and last.get("support_topic"):
                receipt = last.get("journal") or {}
                candidate = last.get("support_case_id") or (receipt.get("event_id") if receipt.get("manager_request") else None)
                if candidate and db.execute("""
                    SELECT 1 FROM softline_journal j LEFT JOIN softline_manager_cases c ON c.case_id=j.event_id
                    WHERE j.event_id=? AND j.owner_hash=? AND j.session_id=? AND j.created_at>=?
                      AND json_extract(j.payload,'$.outcome')='manager_request' AND c.reply_request_id IS NULL
                    """, (candidate, owner_hash, session_id, cutoff)).fetchone():
                    last["_open_support_case"] = candidate
            token = str(uuid4())
            db.execute("""INSERT INTO softline_request_claims
                       (owner_hash,session_id,request_id,fingerprint,token,created_at,base_event_id,status)
                       VALUES (?,?,?,?,?,?,?,'pending')""", (*key, fingerprint, token, now, base))
            return TurnClaim(*key, token, base, previous_result=last)

    def _current_claim(self, db, claim):
        now = self.journal.clock()
        cutoff = self.journal._cutoff(now)
        self._assert_active(db, claim.owner_hash, claim.session_id, cutoff)
        row = db.execute("""SELECT * FROM softline_request_claims
                         WHERE owner_hash=? AND session_id=? AND request_id=? AND token=?""",
                         (*claim.key, claim.token)).fetchone()
        if not row or row["status"] == "indeterminate" or row["created_at"] < cutoff:
            raise ClaimConflict("indeterminate")
        if row["status"] != "completed":
            elapsed = datetime.fromisoformat(now) - datetime.fromisoformat(row["created_at"])
            if elapsed.total_seconds() >= self.pending_seconds:
                raise ClaimConflict("indeterminate")
            if self._revision(db, claim.owner_hash, claim.session_id, cutoff) != row["base_event_id"]:
                raise ClaimConflict("stale_revision")
        return row

    def check_active(self, claim):
        """Close the short read transaction before each model boundary or local effect."""
        with self.journal._db() as db:
            if self._current_claim(db, claim)["status"] != "pending":
                raise ClaimConflict("request_completed")

    def finish(self, claim, message, result, *, outcome=None, continuation=None):
        """Commit the event (including a manager request), state and replay value together."""
        with self.journal._db(write=True) as db:
            row = self._current_claim(db, claim)
            if row["status"] == "completed":
                return json.loads(row["response"])
            if _redact(message, len(message)) != message:
                status = result.get("case_status") if result.get("telemetry", {}).get("mode") == "owner_case_status" else None
                result = _private_response(result)
                continuation = _private_response(continuation)
                if isinstance(status, dict):
                    # A server-generated UUID can contain a sequence that resembles a
                    # phone number. Restore only identifiers of this owner's stored events.
                    for key, kind in (("case_id", "manager_request"), ("reply_event_id", "manager_reply")):
                        event_id = status.get(key)
                        if isinstance(event_id, str) and db.execute("""
                            SELECT 1 FROM softline_journal WHERE owner_hash=? AND session_id=? AND event_id=?
                            AND json_extract(payload,'$.outcome')=?""",
                            (claim.owner_hash, claim.session_id, event_id, kind)).fetchone():
                            result["case_status"][key] = event_id
            event = self.journal._append(db, *claim.key, message, result, outcome, continuation)
            response = {key: value for key, value in result.items() if key not in {"manager_offer_ids", "manager_question"}}
            response["journal"] = saved_receipt(event)
            db.execute("""UPDATE softline_request_claims SET status='completed',event_id=?,response=?
                       WHERE owner_hash=? AND session_id=? AND request_id=?""",
                       (event["event_id"], _json(response), *claim.key))
            return response

    def abort(self, claim):
        """Abandon uncertain work. The same request cannot spend or apply effects again."""
        with self.journal._db(write=True) as db:
            db.execute("""UPDATE softline_request_claims SET status='indeterminate'
                       WHERE owner_hash=? AND session_id=? AND request_id=? AND token=? AND status='pending'""",
                       (*claim.key, claim.token))
