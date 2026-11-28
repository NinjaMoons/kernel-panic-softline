"""Contest profile of the unified application, backed by a read-only local index."""

from contextlib import asynccontextmanager
import os
from pathlib import Path
import sqlite3
from time import perf_counter
from uuid import UUID, NAMESPACE_URL, uuid4, uuid5

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware

from backend.access import Access
from backend.metrics import elapsed_ms
from backend.support_workflow.resolver import InvalidTransition, RevisionConflict

from .accounting_family import accounting_request
from .availability_inquiry import COMMAND as AVAILABILITY_INQUIRY, availability_inquiry
from .missing_sku_handoff import missing_sku_handoff
from .agent_evidence import assess_rules_selection, cite_rules_fact, exact_sku_license_fallback
from .catalog_agent import CatalogAgent, _REQUEST_QUOTE, catalog_agent_from_env, requirements as agent_requirements
from .chat_history import mount_chat_history
from .consultation import _state, consult, keyboard_confirmation
from .decision import apply_decision
from .quote_intent import describe_selected_quote
from . import comparison_resume, family_choice
from .discovery_goals import actions as goal_actions
from .index import Catalog
from .journal import ConsultationJournal, JournalConflict, JournalSessionErased, _redact, saved_receipt
from .owner_case_status import lookup as owner_case_status
from .office_family import office_family_actions
from .planner_routing import after_denial, cloud_history, exportable_fact, hosted_did_not_call, policy_stamp
from .mail_scope import mail_attachment_reply
from .manager_case import ManagerCases, SoftlineOperatorCommand
from .pdf_scope import pdf_request
from .planning import local_planner
from .request_claims import ClaimConflict, RequestClaims
from .snapshots import SnapshotError, current_snapshot, guarded_catalog_commit
from .windows_family import windows_desktop_request


class Turn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    message: str = Field(min_length=1, max_length=2400)
    state: dict | None = None
    selected_offer_id: str | None = Field(default=None, max_length=160)
    session_id: UUID | None = None
    request_id: UUID | None = None
    expected_event_id: UUID | None = None


class FinishSession(BaseModel):
    model_config = ConfigDict(extra="forbid")
    watermark_event_id: UUID


class ComparisonChanged(Exception):
    """The client's explicit recheck no longer refers to the last retained owner event."""


def _private_requirement_handoff(state):
    return {
        "path": "A", "status": "unknown", "state": _state(state),
        "offers": [], "sources": [], "escalate": True,
        "answer": "Для проверки условий, сохранённых в этом диалоге, передаю запрос менеджеру.",
    }


def _continuation_state(raw, *, verified_pair=False):
    state = _state(raw)
    pending = state.get("deferred_goals", {})
    text_fields = (state["query"], state["requirements"], *pending.values())
    if (not verified_pair and not any(text_fields)) or any(_redact(text, len(text)) != text for text in text_fields):
        return None
    if state["clarification"] not in {
        "backup_local", "device_budget", "device_scope", "device_unit", "file_history", "goal", "goal_priority",
        "mail_license", "mail_tier", "photo_scope", "science_duration", "scope", "software_scope", "cal_scope", "purchase_term", "price_cap",
        "desktop_guest", "mail_scope", "mail_attachment", "windows_family", "windows_desktop",
        "office_family", "pdf_scope", "accounting_family", "keyboard_name", "family_choice",
    }:
        state["clarification"] = ""
    state.update(candidate_ids=[], selected_offer_id=None)
    state.pop("compared_offers", None)
    return state


def _clarification_actions(state):
    if state["clarification"] == "keyboard_name" and (confirmation := keyboard_confirmation(state)):
        return [{"label": "Подтвердить название", "message": confirmation[0]}]
    if pending := state.get("deferred_goals"):
        return goal_actions(pending, first=state["clarification"] == "goal_priority")
    if state["clarification"] == "mail_attachment" and (attachment := mail_attachment_reply(state["requirements"])):
        return attachment.actions
    if state["clarification"] == "office_family" and state["query"] == "microsoft office":
        return office_family_actions(state["requirements"])
    if state["clarification"] == "pdf_scope" and (pdf := pdf_request(state["requirements"])):
        if not (pdf.domestic or pdf.signing or pdf.other_constraints):
            if pdf.platforms == ("windows",):
                return [{"label": version, "message": version} for version in ("Windows 10", "Windows 11")]
            if pdf.offline and pdf.platforms:
                return [{"label": "Интернет допустим", "message": "Интернет допустим."}]
    if state.get("device_count") and state.get("clarification") == "device_budget":
        labels = "На весь пакет", "На одно устройство"
    elif state.get("cal_year") and state.get("clarification") == "cal_scope":
        labels = "На устройство", "На пользователя"
    elif state.get("mail_seats") and state.get("clarification") == "mail_license":
        labels = ("Подписка ещё действует", "Подписка просрочена") if state["license_kind"] == "renewal" else (
            "Первичная лицензия", "Продление подписки",
        )
    elif state["clarification"] == "windows_family" and state["query"] == "windows":
        labels = "Для рабочих ПК", "Для сервера"
    elif state["clarification"] == "accounting_family" and (
        (accounting := accounting_request(state["requirements"])) and accounting.generic
    ):
        labels = "1С:Бухгалтерия", "1С:Предприятие"
    elif state["clarification"] == "windows_desktop":
        request = windows_desktop_request(state["requirements"])
        if not request or not request.version:
            return [{"label": f"Windows {version}", "message": version} for version in ("10", "11")]
        if request.edition:
            return []
        labels = "Home", "Pro"
    else:
        return []
    return [{"label": label, "message": label} for label in labels]


class TimedCatalog:
    def __init__(self, catalog):
        self.catalog = catalog
        self.calls = 0
        self.ms = 0.0

    def _read(self, method, *args, **kwargs):
        started = perf_counter()
        self.calls += 1
        try:
            return method(*args, **kwargs)
        finally:
            self.ms += elapsed_ms(started)

    def search(self, *args, **kwargs):
        return self._read(self.catalog.search, *args, **kwargs)

    def get(self, *args, **kwargs):
        return self._read(self.catalog.get, *args, **kwargs)

    def get_many(self, offer_ids):
        return self._read(self.catalog.get_many, offer_ids)

    def recover(self, *args, **kwargs):
        return self._read(self.catalog.recover, *args, **kwargs)

    def exact_identifier(self, *args, **kwargs):
        return self._read(self.catalog.exact_identifier, *args, **kwargs)

    def variants(self, *args, **kwargs):
        return self._read(self.catalog.variants, *args, **kwargs)

    def manifest(self):
        return self.catalog.manifest()


def contest_profile(root: Path):
    path = Path(os.getenv("IK5_SOFTLINE_INDEX") or root / "data" / "softline" / "index.sqlite3")
    snapshot_dir = os.getenv("IK5_SOFTLINE_SNAPSHOT_DIR")
    dist = root / "frontend" / "dist"
    agent = catalog_agent_from_env()
    local_on_deny = os.getenv("IK5_SOFTLINE_LOCAL_PLANNER_ON_DENY") == "1"
    if local_on_deny and getattr(agent, "provider_name", None) not in {"openai", "gemini"}:
        raise ValueError("Local planner on denial requires a configured hosted catalog agent")
    planner = local_planner() if agent is None or local_on_deny else None
    if local_on_deny and planner is None:
        raise ValueError("Local planner on denial requires IK5_SOFTLINE_MODEL")
    hosted = isinstance(agent, CatalogAgent) and agent.provider_name in {"openai", "gemini"}
    hosted_policy = policy_stamp(agent) if hosted else None
    published_hints = None
    if hint_path := os.getenv("IK5_SOFTLINE_QUESTION_HINTS_FILE"):
        from .enrichment_lookup import PublishedQuestionHints
        published_hints = PublishedQuestionHints(hint_path)
    quote_enabled = os.getenv("IK5_SOFTLINE_QUOTE", "0") == "1"
    journal_enabled = os.getenv("IK5_SOFTLINE_JOURNAL", "0") == "1"
    knowledge_enabled = os.getenv("IK5_SOFTLINE_KNOWLEDGE", "0") == "1"
    memory_enabled = os.getenv("IK5_SOFTLINE_SESSION_MEMORY", "0") == "1"
    reviewed_memory = os.getenv("IK5_SOFTLINE_REVIEWED_MEMORY", "0") == "1"
    verified_facts = os.getenv("IK5_SOFTLINE_VERIFIED_CATALOG_FACT", "0") == "1"
    if reviewed_memory and not (knowledge_enabled and memory_enabled):
        raise ValueError("Reviewed catalog memory requires the knowledge registry and session memory")
    continuation_enabled = os.getenv("IK5_SOFTLINE_SESSION_CONTINUATION", "0") == "1"
    worker_seconds = int(os.getenv("IK5_SOFTLINE_SESSION_WORKER_SECONDS", "0"))
    if worker_seconds < 0 or (worker_seconds and not memory_enabled):
        raise ValueError("Softline session worker requires session memory and a positive interval or zero to disable")
    if memory_enabled and not journal_enabled:
        raise ValueError("Softline session memory requires the protected journal")
    if continuation_enabled and not journal_enabled:
        raise ValueError("Softline session continuation requires the protected journal")
    if knowledge_enabled and not (quote_enabled and journal_enabled):
        raise ValueError("Softline knowledge feedback requires the protected manager screen and journal")
    if agent is not None and not journal_enabled:
        raise ValueError("Softline catalog agent requires the protected journal")
    if agent is not None and not quote_enabled:
        # The existing operator login/queue is mounted by the manager/quote feature.
        raise ValueError("Softline catalog agent requires the protected manager screen (IK5_SOFTLINE_QUOTE=1)")
    access = Access("protected", os.getenv("IK5_MANAGER_PASSWORD", "")) if quote_enabled or journal_enabled else None
    journal = None
    if journal_enabled:
        journal_path = Path(os.getenv("IK5_SOFTLINE_JOURNAL_DB") or root / "data" / "softline" / "journal.sqlite3")
        idle = int(os.getenv("IK5_SOFTLINE_SESSION_IDLE_SECONDS", "120")) if memory_enabled else None
        journal = ConsultationJournal(journal_path, memory_idle_seconds=idle)
    model_claims_enabled = agent is not None or planner is not None
    receipts = RequestClaims(journal) if journal is not None and (model_claims_enabled or quote_enabled) else None

    @asynccontextmanager
    async def lifespan(_app):
        if worker_seconds:
            async with journal.memory.background_worker(worker_seconds):
                yield
        else:
            yield

    app = FastAPI(title="KERNEL PANIC · Подбор ПО", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    hosts = ["127.0.0.1", "localhost", "testserver"]
    hosts.extend(host.strip() for host in os.getenv("IK5_SOFTLINE_HOSTS", "").split(",") if host.strip())
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=hosts)
    knowledge = None
    if knowledge_enabled:
        from .feedback import FeedbackKnowledge, feedback_router
        knowledge_path = Path(os.getenv("IK5_SOFTLINE_KNOWLEDGE_DB") or root / "data" / "softline" / "knowledge.sqlite3")
        knowledge = FeedbackKnowledge(knowledge_path)
        if agent is not None and hasattr(agent, "support_lookup"):
            agent.support_lookup = knowledge.answer
        app.include_router(feedback_router(knowledge, journal, access))

    def resolve_snapshot():
        try:
            return current_snapshot(snapshot_dir) if snapshot_dir else None
        except SnapshotError as error:
            raise HTTPException(503, "Текущая версия каталога временно недоступна.") from error

    def open_catalog(snapshot):
        index = snapshot.path if snapshot else path
        if not index.is_file():
            raise HTTPException(503, "Каталог ещё не загружен.")
        return Catalog(index)

    def catalog():
        return open_catalog(resolve_snapshot())

    if knowledge is not None:
        knowledge.catalog_revision = lambda: catalog().manifest()["revision"]
        if reviewed_memory:
            from .reviewed_memory import ReviewedMemory
            from .review_source_queue import mount_review_source_queue
            knowledge.reviewed_memory = ReviewedMemory(knowledge, journal, catalog)
            mount_review_source_queue(app, knowledge, access)

    if quote_enabled:
        from .quote import mount_quote
        quote_db = Path(os.getenv("IK5_SOFTLINE_QUOTE_DB") or root / "data" / "softline" / "quote.sqlite3")
        def guard_quote(index_path, revision):
            return guarded_catalog_commit(snapshot_dir, index_path, revision, fallback_path=path)
        mount_quote(app, catalog, quote_db, access=access, commit_guard=guard_quote if snapshot_dir else None,
                    journal_provider=(lambda: journal) if journal is not None else None)

    def journal_owner(request: Request):
        access.check_origin(request)
        owner = access.client_owner(request)
        if owner is None:
            raise HTTPException(428, "Откройте страницу консультации, чтобы начать защищённый сеанс.")
        return owner

    if journal is not None:
        mount_chat_history(app, journal, journal_owner)

        if receipts is not None:
            @app.get("/api/softline/journal/sessions/{session_id}/requests/{request_id}/progress")
            def consultation_progress(session_id: UUID, request_id: UUID, request: Request, response: Response):
                response.headers["Cache-Control"] = "no-store"
                progress = receipts.progress(journal_owner(request), session_id, request_id)
                if progress is None:
                    raise HTTPException(404, "Запрос не найден.", headers={"Cache-Control": "no-store"})
                return progress

            @app.get("/api/softline/journal/sessions/{session_id}/requests/{request_id}")
            def saved_consultation(session_id: UUID, request_id: UUID, request: Request, response: Response):
                response.headers["Cache-Control"] = "no-store"
                receipt = receipts.receipt(journal_owner(request), session_id, request_id)
                if receipt is None:
                    raise HTTPException(404, "Сохранённого ответа нет.", headers={"Cache-Control": "no-store"})
                return receipt

        @app.get("/api/softline/journal/bootstrap")
        def initialize_journal(request: Request, response: Response):
            response.headers["Cache-Control"] = "no-store"
            access.bootstrap(request, response)
            return {"status": "ok"}

        @app.get("/api/softline/journal/sessions/{session_id}")
        def session_events(session_id: UUID, request: Request, response: Response):
            response.headers["Cache-Control"] = "no-store"
            return journal.events(journal_owner(request), session_id)

        if continuation_enabled:
            @app.get("/api/softline/journal/sessions/{session_id}/continuation")
            def session_continuation(session_id: UUID, request: Request, response: Response):
                response.headers["Cache-Control"] = "no-store"
                continuation = journal.latest_continuation(journal_owner(request), session_id)
                if continuation is None or continuation.get("revision") != catalog().manifest()["revision"]:
                    return None
                state = _continuation_state(continuation.get("state"), verified_pair=bool(continuation.get("comparison_basis")))
                if state is None:
                    return None
                result = {"event_id": continuation["event_id"], "state": state}
                if (continuation.get("comparison_basis") or {}).get("purchase"):
                    state["comparison_event_id"] = continuation["event_id"]
                    result["actions"] = [comparison_resume.ACTION]
                elif state.get("family_choice"):
                    actions = family_choice.resume_actions(catalog(), state, continuation.get("family_offers"))
                    if not actions:
                        return None
                    result["actions"] = actions
                elif actions := _clarification_actions(state):
                    result["actions"] = actions
                return result

        @app.delete("/api/softline/journal/sessions/{session_id}")
        def delete_session(session_id: UUID, request: Request, response: Response):
            response.headers["Cache-Control"] = "no-store"
            return {"deleted": journal.erase_session(journal_owner(request), session_id)}

        if journal.memory is not None:
            @app.get("/api/softline/journal/sessions/{session_id}/memory")
            def session_memory_status(session_id: UUID, request: Request, response: Response):
                response.headers["Cache-Control"] = "no-store"
                return journal.memory.status(journal_owner(request), session_id)

            @app.post("/api/softline/journal/sessions/{session_id}/finish", status_code=202)
            def finish_session(session_id: UUID, body: FinishSession, request: Request, response: Response):
                owner = journal_owner(request)
                no_store = {"Cache-Control": "no-store"}
                try:
                    status = journal.memory.finish(owner, session_id, body.watermark_event_id)
                except JournalConflict as error:
                    raise HTTPException(409, "В диалоге появилась новая реплика.", headers=no_store) from error
                if status is None:
                    raise HTTPException(404, "Диалог недоступен.", headers=no_store)
                response.headers.update(no_store)
                return status

        if quote_enabled:
            cases = ManagerCases(journal)
            from .demand_groups import mount_demand_groups
            mount_demand_groups(app, journal, access)

            @app.get("/api/softline/journal/manager/metrics", dependencies=[Depends(access.require_manager)])
            def retained_metrics(response: Response):
                from .pilot_metrics import pilot_metrics
                response.headers["Cache-Control"] = "no-store"
                return pilot_metrics(journal)

            @app.get("/api/softline/journal/manager/recent", dependencies=[Depends(access.require_manager)])
            def recent_events(response: Response):
                response.headers["Cache-Control"] = "no-store"
                return journal.recent()

            @app.get("/api/softline/journal/manager/inbox", dependencies=[Depends(access.require_manager)])
            def pending_manager_cases(response: Response, after: int = Query(0, ge=0, le=2**63 - 1)):
                from .manager_inbox import pending_handoffs
                response.headers["Cache-Control"] = "no-store"
                return pending_handoffs(journal, after)

            @app.get("/api/softline/journal/manager/repeated-gaps", dependencies=[Depends(access.require_manager)])
            def repeated_gaps(response: Response, offset: int = Query(0, ge=0)):
                response.headers["Cache-Control"] = "no-store"
                return cases.repeated_catalog_gaps(offset)

            @app.get("/api/softline/journal/manager/cases/{event_id}", dependencies=[Depends(access.require_manager)])
            def open_manager_case(event_id: UUID, response: Response):
                response.headers["Cache-Control"] = "no-store"
                try:
                    return cases.open(event_id)
                except LookupError as error:
                    raise HTTPException(404, str(error)) from None

            @app.post("/api/softline/journal/manager/cases/{event_id}/operator", dependencies=[Depends(access.require_manager)])
            def reply_to_client(event_id: UUID, command: SoftlineOperatorCommand, response: Response):
                response.headers["Cache-Control"] = "no-store"
                try:
                    return cases.reply(event_id, command)
                except LookupError as error:
                    raise HTTPException(404, str(error)) from None
                except (RevisionConflict, JournalConflict, JournalSessionErased) as error:
                    raise HTTPException(409, str(error)) from None
                except InvalidTransition as error:
                    raise HTTPException(422, str(error)) from None

    @app.exception_handler(sqlite3.Error)
    async def unavailable(_request, _error):
        from fastapi.responses import JSONResponse
        return JSONResponse({"detail": "Каталог временно недоступен."}, status_code=503)

    @app.get("/api/health")
    def health():
        snapshot = resolve_snapshot()
        manifest = open_catalog(snapshot).manifest()
        if snapshot:
            manifest["published_at"] = snapshot.published_at
            if snapshot.index_sha256:
                manifest["index_sha256"] = snapshot.index_sha256
        features = {"quote": quote_enabled, "model": agent is not None or planner is not None, "journal": journal_enabled,
                    "knowledge": knowledge_enabled}
        if journal_enabled and quote_enabled:
            features["manager_inbox"] = True
        if agent is not None:
            features["catalog_agent"] = "configured"
            features["provider_configured"] = getattr(agent, "provider", None) is not None
        if local_on_deny:
            features["local_planner_on_cloud_deny"] = True
        if memory_enabled:
            features["session_memory"] = True
        if reviewed_memory:
            features["reviewed_memory"] = True
            features["review_source_queue"] = True
        if verified_facts:
            features["verified_catalog_fact"] = True
        if worker_seconds:
            features["session_memory_worker"] = True
        if continuation_enabled:
            features["session_continuation"] = True
        if published_hints is not None:
            hint_lookup = published_hints.get()
            features["question_hints"] = hint_lookup is not None and hint_lookup.catalog_revision == manifest["revision"]
        return {"status": "ok", "profile": "softline", "catalog": manifest, "features": features}

    @app.get("/api/softline/search")
    def search(q: str = Query(min_length=1, max_length=400), limit: int = Query(default=8, ge=1, le=12)):
        return {"offers": catalog().search(q, limit=limit)}

    def build_turn(body, previous, started, check_active=None, billing_operation=None, report_tool=None, owner_session=None):
        if body.message == AVAILABILITY_INQUIRY:
            measured = TimedCatalog(catalog())
            result = availability_inquiry(measured, journal if quote_enabled else None, owner_session,
                                          selected_offer_id=body.selected_offer_id, expected_event_id=body.expected_event_id)
            continuation = None
            if result["sources"] and body.expected_event_id and owner_session:
                anchor = str(body.expected_event_id)
                same_receipt = (previous or {}).get("journal", {}).get("event_id") == anchor
                saved = journal.latest_continuation(*owner_session) if continuation_enabled else None
                revision = result["sources"][0]["revision"]
                prior_state = None
                if saved and saved["event_id"] == anchor and saved["revision"] == revision:
                    prior_state = saved["state"]
                elif same_receipt:
                    prior_state = previous.get("state")
                if prior_state:
                    # Carry buyer requirements, without restoring another list or a comparison action.
                    keys = ("query", "requirements", "path", "license_kind", "mail_seats", "device_count", "device_personal")
                    retained = _state(prior_state)
                    result["state"].update({key: retained[key] for key in keys})
                    resume = _continuation_state(result["state"])
                    if continuation_enabled and resume:
                        continuation = {"revision": revision, "state": resume}
                if agent is not None and same_receipt:
                    result["agent_requirements"] = agent_requirements("", previous)
            result["features"] = {"quote": quote_enabled}
            result["telemetry"] = {"mode": "catalog_rules", "model_applied": False, "model_calls": 0,
                                   "retrieval_calls": measured.calls, "retrieval_ms": round(measured.ms, 3),
                                   "elapsed_ms": elapsed_ms(started), "input_tokens": 0, "output_tokens": 0,
                                   "provider_cost_usd": "0"}
            return result, continuation, False
        if body.message == comparison_resume.RECHECK:
            saved = journal.latest_continuation(*owner_session) if continuation_enabled and owner_session else None
            marker = (body.state or {}).get("comparison_event_id")
            if (not saved or not marker or marker != saved["event_id"] or body.selected_offer_id
                    or (body.expected_event_id and str(body.expected_event_id) != marker)
                    or not (saved.get("comparison_basis") or {}).get("purchase")):
                raise ComparisonChanged
            measured = TimedCatalog(catalog())
            if measured.manifest()["revision"] != saved["revision"]:
                raise ComparisonChanged
            result = comparison_resume.recheck(measured, saved)
            if result is None or catalog().manifest()["revision"] != saved["revision"]:
                raise ComparisonChanged
            current = journal.latest_continuation(*owner_session)
            if not current or current["event_id"] != marker:
                raise ComparisonChanged
            saved.pop("event_id")
            result["features"] = {"quote": quote_enabled}
            result["telemetry"] = {"mode": "catalog_rules", "model_calls": 0, "model_applied": False,
                                   "input_tokens": 0, "output_tokens": 0, "provider_cost_usd": "0",
                                   "retrieval_calls": measured.calls, "retrieval_ms": round(measured.ms, 3),
                                   "elapsed_ms": elapsed_ms(started)}
            return result, saved, False
        state = body.state if agent is None else (previous or {}).get("state")
        selected = body.selected_offer_id
        if agent is not None and selected is not None:
            known = _state(state)
            shown = {row.get("offer_id") for row in (previous or {}).get("offers", []) if isinstance(row, dict)}
            if selected not in shown and selected not in known["candidate_ids"] and selected != known["selected_offer_id"]:
                raise HTTPException(409, "Этой позиции нет в текущей подборке. Обновите диалог.")
        if owner_session and (status := owner_case_status(journal, *owner_session, body.message)):
            receipt, answer, actions = status
            saved = journal.latest_continuation(*owner_session) if continuation_enabled else None
            if saved:
                saved.pop("event_id", None)
                saved.pop("comparison_basis", None)
            result = {"path": "C", "status": "clarify" if actions else "answered", "answer": answer,
                      "state": _state(state), "case_status": receipt, "actions": actions, "offers": [], "sources": [],
                      "features": {"quote": quote_enabled},
                      "telemetry": {"mode": "owner_case_status", "model_applied": False, "model_calls": 0,
                                    "input_tokens": 0, "output_tokens": 0, "provider_cost_usd": "0",
                                    "retrieval_calls": 0, "retrieval_ms": 0, "elapsed_ms": elapsed_ms(started)}}
            return result, saved, False
        measured = None
        result = None
        planning = {}
        catalog_mode = None
        if reviewed_memory and not (previous or {}).get("agent_requirements"):
            from .feedback import REVIEW_TTL
            measured = TimedCatalog(catalog())
            fact_question = body.message
            if selected is not None:
                from .verified_catalog_fact import selected_fact_question
                receipt = previous
                if receipt is None and owner_session:
                    latest = journal.events(*owner_session, limit=1)
                    receipt = latest[0] if latest else None
                    if body.expected_event_id and (receipt or {}).get("event_id") != str(body.expected_event_id):
                        receipt = None
                fact_question = selected_fact_question(body.message, selected, receipt, measured.manifest()["revision"])
            if fact_question:
                result = knowledge.reviewed_memory.answer(fact_question, measured, REVIEW_TTL)
            if result:
                sku = result["sources"][0]["offer_id"]
                result["state"] = _state(state) if selected else _state(None)
                result["state"].update(candidate_ids=[sku], selected_offer_id=sku)
                catalog_mode = "reviewed_memory"
        if verified_facts and result is None and selected is None and not (previous or {}).get("agent_requirements"):
            from .verified_catalog_fact import verified_catalog_fact
            measured = measured or TimedCatalog(catalog())
            result = verified_catalog_fact(measured, body.message)
            if result is not None:
                catalog_mode = "catalog_verified_fact"
                planning["model_applied"] = False
        if (hosted and selected is None and catalog_mode in {"catalog_verified_fact", "reviewed_memory"}
                and exportable_fact(agent.policy, body.message, measured.manifest()["revision"], result)):
            planning["hosted_context_policy"] = hosted_policy
        agent_previous, context_approved = cloud_history(previous, hosted_policy) if hosted else (previous, True)
        full_needs = agent_requirements(body.message, previous) if agent is not None else {}
        wire_needs = agent_requirements(body.message, agent_previous) if hosted else full_needs
        private_conditions = hosted and full_needs != wire_needs
        local_selection = hosted and selected is not None and not context_approved
        if result is None and private_conditions and _REQUEST_QUOTE.search(body.message):
            result = _private_requirement_handoff(state)
            catalog_mode = "catalog_rules"
        if agent is not None and result is None and not local_selection:
            measured = TimedCatalog(catalog())
            try:
                result, planning = agent.run(measured, body.message, agent_previous, selected,
                                             quote_enabled=quote_enabled, check_active=check_active,
                                             billing_operation=billing_operation,
                                             **({"report_tool": report_tool} if isinstance(agent, CatalogAgent) else {}))
                if (hosted and result is not None and type(planning.get("model_calls")) is int
                        and planning["model_calls"] > 0):
                    if private_conditions and (result.get("quote_calculation") or result.get("assessment")
                                               or result.get("status") == "results"):
                        result = _private_requirement_handoff(state)
                        planning.update(mode="api_degraded", model_applied=False)
                    else:
                        planning["hosted_context_policy"] = hosted_policy
            except JournalConflict:
                raise
            except Exception:
                # Provider progress is unknown after an unexpected runtime error.
                # Preserve a usable rules response without starting another paid attempt.
                local = getattr(getattr(agent, "provider", None), "profile", None) == "ollama"
                planning = {"mode": "open_weight_degraded" if local else "api_degraded",
                            "model_status": "failed", "model_applied": False, "model_calls": None,
                            "input_tokens": None, "output_tokens": None, "provider_cost_usd": "0" if local else None}
        local_route = local_selection or (local_on_deny and hosted_did_not_call(planning))
        if local_route:
            # The hosted gate may already have answered through the support lookup without inference.
            sources = (result or {}).get("sources") or []
            catalog_mode = ("reviewed_knowledge" if sources and (result or {}).get("status") == "answered"
                            and all(source.get("kind") == "knowledge" for source in sources) else "catalog_rules")
            planning = {"model_status": "outbound_blocked", "model_applied": False,
                        "tool_observations": planning.get("tool_observations", [])}
        mode = catalog_mode or ("api_agent" if result is not None else "catalog_rules")
        knowledge_lookup = False
        if result is None:
            needs = full_needs if agent is not None else agent_requirements(body.message, previous)
            result = knowledge.answer(body.message) if knowledge and not selected else None
            knowledge_lookup = result is not None
            if knowledge_lookup:
                result["state"] = _state(state)
                mode = "reviewed_knowledge"
            else:
                measured = measured or TimedCatalog(catalog())
                from .manufacturer_code import owner_fit_choice
                result, state = owner_fit_choice(measured, journal, owner_session, state, body.message,
                                                 selected, body.expected_event_id)
                if result is None:
                    result = consult(measured, body.message, state, selected_offer_id=selected)
                hint_lookup = published_hints.get() if published_hints is not None else None
                if hint_lookup and (enriched := hint_lookup.answer(measured, body.message, result)):
                    result, mode = enriched, "question_hint"
                if local_on_deny and local_route and mode != "question_hint":
                    result, planning = after_denial(planner, measured, body.message, state, selected, result, check_active,
                                                    gate="unapproved_selection" if local_selection else "outbound_blocked")
                elif planner is not None and agent is None:
                    result, planning = planner.refine(measured, body.message, state, selected, result)
                def offered_source(sku):
                    try:
                        return journal.offered_source(*owner_session, sku, selected=selected,
                                                      expected_event=body.expected_event_id)
                    except sqlite3.Error:
                        return None

                cite_rules_fact(measured, result, body.message, offered_source=offered_source if owner_session else None)
                if needs:
                    assess_rules_selection(measured, result, needs)
                    exact_sku_license_fallback(measured, result, body.message, needs)
                if mode == "catalog_rules" and not planning.get("model_applied") and not selected:
                    missing_sku_handoff(measured, body.message, result,
                                        manager_available=journal is not None and quote_enabled)
                previous_decision = state.get("decision") if isinstance(state, dict) else None
                apply_decision(result, body.message, previous_decision if isinstance(previous_decision, dict) else None)
                if (mode == "catalog_rules" and quote_enabled and _REQUEST_QUOTE.search(body.message)
                        and not planning.get("model_applied")):
                    quote_selection = selected
                    if not quote_selection and owner_session and isinstance(state, dict):
                        previous_sku = state.get("selected_offer_id")
                        if isinstance(previous_sku, str) and offered_source(previous_sku):
                            quote_selection = previous_sku
                    describe_selected_quote(result, body.message, quote_selection, quote_enabled)
        if agent is not None:
            result["agent_requirements"] = full_needs
        if hosted and agent.policy.approves(body.message, (measured or catalog()).manifest()["revision"]):
            result["hosted_requirements"] = {"policy": hosted_policy, "values": wire_needs}
        continuation = None
        if continuation_enabled and measured is not None:
            try:
                revision = measured.manifest()["revision"]
                basis = (comparison_resume.capture(journal, owner_session, result, body.message, revision)
                         if owner_session else None)
                saved_state = _continuation_state(result["state"], verified_pair=bool(basis))
                if saved_state is not None:
                    continuation = {"revision": revision, "state": saved_state}
                    if basis:
                        continuation["comparison_basis"] = basis
                if continuation and saved_state.get("family_choice") and result["status"] == "clarify":
                    # Only server-rendered sources are eligible for an owner-scoped resumption.
                    refs = [src["offer_id"] for src in result.get("sources", [])
                            if src.get("url") and src.get("revision") == continuation["revision"]]
                    if refs and refs == result["state"].get("candidate_ids"):
                        continuation["family_offers"] = refs
            except (HTTPException, sqlite3.Error):
                pass
        result["telemetry"] = {
            "mode": mode,
            "retrieval_calls": measured.calls if measured else 0,
            "retrieval_ms": round(measured.ms, 3) if measured else 0,
            "elapsed_ms": elapsed_ms(started),
            "model_calls": 0, "input_tokens": 0, "output_tokens": 0,
            "provider_cost_usd": "0", "infrastructure_cost": None,
            **planning,
        }
        result["features"] = {"quote": quote_enabled}
        if result["status"] == "clarify" and not result.get("actions"):
            if actions := _clarification_actions(_state(result["state"])):
                result["actions"] = actions
        return result, continuation, knowledge_lookup

    @app.post("/api/softline/consult")
    def consultation(body: Turn, request: Request, response: Response):
        started = perf_counter()
        response.headers["Cache-Control"] = "no-store"
        event_scope = None
        stock_request = body.message == AVAILABILITY_INQUIRY
        claims = receipts if model_claims_enabled or stock_request else None
        if journal is not None:
            owner = journal_owner(request)
            if (agent is not None or stock_request) and (body.session_id is None or body.request_id is None):
                raise HTTPException(422, "Для этого диалога нужны session_id и request_id.")
            event_scope = (owner, body.session_id or uuid5(NAMESPACE_URL, "softline:" + owner), body.request_id or uuid4())
        claim = None
        try:
            if claims is not None and body.session_id is not None and body.request_id is not None:
                claim = claims.begin(event_scope, body.message, body.selected_offer_id, expected_event_id=body.expected_event_id,
                                     client_state=body.state if agent is None and planner is not None else None)
                if claim.result is not None:
                    return claim.result
            if (continuation_enabled and event_scope and not (claim and claim.previous_result)
                    and not body.selected_offer_id and body.state and not body.state.get("candidate_ids")
                    and body.state.get("clarification") == "family_choice"):
                state = _state(body.state)
                if family_choice.is_choice_reply(state, body.message):
                    saved = journal.latest_continuation(*event_scope[:2])
                    if (saved and state == saved.get("state")
                            and (not body.expected_event_id or str(body.expected_event_id) == saved["event_id"])):
                        active = catalog()
                        refs = saved.get("family_offers")
                        if (saved["revision"] == active.manifest()["revision"]
                                and family_choice.resume_actions(active, state, refs)):
                            body = body.model_copy(update={"state": {**state, "candidate_ids": refs}})
            result, continuation, knowledge_lookup = build_turn(
                body, claim.previous_result if claim else None, started,
                owner_session=event_scope[:2] if event_scope else None,
                check_active=(lambda: claims.check_active(claim)) if claim else None,
                report_tool=(lambda name: claims.observed_tool(claim, name)) if claim else None,
                billing_operation=uuid5(NAMESPACE_URL, "|".join(claim.key)).hex if claim else None,
            )
            if event_scope is None:
                return result
            outcome = "manager_request" if result.pop("escalate", None) or (knowledge_lookup and result["status"] == "unknown") else None
            if claim is not None:
                return claims.finish(claim, body.message, result, outcome=outcome, continuation=continuation)
            try:
                event = journal.record(*event_scope, body.message, result, outcome=outcome, continuation=continuation)
                result["journal"] = saved_receipt(event)
            except sqlite3.Error:
                result["journal"] = {"status": "unavailable"}
            return result
        except ComparisonChanged:
            if claim is not None:
                claims.abort(claim)
            raise HTTPException(409, "Сравнение больше недоступно. Заново выберите две позиции.") from None
        except JournalSessionErased:
            raise HTTPException(409, "История диалога удалена. Начните новый диалог.") from None
        except ClaimConflict as error:
            if claim is not None:
                claims.abort(claim)
            detail = {
                "request_in_progress": "Эта реплика уже обрабатывается.",
                "session_busy": "Дождитесь ответа на предыдущую реплику.",
                "stale_revision": "Диалог уже изменился. Обновите его перед продолжением.",
                "indeterminate": "Обработка предыдущей попытки прервалась. Обновите диалог.",
            }.get(error.kind, "Этот идентификатор уже относится к другой реплике.")
            raise HTTPException(409, detail, headers={"Cache-Control": "no-store"}) from None
        except JournalConflict:
            if claim is not None:
                claims.abort(claim)
            raise HTTPException(409, "Этот идентификатор уже относится к другой реплике.") from None
        except Exception:
            if claim is not None:
                claims.abort(claim)
            elif event_scope is not None and claims is None:
                try:
                    journal.record(*event_scope, body.message, outcome="error")
                except (JournalConflict, sqlite3.Error):
                    pass
            raise

    if (dist / "assets").is_dir():
        app.mount("/assets", StaticFiles(directory=dist / "assets"), name="assets")

    @app.get("/")
    @app.get("/client")
    def client():
        return RedirectResponse("/softline")

    @app.get("/softline")
    def browser(request: Request):
        page = dist / "index.html"
        if not page.is_file():
            raise HTTPException(503, "Клиентский интерфейс нужно собрать.")
        response = FileResponse(page)
        if journal_enabled:
            response.headers["Cache-Control"] = "no-store"
            access.bootstrap(request, response)
        return response

    return app
