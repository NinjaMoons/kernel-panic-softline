"""Publish manager-reviewed Softline help through the existing knowledge registry."""

from dataclasses import dataclass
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
    StaleReview, active_knowledge, active_revision, initialize, review, revoke_knowledge, stage_view,
    store_import,
)
from backend.store import Store, rows

from .journal import _redact


REVIEW_TTL = timedelta(days=90)
_LOCATION = re.compile(r"\b(?:где|в каком разделе|в какой вкладке|как найти|как посмотреть|как узнать|как проверить)\b")
_PORTAL = re.compile(r"\b(?:лк|личн\w+\s+кабинет\w*|дистрибутив\w*)\b")
_KEYS = re.compile(r"\b(?:ключ\w*|дистрибутив\w*)\b")
_OUT_OF_SCOPE = re.compile(
    r"\b(?:цен(?:а|у|ы|е|ой|ам|ами|ах)?|стоимост\w*|скидк\w*|оплат\w*|ндс|руб\w*|наличи\w*|остат\w*|"
    r"совместим\w*|подойдет|возврат\w*|поставк\w*|срок\w*|гаранти\w*|"
    r"доставлен\w*|отменен\w*|оформлен\w*|выставлен\w*|отгружен\w*|"
    r"не\s+(?:могу|вижу|открыва|нашел)|ошибк\w*)\b|[₽€$]|\d"
)


@dataclass(frozen=True)
class HelpTopic:
    source_id: str
    title: str
    source_url: str
    suggested_answer: str
    subject: re.Pattern[str]
    editable: bool = False


_KEYS_TOPIC = HelpTopic(
    "softline-portal-keys",
    "Где найти ключи и дистрибутивы в личном кабинете Softline?",
    "https://docs.softline.com/ru-ru/lk/fulfillment",
    "После входа в личный кабинет откройте раздел «Дистрибутивы и ключи».",
    _KEYS,
    editable=True,
)
_PRODUCTS_TOPIC = HelpTopic(
    "softline-portal-products",
    "Где посмотреть список приобретённых продуктов Softline?",
    "https://docs.softline.com/ru-ru/lk/products-overview",
    "Войдите в личный кабинет Softline и откройте раздел «Продукты». Там можно найти приобретённое ПО.",
    re.compile(r"\b(?:приобретенн\w*|купленн\w*)\s+(?:мною\s+|нами\s+)?(?:продукт\w*|лицензи\w*|по)\b"),
)
_ORDER_TOPIC = HelpTopic(
    "softline-portal-order-status",
    "Где посмотреть статус заказа в личном кабинете Softline?",
    "https://docs.softline.com/ru-ru/lk/view-statuses",
    "Войдите в личный кабинет Softline и откройте раздел «Счета и платежи». Проверьте статус в списке заказов.",
    re.compile(r"\bстатус\w*\s+(?:моего\s+|нашего\s+|своего\s+)?заказ\w*\b"),
)
_TOPICS = {topic.source_id: topic for topic in (_KEYS_TOPIC, _PRODUCTS_TOPIC, _ORDER_TOPIC)}


def _help_topic(message: str) -> HelpTopic | None:
    text = fold(message)
    if (len(text) > 360 or _OUT_OF_SCOPE.search(text) or UNTRUSTED.search(text)
            or not _LOCATION.search(text) or _redact(text, 360) != text):
        return None
    matches = [topic for topic in _TOPICS.values() if topic.subject.search(text)]
    if len(matches) != 1 or (matches[0] is _KEYS_TOPIC and not _PORTAL.search(text)):
        return None
    return matches[0]


class DraftRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    event_id: UUID
    answer: str = Field(min_length=20, max_length=900)


class Decision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["publish", "reject", "revoke"]
    expected_active_revision: Revision | None
    question: str | None = Field(default=None, min_length=4, max_length=200)


class FeedbackKnowledge:
    def __init__(self, path: Path, catalog_revision=None):
        self.reviewed_memory = None
        self.store = Store(path, Dataset("softline-feedback-v1", {}, []), "protected")
        self.catalog_revision = catalog_revision or (lambda: None)
        self.store.initialize()
        with self.store.transaction(write=True) as db:
            initialize(db)
            db.execute("""
                CREATE TABLE IF NOT EXISTS softline_feedback_origins (
                    revision TEXT PRIMARY KEY, event_id TEXT NOT NULL, source_url TEXT NOT NULL,
                    catalog_revision TEXT, event_bound INTEGER NOT NULL DEFAULT 0
                )
            """)
            columns = {column["name"] for column in db.execute("PRAGMA table_info(softline_feedback_origins)")}
            if "catalog_revision" not in columns:
                db.execute("ALTER TABLE softline_feedback_origins ADD COLUMN catalog_revision TEXT")
            if "event_bound" not in columns:
                db.execute("ALTER TABLE softline_feedback_origins ADD COLUMN event_bound INTEGER NOT NULL DEFAULT 0")
            db.execute("CREATE INDEX IF NOT EXISTS softline_feedback_event ON softline_feedback_origins(event_id)")

    def draft(self, event_id: UUID, answer: str, topic: HelpTopic, *, event_created_at: str | None = None):
        plain = " ".join(answer.split())
        normalized = fold(plain)
        if (
            _redact(plain, 900) != plain or "<" in plain or ">" in plain
            or any(pattern.search(normalized) for pattern in (_OUT_OF_SCOPE, UNTRUSTED, COMMERCIAL_CLAIM))
        ):
            raise ValueError("Оставьте общую инструкцию без цен, сроков, контактов и данных клиента.")
        if topic.editable:
            if not topic.subject.search(normalized):
                raise ValueError("Ответ должен относиться к выбранной теме справки.")
        elif normalized != fold(topic.suggested_answer):
            raise ValueError("Для этой темы используйте предложенную инструкцию из официальной справки.")
        else:
            plain = topic.suggested_answer
        record = KnowledgeRecord(
            source_id=topic.source_id, title=topic.title, body=plain, effective_from=datetime.now(timezone.utc).date(),
        )
        source = SourceRevision.from_record(record)
        # effective_from is audit metadata. Midnight must not create another approval for one click.
        revision = sha256(f"{event_id}\n{topic.source_id}\n{topic.source_url}\n{plain}".encode()).hexdigest()
        source = source.model_copy(update={"revision": revision})
        catalog_revision = self.catalog_revision()
        with self.store.transaction(write=True) as db:
            # Older versions deduplicated identical contents on a UTC date and retained
            # just the first event ID. Another already-open case could have received the
            # same receipt. Reuse it or fail closed instead of reviving withdrawn help.
            previous = db.execute("""
                SELECT s.*, o.source_url, o.catalog_revision FROM softline_feedback_origins o
                JOIN intel_sources s USING(revision)
                WHERE (o.event_id=? OR (o.event_bound=0 AND s.last_seen>=?)) AND s.kind='kb' AND s.source_id=?
                  AND json_extract(s.payload,'$.record.body')=?
                ORDER BY (o.event_id=?) DESC, (s.status='published') DESC, s.last_seen DESC, s.revision LIMIT 1
            """, (str(event_id), event_created_at, topic.source_id, plain, str(event_id))).fetchone()
            if previous is not None:
                if (previous["status"] != "published" or previous["source_url"] != topic.source_url
                        or previous["catalog_revision"] != catalog_revision):
                    raise StaleReview("Прежняя публикация снята или её источник изменился. Требуется новая проверка.")
                return {**stage_view(db, previous, self.store.dataset), "source_url": topic.source_url}
            store_import(db, [source])
            db.execute("""
                INSERT INTO softline_feedback_origins
                    (revision, event_id, source_url, catalog_revision, event_bound)
                VALUES (?,?,?,?,1)
            """, (revision, str(event_id), topic.source_url, catalog_revision))
            expected = active_revision(db, "kb", topic.source_id, self.store.dataset)
            published = review(
                db, kind="kb", source_id=topic.source_id, revision=revision,
                decision="publish", expected_active_revision=expected, dataset=self.store.dataset,
            )
        return {**published, "source_url": topic.source_url}

    def entries(self):
        pending = self.reviewed_memory.pending() if self.reviewed_memory else []
        origin_columns = ""
        if self.reviewed_memory:
            origin_columns = ", o.cluster_id, o.offer_id, o.catalog_revision AS origin_catalog_revision"
        with self.store.transaction() as db:
            candidates = rows(db, f"""
                SELECT s.*, o.source_url{origin_columns} FROM intel_sources s
                JOIN softline_feedback_origins o USING(revision)
                WHERE s.kind='kb' ORDER BY s.last_seen DESC, s.revision LIMIT 40
            """)
            stored = []
            for item in candidates:
                view = {**stage_view(db, item, self.store.dataset), "source_url": item["source_url"]}
                if self.reviewed_memory and str(item["source_id"]).startswith("sl-field-"):
                    fact = self.reviewed_memory.fact_for_stored(
                        item.get("cluster_id"), item.get("offer_id"), item.get("origin_catalog_revision"))
                    if fact:
                        view["catalog_fact"] = fact
                stored.append(view)
            return pending + stored

    def decide(self, revision: str, decision: Decision):
        if self.reviewed_memory:
            candidate = self.reviewed_memory.decide_candidate(revision, decision)
            if candidate is not None:
                return candidate
        if decision.question is not None:
            raise ValueError("Изменить формулировку можно у ожидающего проверки кандидата.")
        with self.store.transaction(write=True) as db:
            entry = db.execute("""
                SELECT s.source_id FROM intel_sources s JOIN softline_feedback_origins o USING(revision)
                WHERE s.kind='kb' AND s.revision=?
            """, (revision,)).fetchone()
            if entry is None or (entry["source_id"] not in _TOPICS and
                                 not (self.reviewed_memory and entry["source_id"].startswith("sl-field-"))):
                return None
            source_id = entry["source_id"]
            if decision.action == "revoke":
                revoke_knowledge(db, source_id, revision)
                return {"status": "revoked", "revision": revision}
            return review(db, kind="kb", source_id=source_id, revision=revision, decision=decision.action,
                          expected_active_revision=decision.expected_active_revision, dataset=self.store.dataset)

    def answer(self, message: str):
        topic = _help_topic(message)
        if topic is None:
            return None
        current_revision = self.catalog_revision()
        with self.store.transaction() as db:
            article = active_knowledge(db).get(topic.source_id)
            approved = None
            if article and current_revision:
                since = (datetime.now(timezone.utc) - REVIEW_TTL).isoformat()
                approved = db.execute("""
                    SELECT o.source_url, o.catalog_revision FROM softline_feedback_origins o
                    JOIN intel_reviews r USING(revision)
                    WHERE o.revision=? AND r.kind='kb' AND r.source_id=? AND r.decision='publish' AND r.at>=?
                    AND o.source_url=? AND o.catalog_revision=?
                """, (article["revision"], topic.source_id, since, topic.source_url, current_revision)).fetchone()
        if approved:
            return {
                "path": "C", "status": "answered", "offers": [],
                "answer": article["body"],
                "sources": [{"offer_id": topic.source_id, "url": topic.source_url, "revision": article["revision"],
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

    def event_topic(event_id: UUID) -> tuple[HelpTopic, str]:
        event = journal.manager_event(event_id)
        topic = _help_topic(event["question"]) if event and event["outcome"] == "manager_request" else None
        if topic is None:
            raise HTTPException(404, "В журнале не найден подходящий вопрос к менеджеру.")
        return topic, event["created_at"]

    @router.get("/entries")
    def entries():
        return {"records": knowledge.entries()}

    @router.get("/context/{event_id}")
    def context(event_id: UUID):
        topic, _ = event_topic(event_id)
        return {
            "title": topic.title, "source_url": topic.source_url,
            "suggested_answer": topic.suggested_answer, "editable": topic.editable,
        }

    @router.post("/drafts")
    def draft(body: DraftRequest):
        topic, created_at = event_topic(body.event_id)
        try:
            return knowledge.draft(body.event_id, body.answer, topic, event_created_at=created_at)
        except StaleReview as error:
            raise HTTPException(409, str(error)) from None
        except ValueError as error:
            raise HTTPException(422, str(error)) from None

    @router.post("/entries/{revision}")
    def decide(revision: Revision, body: Decision):
        try:
            result = knowledge.decide(revision, body)
        except StaleReview as error:
            raise HTTPException(409, str(error)) from None
        except ValueError as error:
            raise HTTPException(422, str(error)) from None
        if result is None:
            raise HTTPException(404, "Версия знания не найдена.")
        return result

    return router
