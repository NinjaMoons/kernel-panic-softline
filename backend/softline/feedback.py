"""Publish manager-reviewed Softline help through the existing knowledge registry."""

from datetime import datetime, timedelta, timezone
from hashlib import sha256
from pathlib import Path
import re
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from backend.dataset import Dataset
from backend.grounding import COMMERCIAL_CLAIM, UNTRUSTED
from backend.intent import fold
from backend.knowledge_intel.adapters import KnowledgeRecord, Revision, SourceRevision
from backend.knowledge_intel.registry import (
    StaleReview, active_knowledge, initialize, review, revoke_knowledge, stage_view, store_import,
)
from backend.store import Store, rows

from .journal import _redact


TOPIC = "softline-portal-keys"
TITLE = "Где найти ключи и дистрибутивы в личном кабинете Softline?"
SOURCE = "https://docs.softline.com/ru-ru/lk/fulfillment"
REVIEW_TTL = timedelta(days=90)
_LOCATION = re.compile(r"\b(?:где|в каком разделе|в какой вкладке|как найти|как посмотреть)\b")
_PORTAL = re.compile(r"\b(?:лк|личн\w+\s+кабинет\w*|дистрибутив\w*)\b")
_KEYS = re.compile(r"\b(?:ключ\w*|дистрибутив\w*)\b")
_OUT_OF_SCOPE = re.compile(
    r"\b(?:цен[ауыей]|стоимост\w*|скидк\w*|оплат\w*|ндс|руб\w*|наличи\w*|остат\w*|"
    r"совместим\w*|подойдет|возврат\w*|поставк\w*|срок\w*|гаранти\w*|"
    r"не\s+(?:могу|вижу|открыва|нашел)|ошибк\w*)\b|[₽€$]|\d"
)


def is_help_question(message: str) -> bool:
    text = fold(message)
    return (
        len(text) <= 360 and not _OUT_OF_SCOPE.search(text) and not UNTRUSTED.search(text)
        and all(pattern.search(text) for pattern in (_LOCATION, _PORTAL, _KEYS))
    )


class DraftRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    event_id: UUID
    answer: str = Field(min_length=20, max_length=900)


class Decision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["publish", "reject", "revoke"]
    expected_active_revision: Revision | None


class FeedbackKnowledge:
    def __init__(self, path: Path):
        self.store = Store(path, Dataset("softline-feedback-v1", {}, []), "protected")
        self.store.initialize()
        with self.store.transaction(write=True) as db:
            initialize(db)
            db.execute("""
                CREATE TABLE IF NOT EXISTS softline_feedback_origins (
                    revision TEXT PRIMARY KEY, event_id TEXT NOT NULL, source_url TEXT NOT NULL
                )
            """)

    def draft(self, event_id: UUID, answer: str):
        plain = " ".join(answer.split())
        normalized = fold(plain)
        if (
            _redact(plain, 900) != plain or "<" in plain or ">" in plain
            or any(pattern.search(normalized) for pattern in (_OUT_OF_SCOPE, UNTRUSTED, COMMERCIAL_CLAIM))
            or not _KEYS.search(normalized)
        ):
            raise ValueError("Оставьте общую инструкцию без цен, сроков, контактов и данных клиента.")
        record = KnowledgeRecord(source_id=TOPIC, title=TITLE, body=plain, effective_from=datetime.now(timezone.utc).date())
        source = SourceRevision.from_record(record)
        revision = sha256(f"{source.revision}\n{SOURCE}".encode()).hexdigest()
        source = source.model_copy(update={"revision": revision})
        with self.store.transaction(write=True) as db:
            entries = store_import(db, [source])
            db.execute("""
                INSERT INTO softline_feedback_origins VALUES (?,?,?) ON CONFLICT(revision) DO NOTHING
            """, (revision, str(event_id), SOURCE))
        return entries[0]

    def entries(self):
        with self.store.transaction() as db:
            candidates = rows(db, """
                SELECT s.*, o.source_url FROM intel_sources s
                JOIN softline_feedback_origins o USING(revision)
                WHERE s.kind='kb' AND s.source_id=? ORDER BY s.last_seen DESC, s.revision LIMIT 40
            """, (TOPIC,))
            return [
                {**stage_view(db, item, self.store.dataset), "source_url": item["source_url"]}
                for item in candidates
            ]

    def decide(self, revision: str, decision: Decision):
        with self.store.transaction(write=True) as db:
            if decision.action == "revoke":
                revoke_knowledge(db, TOPIC, revision)
                return {"status": "revoked", "revision": revision}
            return review(db, kind="kb", source_id=TOPIC, revision=revision, decision=decision.action,
                          expected_active_revision=decision.expected_active_revision, dataset=self.store.dataset)

    def answer(self, message: str):
        if not is_help_question(message):
            return None
        with self.store.transaction() as db:
            article = active_knowledge(db).get(TOPIC)
            approved = None
            if article:
                since = (datetime.now(timezone.utc) - REVIEW_TTL).isoformat()
                approved = db.execute("""
                    SELECT o.source_url FROM softline_feedback_origins o
                    JOIN intel_reviews r USING(revision)
                    WHERE o.revision=? AND r.kind='kb' AND r.source_id=? AND r.decision='publish' AND r.at>=?
                """, (article["revision"], TOPIC, since)).fetchone()
        if approved:
            return {
                "path": "C", "status": "answered", "offers": [],
                "answer": article["body"],
                "sources": [{"offer_id": TOPIC, "url": approved["source_url"], "revision": article["revision"],
                             "kind": "knowledge"}],
            }
        return {
            "path": "C", "status": "unknown", "offers": [], "sources": [],
            "answer": "Для этого вопроса пока нет проверенной инструкции. Требуется ответ менеджера.",
        }


def feedback_router(knowledge, journal, access):
    def authorize(request: Request, response: Response):
        access.require_manager(request)
        access.check_origin(request)
        response.headers["Cache-Control"] = "no-store"

    router = APIRouter(prefix="/api/softline/knowledge/manager", dependencies=[Depends(authorize)])

    @router.get("/entries")
    def entries():
        return {"records": knowledge.entries()}

    @router.post("/drafts")
    def draft(body: DraftRequest):
        event = journal.manager_event(body.event_id)
        if not event or event["outcome"] != "manager_request" or not is_help_question(event["question"]):
            raise HTTPException(404, "В журнале не найден подходящий вопрос к менеджеру.")
        try:
            return knowledge.draft(body.event_id, body.answer)
        except ValueError as error:
            raise HTTPException(422, str(error)) from None

    @router.post("/entries/{revision}")
    def decide(revision: Revision, body: Decision):
        try:
            result = knowledge.decide(revision, body)
        except StaleReview as error:
            raise HTTPException(409, str(error)) from None
        if result is None:
            raise HTTPException(404, "Версия знания не найдена.")
        return result

    return router
