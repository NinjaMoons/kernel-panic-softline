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
from .enrichment_sources import _ALLOWED as _CATALOG_LOCATORS, _store_url


_EMAIL = re.compile(r"(?<![\w.])[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_PHONE = re.compile(r"(?<!\w)(?:\+7|8|7)[ ().-]*(?:\d[ ().-]*){9}\d(?!\d)")
_LOCAL_PHONE = re.compile(r"(?<!\w)(?:\(\d{3}\)|\d{3})[ .-]+\d{3}[ .-]+\d{2}[ .-]+\d{2}(?!\d)")
_INTERNATIONAL_PHONE = re.compile(r"(?<!\w)\+[1-9](?:[ ().-]*\d){7,14}(?!\d)")
_CARD = re.compile(r"(?<!\d)(?:\d[ -]?){12,18}\d(?!\d)")
_URL = re.compile(r"https?://[^\s<>]+", re.I)
_KEY = re.compile(r"(?<!\w)(?:sk-(?:proj-)?|gh[pousr]_|github_pat_)[\w-]{18,}", re.I)
_GOOGLE_KEY = re.compile(r"(?<!\w)(?:AIza[A-Za-z0-9_-]{30,}|AQ\.[A-Za-z0-9_-]{30,})")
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
    "model_finish_reason": {"max_output_tokens", "missing_native_call", "content_filter"},
    "repeated_tool": {"search", "read", "check", "draft", "handoff"},
    "provider_error_phase": {"connect_timeout", "read_timeout", "write_timeout", "pool_timeout",
                             "remote_protocol", "proxy", "connect", "read", "write", "network", "http_5xx",
                             "unsupported_batch", "duplicate_call_id"},
    "mode": {"catalog_rules", "catalog_verified_fact", "local_model", "model_fallback", "reviewed_knowledge", "reviewed_memory", "question_hint", "owner_case_status",
             "api_agent", "api_degraded", "open_weight_agent", "open_weight_degraded",
             "open_weight_schema_agent", "open_weight_schema_degraded"},
    "model_status": {
        "busy", "cooldown", "timeout", "private_input", "ok", "invalid", "provider_or_schema_error",
        "unverified_plan", "clarify", "unconfirmed",
        "applied", "completed", "degraded", "restricted", "budget_stop", "incomplete", "max_output_tokens",
        "refused", "refusal", "content_filter", "invalid_key", "permission_denied", "not_found", "rate_limit",
        "model_not_found", "insufficient_credits", "schema_error", "transport", "provider_http_error",
        "invalid_response", "invalid_tool_call", "empty_response", "failed", "cancelled", "in_progress", "queued",
        "outbound_blocked", "missing_key", "no_progress", "round_limit",
    },
    "model_action": {"discover", "find_product", "inspect_offer", "clarify"},
    "model_tool": {"discover", "find_product", "inspect_offer"},
    "provider": {"openai", "gemini", "ollama"},
    "profile": {"api", "openai", "openai_responses", "local", "ollama", "gemini"},
    "reasoning_effort": {"low", "medium", "high"},
    "reasoning": {"low", "medium", "high"},
    "budget_reason": {"unresolved_usage", "unknown_rates", "run_budget_exhausted", "preflight_budget_exhausted", "oversize_request",
                      "unbounded_request", "invalid_cap", "invalid_phase", "persistent_path_required",
                      "unknown_attempt", "conflicting_usage", "duplicate_operation", "operation_key_required",
                      "r617_openai_only"},
}
_API_TOOLS = {"search", "read", "check", "draft", "handoff", "support_help"}
_TOOL_STATUSES = {
    "search": {"invalid_query", "restricted", "search_failed", "exact_not_found_in_snapshot",
               "ambiguous", "exact_found", "results", "no_relevant_results"},
    "read": {"verified", "unknown", "restricted"},
    "check": {"checked", "unverified"},
    "handoff": {"prepared"},
    "support_help": {"verified", "needs_manager", "existing_case", "unverified"},
    "draft": {"needs_manager", "preview_prepared", "unconfirmed"},
}
_TOOL_FIELDS = set(_CATALOG_LOCATORS) | {"/price", "/currency", "/available", "/offer_id", "/vendor_code"}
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
        (_CREDENTIAL, r"\1[credential]"), (_KEY, "[credential]"), (_GOOGLE_KEY, "[credential]"), (_EMAIL, "[email]"),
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


def _catalog_card_url(value, offer_id):
    """Allow an anchored public card whose numeric part number and SKU resemble a card number."""
    if not _store_url(value) or len(value) > 1024:
        return None
    if _source_url(value) == value:
        return value
    if not isinstance(offer_id, str) or not re.fullmatch(r"[0-9]{1,10}", offer_id):
        return None
    suffix = "-" + offer_id + "/"
    # The exception applies only to a vendor's product slug ending in its numeric
    # part number and the exact current feed ID. Check all remaining characters.
    if not value.endswith(suffix) or not re.fullmatch(
            r"/[A-Za-z0-9_-]+/[A-Za-z][A-Za-z0-9_-]*-[0-9]{1,12}-[0-9]{1,10}/", urlsplit(value).path):
        return None
    rest = value[:-len(suffix)] + "/"
    return value if _source_url(rest) == rest else None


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


def _tool_observation(name, stage, outcome, field=None):
    status = outcome.get("status")
    if stage == "validation" and status == "invalid_arguments":
        return {"name": _enum(name, _API_TOOLS) or "unknown", "stage": stage, "status": status}
    if (not _enum(name, _API_TOOLS) or not _enum(stage, {"dispatch", "server_check"})
            or (stage == "server_check" and name not in {"check", "support_help"}) or not _enum(status, _TOOL_STATUSES[name])):
        return None
    item = {"name": name, "stage": stage, "status": status}
    if name == "read" and _enum(field, _TOOL_FIELDS):
        item["field"] = field
    if name == "check" and (verdict := _enum(outcome.get("verdict"), {"supported", "contradicted", "unknown"})):
        item["verdict"] = verdict
    return item


def _approved_telemetry(raw):
    raw = raw if isinstance(raw, Mapping) else {}
    tools = raw.get("tool_names")
    observations = raw.get("tool_observations")
    if isinstance(observations, list):
        from .catalog_agent import MAX_STEPS
        observations = [safe for item in observations[:MAX_STEPS] if isinstance(item, Mapping)
                        and (safe := _tool_observation(item.get("name"), item.get("stage"), item, item.get("field")))]
    google = raw.get("provider") == "gemini"
    response_id = raw.get("provider_response_id") or raw.get("response_id")
    return {
        **{key: _enum(raw.get(key), choices) for key, choices in _TELEMETRY.items()},
        **({"answer_assembly": assembly} if (assembly := _enum(
            raw.get("answer_assembly"), {"server_from_native_check", "server_price_recovery"})) else {}),
        **{key: _count(raw.get(key)) for key in ("retrieval_calls", "model_calls", "input_tokens", "output_tokens")},
        **({"hosted_gate": raw["hosted_gate"], "hosted_model_calls": 0}
           if raw.get("provider") == "ollama" and _enum(raw.get("mode"), {"local_model", "model_fallback"})
           and _enum(raw.get("hosted_gate"), {"outbound_blocked", "unapproved_selection"})
           and type(raw.get("hosted_model_calls")) is int and raw["hosted_model_calls"] == 0 else {}),
        **({"native_retry_count": 1} if raw.get("provider") == "ollama" and type(raw.get("native_retry_count")) is int and raw["native_retry_count"] == 1 else {}),
        **({"parallel_read_rounds": raw["parallel_read_rounds"]} if google
           and type(raw.get("parallel_read_rounds")) is int and 1 <= raw["parallel_read_rounds"] <= 3 else {}),
        **{key: _milliseconds(raw.get(key)) for key in ("retrieval_ms", "model_ms", "elapsed_ms")},
        "model": _identifier(raw.get("model")),
        "provider_cost_usd": _cost(raw.get("provider_cost_usd")),
        **{key: raw[key] for key in ("model_reached", "model_called", "model_applied", "server_checked")
           if type(raw.get(key)) is bool},
        **{key: _count(raw[key]) for key in ("tool_calls", "tool_rounds", "repair_count", "reasoning_tokens",
                                             "cached_input_tokens") if key in raw},
        **{key: _identifier(raw[key]) for key in ("prompt_version", "schema_version", "tool_schema_version") if key in raw},
        **{key: value for key, prefix in (("provider_request_id", "req_"), ("response_id", "resp_"),
                                          ("provider_response_id", "resp_"))
           if not google and (value := _identifier(raw.get(key))) and value.startswith(prefix)},
        **({"provider_response_present": (raw.get("provider_response_present") is True
                                         or (isinstance(response_id, str) and bool(response_id.strip())))}
           if google else {}),
        **({"tool_names": [name for name in tools[:20] if _enum(name, _API_TOOLS)]} if isinstance(tools, list) else {}),
        **({"tool_observations": observations} if isinstance(observations, list) else {}),
    }


def _sources(raw):
    from .document_sources import CORPUS as DOCUMENTS, REVISION as DOCUMENT_REVISION

    if not isinstance(raw, list):
        return []
    sources = []
    for source in raw[:12]:
        if not isinstance(source, Mapping):
            continue
        offer_id, revision = _identifier(source.get("offer_id")), _identifier(source.get("revision"))
        url = _source_url(source.get("url"))
        document = (source.get("offer_id") is None and url and url == source.get("url")
                    and source.get("revision") == DOCUMENT_REVISION
                    and any(row["url"] == url and row["locator"] == source.get("locator") for row in DOCUMENTS))
        if document:
            revision = DOCUMENT_REVISION
        if url is None and offer_id and revision:
            url = _catalog_card_url(source.get("url"), offer_id)
        if url or revision:
            item = {"offer_id": offer_id, "url": url, "revision": revision}
            if document:
                item["locator"] = source["locator"]
            locator, value = source.get("locator"), source.get("value")
            if (item["offer_id"] and revision and url and url.startswith("https://store.softline.ru/")
                    and url == source.get("url") and isinstance(locator, str)
                    and (locator in _CATALOG_LOCATORS or locator in {"/price", "/currency", "/available", "/offer_id", "/vendor_code"})
                    and isinstance(value, str) and 0 < len(value) <= 320 and value.isprintable()
                    and _redact(value, 321) == value and source.get("content_sha256") == digest(value)):
                item.update(locator=locator, value=value, content_sha256=source["content_sha256"])
            sources.append(item)
    return sources


def _manager_context(result, sources):
    from .decision import CAPABILITY_LABELS

    ids = result.get("manager_offer_ids")
    if not isinstance(ids, list):
        return {}
    eligible = {source["offer_id"] for source in sources
                if source["offer_id"] and source["revision"] and (source["url"] or "").startswith("https://store.softline.ru/")}
    context = {identifier: [] for identifier in ids[:12] if isinstance(identifier, str) and identifier in eligible}
    questions = result.get("manager_question")
    if not isinstance(questions, list):
        return context
    known = {"цена", "валюта", "наличие", "поставка", "единица для выбранного количества", "противоречивые сведения о единице цены",
             "купон", "скидка", "отсрочка", "ОС", "число пользователей", "число устройств",
             "срок лицензии", "тип лицензии"}
    for entry in questions[:24]:
        if not isinstance(entry, Mapping) or not isinstance(entry.get("fields"), list):
            continue
        identifier = _identifier(entry.get("offer_id"))
        if identifier not in context:
            continue
        for field in entry["fields"][:8]:
            if isinstance(field, str) and field.startswith("количество по условию каталога «"):
                label = "количество по условию каталога"
            else:
                label = field if isinstance(field, str) and field in CAPABILITY_LABELS else _enum(field, known)
            if label and label not in context[identifier]:
                context[identifier].append(label)
    return context


def _event(question, result, outcome):
    result = result if isinstance(result, Mapping) else {}
    if isinstance(question, str) and result.get("support_topic") in {"activation", "access", "subscription"}:
        question = re.sub(r"(?<![A-Z0-9-])[A-Z0-9]{5}(?:-[A-Z0-9]{5}){4}(?![A-Z0-9-])", "[license key]",
                          question, flags=re.I | re.ASCII)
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
    if outcome == "manager_request" and (context := _manager_context(result, body["sources"])):
        body["_manager_context"] = context
    actor = _enum(result.get("actor_role"), _ACTORS)
    addressee = _identifier(result.get("addressee_session_id"))
    if actor and addressee:
        body["actor_role"] = actor
        body["addressee_session_id"] = addressee
    return body


def _owner_hash(owner):
    if not isinstance(owner, str) or not _OWNER.fullmatch(owner):
        raise ValueError("Journal requires a server-verified owner")
    return digest("softline-journal:" + owner)


def _scope(owner, session_id):
    return _owner_hash(owner), str(UUID(str(session_id)))


def _erased_scope(owner_hash, session_id):
    return digest(f"softline-journal-erased:{owner_hash}:{session_id}")


def saved_receipt(event):
    receipt = {"status": "saved", "event_id": event["event_id"]}
    if event["outcome"] == "manager_request":
        receipt["manager_request"] = True
    return receipt


def _public(row):
    body = json.loads(row["payload"])
    body.pop("_continuation", None)
    body.pop("_manager_context", None)
    if body.get("outcome") == "manager_reply":
        # The reply is recorded by the protected operator route in its owner's journal.
        # A valid UUID can resemble a phone/card number to the free-text redactor.
        # Use the journal routing column for both new and previously stored replies.
        body.update(actor_role="manager", addressee_session_id=row["session_id"])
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
        from .request_claims import purge_claims
        drop_orphaned_clusters(db)
        purge_claims(db, cutoff)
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
        body.pop("_manager_context", None)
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
            events = [_public(row) for row in rows]
            replies = {e["request_id"]: e for e in events if e["outcome"] == "manager_reply"}
            if replies and db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='softline_manager_cases'"
            ).fetchone():
                for case in db.execute(
                    "SELECT case_id, reply_request_id FROM softline_manager_cases WHERE owner_hash=? AND session_id=?",
                    (owner_hash, session_id),
                ):
                    if case["reply_request_id"] in replies:
                        replies[case["reply_request_id"]]["reply_to_event_id"] = case["case_id"]
            return events

    def offered_source(self, owner, session_id, offer_id, *, selected, expected_event=None):
        """Return the last retained selection basis from this owner and session only."""
        latest = self.events(owner, session_id, limit=1)
        if not latest:
            return None
        event = latest[0]
        ids = event.get("offer_ids", [])
        if expected_event and str(expected_event) != event["event_id"]:
            return None
        if not (selected == offer_id and offer_id in ids or selected is None and ids == [offer_id]):
            return None
        return next((s for s in event.get("sources", []) if s.get("offer_id") == offer_id), None)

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
            from .request_claims import erase_claims
            drop_orphaned_clusters(db)
            erase_claims(db, owner_hash, session_id)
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
