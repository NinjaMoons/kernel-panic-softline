"""Route a client chat turn through the existing Support Resolver.

Commercial orders stay on the commercial executor. A support case is a separate
record in the same SQLite file and is visible only to the session owner.
"""

from contextlib import nullcontext
from time import perf_counter
import re
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from .metrics import elapsed_ms
from .store import event, message, now, record_metrics, rows
from .support_contract import StepOutcome, SupportBridge, SupportCase, SupportReport
from .support_workflow.catalog import Catalog
from .support_workflow.journal import CaseUnavailable, RequestConflict
from .support_workflow.models import CaseCommand, Clarification, OperatorCommand, QUESTIONS, Stage
from .support_workflow.resolver import (
    InvalidTransition, MANUAL_STAGES, RecommendationUnavailable, SupportResolver,
)


_COMMERCIAL = re.compile(
    r"подбер|комплект|лиценз|скидк|сч[её]т|коммерческ|\bкп\b|количество|бюджет|вариант\s*\d|постоплат",
    re.IGNORECASE,
)
_SUPPORT = re.compile(
    r"после обновления|не запуска|техническ\w*\s+поддерж|диагност|перестал[аио]?\s+работать|"
    r"тормоз\w*|не может нормально работать|помоги разобраться|баннер нет связи|"
    r"пустое рабочее пространство|долго запускается",
    re.IGNORECASE,
)
_REQUEST_OPERATOR = re.compile(
    r"\b(?:позов\w*|позва\w*|подключ\w*|переда\w*|соедин\w*|свяж\w*|нужен|нужна|хочу|прошу|можно)"
    r"(?:\s+\w+){0,4}\s+(?:оператор|человек|специалист)\w*\b"
    r"|\b(?:оператор|специалист)\w*,?\s+пожалуйста\b"
    r"|^\s*(?:оператор[ау]?|специалист[ау]?)\s*[.!?]*\s*$",
    re.IGNORECASE,
)
_LABELED_PRODUCT = re.compile(r"(?:продукт|приложение)\s*[:\-]\s*([^,\n]{2,80})", re.IGNORECASE)
_ORDER_VERB = re.compile(
    r"\b(?:оформ\w*|добав\w*|включ\w*|измен\w*\s+количеств\w*|кп|сч[её]т\w*)\b",
    re.IGNORECASE,
)
_CLAUSE_SPLIT = re.compile(
    r"(?<=[.!?;])\s+|\s+(?:а\s+ещ[её]|и\s+ещ[её]|а\s+также|при\s+этом)\s+",
    re.IGNORECASE,
)
_OUTCOMES = (
    (re.compile(r"не\s+применим", re.IGNORECASE), "not_applicable"),
    (re.compile(r"не\s+(?:решен\w*|помог\w*)|не\s+заработал", re.IGNORECASE), "not_resolved"),
    (re.compile(r"\b(?:решено|заработало|помогло|исправлено)\b", re.IGNORECASE), "resolved"),
)


def _outcome(text: str) -> str | None:
    for pattern, name in _OUTCOMES:
        if pattern.search(text):
            return name
    return None


class SupportOutcome(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    request_id: UUID
    revision: int = Field(ge=0)
    step_id: str = Field(min_length=1, max_length=120)
    outcome: str = Field(pattern=r"^(resolved|not_resolved|not_applicable)$")


class SupportDesk:
    def __init__(self, store, resolver: SupportResolver | None = None, catalog: Catalog | None = None):
        self.store = store
        self.catalog = catalog or Catalog()
        self._resolver = resolver
        self.preserve_preview = None

    def initialize(self):
        _ = self.resolver

    def _current_case(self, db, sid):
        with self.resolver.bind(db):
            return self.resolver.last_for_session(UUID(sid))

    def waiting_for_operator(self, db, sid):
        case = self._current_case(db, sid)
        return case is not None and case.stage in MANUAL_STAGES

    def require_bot(self, db, sid):
        if self.waiting_for_operator(db, sid):
            raise HTTPException(409, "Диалог передан оператору. Обновите чат и повторите сообщение.")

    def client_state(self, db, sid):
        case = self._current_case(db, sid)
        if case is None or case.stage == Stage.CANCELLED:
            return None
        mode = {
            Stage.ESCALATED: "waiting",
            Stage.OPERATOR_ACTIVE: "operator",
            Stage.RESOLVED: "resolved",
        }.get(case.stage, "bot")
        return {
            "case_id": str(case.case_id), "stage": case.stage.value, "revision": case.revision,
            "mode": mode,
        }

    @property
    def resolver(self) -> SupportResolver:
        if self._resolver is None:
            from pathlib import Path
            path = Path(self.store.path)
            path.parent.mkdir(parents=True, exist_ok=True)
            self._resolver = SupportResolver(path, self.catalog)
        return self._resolver

    def hold_message(self, sid, body, request, read_session, snapshot_of):
        scope = f"message:{sid}"
        session_id = UUID(sid)
        with self.store.transaction() as db, self.resolver.bind(db):
            session = read_session(db, sid, request)
            if self._replay(db, scope, body):
                return snapshot_of(db, session)
            case = self.resolver.last_for_session(session_id)
            if case is None or case.stage not in MANUAL_STAGES:
                return None
        with self.store.transaction(write=True) as db, self.resolver.bind(db):
            session = read_session(db, sid, request)
            if self._replay(db, scope, body):
                return snapshot_of(db, session)
            case = self.resolver.last_for_session(session_id)
            if case is None or case.stage not in MANUAL_STAGES:
                return None
            self._hold_turn(db, sid, session, scope, body, case)
            return snapshot_of(db, self._session(db, sid))

    def _hold_turn(self, db, sid, session, scope, body, case):
        try:
            self.resolver.hold(case.session_id, case.case_id, CaseCommand(
                request_id=body.request_id, revision=case.revision,
            ))
        except (RequestConflict, InvalidTransition) as error:
            raise HTTPException(409, str(error)) from None
        self._persist_turn(db, sid, session, scope, body, body.text, None, "customer_waiting")

    def handle_message(self, sid, body, request, access, read_session, snapshot_of):
        started = perf_counter()
        if self.route(sid, body.text) != "support":
            return None
        scope = f"message:{sid}"
        with self.store.transaction(write=True) as db, self.resolver.bind(db):
            session = read_session(db, sid, request)
            if self._replay(db, scope, body):
                return snapshot_of(db, session)
            case = self.resolver.last_for_session(UUID(sid))
            if case is not None and case.stage in MANUAL_STAGES:
                self._hold_turn(db, sid, session, scope, body, case)
            else:
                answer, action = self._reply(self._bridge(request, access, db=db), UUID(sid), body)
                self._persist_turn(db, sid, session, scope, body, body.text, answer, action, started)
            return snapshot_of(db, self._session(db, sid))

    def mount(self, app, manager: APIRouter, access, read_session, snapshot_of):
        desk = self

        @app.post("/api/sessions/{session_id}/support/outcome")
        def record_outcome(session_id: UUID, body: SupportOutcome, request: Request):
            sid = str(session_id)
            return desk._record(sid, body, request, access, read_session, snapshot_of)

        @manager.get("/support-cases")
        def list_cases():
            return [desk._public(case) for case in desk.resolver.latest_cases()]

        @manager.get("/support-cases/{session_id}/{case_id}")
        def read_case(session_id: UUID, case_id: UUID):
            with desk.store.transaction() as db, desk.resolver.bind(db):
                return desk._manager_detail(db, desk._managed_case(session_id, case_id))

        @manager.post("/support-cases/{session_id}/{case_id}/operator")
        def operate_case(session_id: UUID, case_id: UUID, body: OperatorCommand):
            with desk.store.transaction(write=True) as db, desk.resolver.bind(db):
                return desk._operate(db, session_id, case_id, body)

    def _record(self, sid, body: SupportOutcome, request, access, read_session, snapshot_of):
        started = perf_counter()
        session_id = UUID(sid)
        scope = f"support-outcome:{sid}"
        with self.store.transaction(write=True) as db, self.resolver.bind(db):
            session = read_session(db, sid, request)
            if self._replay(db, scope, body):
                return snapshot_of(db, session)
            current = self.resolver.last_for_session(session_id)
            if current is not None and current.stage in MANUAL_STAGES:
                raise HTTPException(409, "Диалог передан оператору.")
            try:
                case = self._bridge(request, access, db=db).record(session_id, self._case_id(session_id), StepOutcome(
                    request_id=body.request_id, revision=body.revision, step_id=body.step_id, outcome=body.outcome,
                ))
            except PermissionError:
                raise HTTPException(404, "Диалог не найден.") from None
            except CaseUnavailable:
                raise HTTPException(404, "Техническое обращение не найдено.") from None
            except (RequestConflict, InvalidTransition) as error:
                raise HTTPException(409, str(error)) from None
            answer = self._render(case, None if case.step is None else self._recommendation(session_id, case))
            self._persist_turn(db, sid, session, scope, body, body.outcome, answer, "support_record", started)
            return snapshot_of(db, self._session(db, sid))

    def _operate(self, db, session_id, case_id, body):
        from .main import remember, replay

        sid = str(session_id)
        session = self._session(db, sid)
        scope = f"support-operator:{sid}:{case_id}"
        if replay(db, scope, body):
            return self._manager_detail(db, self._managed_case(session_id, case_id))
        try:
            case = self.resolver.operator(session_id, case_id, body)
        except CaseUnavailable:
            raise HTTPException(404, "Техническое обращение не найдено.") from None
        except (RequestConflict, InvalidTransition) as error:
            raise HTTPException(409, str(error)) from None
        if body.text is not None:
            message(db, sid, "manager", body.text)
        event(db, sid, "support_operator", body.action)
        self._bump_session(db, sid, session)
        remember(db, scope, body, sid)
        return self._manager_detail(db, case)

    def _managed_case(self, session_id, case_id):
        try:
            return self.resolver.snapshot(session_id, case_id)
        except CaseUnavailable:
            raise HTTPException(404, "Техническое обращение не найдено.") from None

    def _manager_detail(self, db, case):
        detail = self._public(case, include_text=True)
        detail["messages"] = rows(
            db, "SELECT role, text, created_at FROM messages WHERE session_id=? ORDER BY id",
            (str(case.session_id),),
        )
        return detail

    def route(self, sid: str, text: str) -> str:
        """support, commercial, or mixed. Mixed keeps the order on the commercial executor."""
        try:
            session_id = UUID(sid)
        except ValueError:
            return "commercial"
        if _REQUEST_OPERATOR.search(text):
            return "support"
        support_parts, commercial_parts = self._intent_parts(text)
        claims = self._claims(session_id, text)
        if support_parts and commercial_parts:
            return "mixed"
        if commercial_parts:
            return "commercial"
        if claims or support_parts:
            return "support"
        return "commercial"

    def intent_texts(self, text: str) -> tuple[str, str]:
        support_parts, commercial_parts = self._intent_parts(text)
        return " ".join(support_parts), " ".join(commercial_parts)

    def effect(self, sid: str, text: str, request_id, request, access, *, db=None) -> str:
        """Open or continue a support case without writing the commercial order."""
        body = type("SupportText", (), {"request_id": request_id, "text": text})()
        with self.resolver.bind(db) if db is not None else nullcontext():
            answer, _action = self._reply(self._bridge(request, access, db=db), UUID(sid), body)
        return answer

    def _intent_parts(self, text: str) -> tuple[list[str], list[str]]:
        support_parts, commercial_parts = [], []
        for clause in self._clauses(text):
            if self._clause_support(clause):
                support_parts.append(clause)
            if self._clause_commercial(clause):
                commercial_parts.append(clause)
        return support_parts, commercial_parts

    def _clauses(self, text: str) -> list[str]:
        raw = [part.strip(" ,") for part in _CLAUSE_SPLIT.split(text.strip()) if part.strip(" ,")]
        clauses = []
        for part in raw:
            bits = [bit.strip(" ,") for bit in re.split(r",\s*", part) if bit.strip(" ,")]
            if (
                len(bits) > 1
                and any(self._clause_support(bit) for bit in bits)
                and any(self._clause_commercial(bit) for bit in bits)
            ):
                clauses.extend(bits)
            else:
                clauses.append(part)
        return clauses or [text.strip()]

    def _clause_support(self, clause: str) -> bool:
        if _outcome(clause) and not (_COMMERCIAL.search(clause) or _ORDER_VERB.search(clause)):
            return True
        facts, _, _ = self.catalog.extract(clause)
        if facts.symptom or (facts.product and _SUPPORT.search(clause)):
            return True
        if len(self.catalog.matching_products(clause)) > 1 and _SUPPORT.search(clause):
            return True
        return bool(_SUPPORT.search(clause))

    def _clause_commercial(self, clause: str) -> bool:
        if _outcome(clause) and not (_COMMERCIAL.search(clause) or _ORDER_VERB.search(clause)):
            return False
        return bool(_COMMERCIAL.search(clause) or _ORDER_VERB.search(clause))

    def _reply(self, bridge: SupportBridge, session_id: UUID, body) -> tuple[str, str]:
        answer, action = self._turn(bridge, session_id, body)
        return self._annotate(body.text, answer), action

    def _annotate(self, text: str, answer: str) -> str:
        note = self.catalog.ambiguous_product_question(text)
        if note and note not in answer:
            return answer.rstrip() + " " + note
        return answer

    def _claims(self, session_id: UUID, text: str) -> bool:
        active = self.resolver.active_for_session(session_id)
        if active is not None and active.stage != Stage.BOT_ACTIVE:
            return not (_COMMERCIAL.search(text) and _outcome(text) is None)
        if active is not None and not _COMMERCIAL.search(text) and self._clarification_fields(text):
            return True
        facts, _, _ = self.catalog.extract(text)
        if facts.symptom or (facts.product and _SUPPORT.search(text)):
            return True
        return bool(_SUPPORT.search(text) and not _COMMERCIAL.search(text))

    def _turn(self, bridge: SupportBridge, session_id: UUID, body) -> tuple[str, str]:
        try:
            return self._advance(bridge, session_id, body)
        except PermissionError:
            raise HTTPException(404, "Диалог не найден.") from None
        except RecommendationUnavailable as error:
            case = SupportCase.model_validate(self.resolver.handoff_unavailable(
                session_id, error.case_id, CaseCommand(request_id=body.request_id, revision=error.revision),
            ))
            return self._render(case, None), "support_source_unavailable"
        except (RequestConflict, InvalidTransition) as error:
            raise HTTPException(409, str(error)) from None

    def _advance(self, bridge: SupportBridge, session_id: UUID, body) -> tuple[str, str]:
        active = self.resolver.active_for_session(session_id)
        if _REQUEST_OPERATOR.search(body.text):
            bridge._authorize(session_id)
            if active is None:
                report = SupportReport(request_id=body.request_id, description=body.text[:1200])
                result = self.resolver.open(session_id, report, handoff=True)
            else:
                result = self.resolver.request_handoff(
                    session_id, active.case_id, CaseCommand(request_id=body.request_id, revision=active.revision),
                )
            return self._render(bridge.get(session_id, result["case_id"]), None), "support_request_operator"
        if active is None or active.stage == Stage.BOT_ACTIVE:
            report = SupportReport(request_id=body.request_id, description=body.text[:1200])
            if active is None:
                case = bridge.open(session_id, report)
            else:
                bridge._authorize(session_id)
                self.resolver.resume(session_id, active.case_id, report, active.revision)
                case = bridge.get(session_id, active.case_id)
            recommendation = None if case.step is None else self._recommendation(session_id, case)
            return self._render(case, recommendation), "support_open" if active is None else "support_resume"
        if active.stage == Stage.INVESTIGATING and active.recommendation is not None and (outcome := _outcome(body.text)):
            case = bridge.record(session_id, active.case_id, StepOutcome(
                request_id=body.request_id, revision=active.revision,
                step_id=active.recommendation.step_id, outcome=outcome,
            ))
            recommendation = None if case.step is None else self._recommendation(session_id, case)
            return self._render(case, recommendation), "support_record"
        if active.stage == Stage.TRIAGE:
            fields = self._clarification_fields(body.text)
            if fields:
                self.resolver.clarify(session_id, active.case_id, Clarification(
                    request_id=body.request_id, revision=active.revision, **fields,
                ))
                case = bridge.get(session_id, active.case_id)
                recommendation = None if case.step is None else self._recommendation(session_id, case)
                return self._render(case, recommendation), "support_clarify"
            case = bridge.get(session_id, active.case_id)
            return self._render(case, None), "support_repeat_question"
        case = bridge.get(session_id, active.case_id)
        recommendation = None if case.step is None else self._recommendation(session_id, case)
        return self._render(case, recommendation), "support_status"

    def _clarification_fields(self, text: str) -> dict:
        facts, _, unknown_version = self.catalog.extract(text)
        fields = {}
        for name in ("product", "symptom", "platform", "version"):
            value = getattr(facts, name)
            if value:
                fields[name] = value
        labeled = _LABELED_PRODUCT.search(text)
        if labeled and "product" not in fields:
            fields["product"] = labeled.group(1).strip()
        if unknown_version:
            fields["version"] = None
        return fields

    def _recommendation(self, session_id: UUID, case):
        try:
            return self.resolver.recommendation(session_id, case.case_id, revision=case.revision)
        except RecommendationUnavailable:
            return None

    def _case_id(self, session_id: UUID) -> UUID:
        active = self.resolver.active_for_session(session_id)
        if active is None:
            raise CaseUnavailable("Support case is unavailable")
        return active.case_id

    def _render(self, case, recommendation) -> str:
        if case.stage == "triage":
            questions = " ".join(QUESTIONS[field] for field in case.missing)
            return "Это техническое обращение. Заказ не изменён. " + questions
        if case.stage == "investigating" and recommendation is not None:
            source = recommendation.source
            return (
                "Один проверенный шаг из опубликованного регламента "
                f"{source.source_id}, ревизия {source.source_revision}. {recommendation.instruction} "
                "Напишите «решено», «не решено» или «не применимо»."
            )
        if case.stage == "investigating":
            return "Подтверждённый шаг сейчас недоступен. Новую инструкцию без источника не выдаю. Заказ не изменён."
        if case.stage == "escalated":
            handoff = self.resolver.get_handoff(case.session_id, case.case_id)
            detail = handoff.summary if handoff is not None else case.handoff_reason
            sources = ""
            if handoff is not None and handoff.sources:
                sources = " Источники: " + ", ".join(
                    f"{source.source_id}@{source.source_revision}" for source in handoff.sources
                ) + "."
            prefix = "" if case.handoff_reason == "user_requested" else (
                "Подтверждённой инструкции для этого случая нет. "
            )
            return f"{prefix}Передаю специалисту. {detail}{sources} Заказ не изменён."
        if case.stage == "resolved":
            return "Диагностика завершена по регламенту. Черновик статьи сохранён и не опубликован. Заказ не изменён."
        return "Техническое обращение обновлено. Заказ не изменён."

    def _public(self, case, include_text=False) -> dict:
        recommendation = case.recommendation
        payload = {
            "session_id": str(case.session_id),
            "case_id": str(case.case_id),
            "stage": case.stage.value,
            "revision": case.revision,
            "product": case.facts.product,
            "version": case.facts.version,
            "platform": case.facts.platform,
            "symptom": case.facts.symptom,
            "completed": [
                {
                    "step_id": item.recommendation.step_id,
                    "outcome": item.result.outcome,
                    "source_id": item.recommendation.source.source_id,
                    "source_revision": item.recommendation.source.source_revision,
                }
                for item in case.history
            ],
            "handoff_reason": None if case.handoff is None else case.handoff.reason,
            "draft_status": None if case.draft is None else case.draft.status,
            "published": False,
        }
        if include_text:
            payload["recommendation"] = None if recommendation is None else {
                "step_id": recommendation.step_id,
                "instruction": recommendation.instruction,
                "source_id": recommendation.source.source_id,
                "source_revision": recommendation.source.source_revision,
            }
            payload["handoff_summary"] = None if case.handoff is None else case.handoff.summary
            payload["handoff_sources"] = [] if case.handoff is None else [
                source.model_dump() for source in case.handoff.sources
            ]
            payload["unanswered"] = [] if case.handoff is None else list(case.handoff.unanswered)
            payload["operator_resolution"] = case.operator_resolution
            payload["draft"] = None if case.draft is None else {
                "title": case.draft.title,
                "status": case.draft.status,
                "sources": [item.source_id for item in case.draft.sources],
            }
        elif recommendation is not None:
            payload["step_id"] = recommendation.step_id
        return payload

    def _bridge(self, request, access, *, db=None) -> SupportBridge:
        def owns(session_id: UUID) -> bool:
            with (nullcontext(db) if db is not None else self.store.transaction()) as connection:
                if not access.protected:
                    return connection.execute(
                        "SELECT 1 FROM sessions WHERE id=?", (str(session_id),),
                    ).fetchone() is not None
                owner = access.client_owner(request)
                if not owner:
                    return False
                return connection.execute(
                    "SELECT 1 FROM session_owners WHERE session_id=? AND owner_hash=?",
                    (str(session_id), owner),
                ).fetchone() is not None

        return SupportBridge(self.resolver, owns, self.resolver.published_sources)

    def _replay(self, db, scope, body):
        from .main import replay
        return replay(db, scope, body)

    @staticmethod
    def _session(db, sid):
        from .main import session_row
        return session_row(db, sid)

    def _bump_session(self, db, sid, session):
        db.execute("UPDATE sessions SET revision=revision+1, updated_at=? WHERE id=?", (now(), sid))
        if self.preserve_preview is not None:
            self.preserve_preview(db, sid, session["revision"])

    def _persist_turn(
        self, db, sid, session, scope, body, customer_text, answer, action, started=None,
    ):
        from .main import remember

        message(db, sid, "customer", customer_text, notify=False)
        if answer is not None:
            message(db, sid, "assistant", answer)
        event(db, sid, "support_turn", action)
        self._bump_session(db, sid, session)
        if started is not None:
            record_metrics(db, sid, session["revision"] + 1, "demo", elapsed_ms(started), None)
        remember(db, scope, body, sid)
