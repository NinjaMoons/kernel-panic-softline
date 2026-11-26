"""Opt-in application factory using the same session and approval API as the MVP."""

from contextlib import asynccontextmanager
from hashlib import sha256
import os
from pathlib import Path
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
import httpx
from pydantic import Field, model_validator

from backend.access import Access
from backend.agent import Agent
from backend.dataset import StrictModel
from backend.domain import Order, escalate_to_manager, mentioned_products, public_order
from backend.intent import PlanRejected, fold
from backend.main import ROOT, create_app, remember, replay, session_row
from backend.store import Store, event, message, snapshot, write_order

from .catalog import Catalog, load_architect_qa
from .models import Assessment, CandidateSolution, Requirements, SKU
from .order import prepare_order
from .planner import QUESTIONS, UnconfirmedRequirements, read_plan
from .solver import solve


PROPOSAL_SCHEMA = """
CREATE TABLE IF NOT EXISTS sa_proposals (
    session_id TEXT PRIMARY KEY REFERENCES sessions(id),
    proposal_id TEXT NOT NULL,
    revision INTEGER NOT NULL,
    payload TEXT NOT NULL,
    selected_id TEXT
)
"""
Revision = Annotated[int, Field(ge=0)]
ProposalId = Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")]
OptionId = Annotated[str, Field(pattern=r"^SA-[0-9A-F]{10}$")]


class CompareRequest(StrictModel):
    requirements: Requirements
    skus: list[SKU] = Field(min_length=2, max_length=12)

    @model_validator(mode="after")
    def distinct_skus(self):
        if len(set(self.skus)) != len(self.skus):
            raise ValueError("Comparison SKUs must be distinct")
        return self


class Selection(StrictModel):
    proposal_id: ProposalId
    option_id: OptionId
    revision: Revision


class Confirmation(Selection):
    request_id: UUID = Field(strict=False)
    confirmation_text: str = Field(min_length=1, max_length=80)


class ConsultRequest(StrictModel):
    text: str = Field(min_length=1, max_length=2000)
    proposal_id: ProposalId | None = None


def owned_session(db, sid: str, request: Request, access: Access):
    if access.protected and db.execute(
        "SELECT 1 FROM session_owners WHERE session_id=? AND owner_hash=?",
        (sid, access.client_owner(request)),
    ).fetchone() is None:
        raise HTTPException(404, "Диалог не найден.")
    return session_row(db, sid)


def active_proposal(db, sid: str):
    return db.execute("SELECT * FROM sa_proposals WHERE session_id=?", (sid,)).fetchone()


def save_proposal(db, session, assessment: Assessment):
    sid = session["id"]
    revision = session["revision"]
    payload = assessment.model_dump_json()
    pid = sha256(f"{sid}:{revision}:{payload}".encode()).hexdigest()[:32]
    db.execute("""
        INSERT INTO sa_proposals (session_id,proposal_id,revision,payload) VALUES (?,?,?,?)
        ON CONFLICT(session_id) DO UPDATE SET
            proposal_id=excluded.proposal_id, revision=excluded.revision,
            payload=excluded.payload, selected_id=NULL
        WHERE sa_proposals.proposal_id != excluded.proposal_id
    """, (sid, pid, revision, payload))
    return {"proposal_id": pid, "revision": revision, "assessment": assessment}


def check_selection(db, session, body: Selection, catalog: Catalog) -> tuple[Assessment, CandidateSolution]:
    proposal = active_proposal(db, session["id"])
    if (body.revision != session["revision"] or proposal is None
            or proposal["proposal_id"] != body.proposal_id or proposal["revision"] != body.revision):
        raise HTTPException(409, "Заявка или подбор изменились. Создайте новый подбор.")
    assessment = Assessment.model_validate_json(proposal["payload"])
    if assessment.catalog_revision != catalog.revision:
        raise HTTPException(409, "Версия каталога изменилась. Создайте новый подбор.")
    option = next((candidate for candidate in assessment.candidates if candidate.id == body.option_id), None)
    if option is None:
        raise HTTPException(404, "Вариант в этом подборе отсутствует.")
    return assessment, option


def pick_order(session, option, requirements, dataset):
    before = Order.model_validate_json(session["order_state"])
    try:
        after, total = prepare_order(before, option, requirements, dataset, session["revision"])
    except PlanRejected as error:
        raise HTTPException(409, str(error)) from None
    return before, after, total


def confirmation_phrase(option_id: str, proposal_id: str) -> str:
    return f"Подтверждаю перенос {option_id} {proposal_id}"


def apply_option(db, session, option, assessment, phrase, dataset, catalog):
    sid = session["id"]
    before, after, total = pick_order(session, option, assessment.requirements, dataset)
    message(db, sid, "customer", phrase)
    message(db, sid, "assistant", f"Перенёс вариант {option.id}. Базовый расчёт заявки {total} ₽.")
    event(db, sid, "solution_applied",
          f"{option.id} · {catalog.revision} · " + ", ".join(f"{p.sku} × {p.quantity}" for p in option.lines))
    if current_reasons := escalate_to_manager(after):
        event(db, sid, "escalated", "На согласовании: " + ", ".join(current_reasons))
    write_order(db, session, before, after, session["mode"], dataset)


def build_router(store: Store, access: Access, catalog: Catalog, agent: Agent) -> APIRouter:
    router = APIRouter(prefix="/api/sessions/{session_id}/solution-architect", tags=["Solution Architect"])

    @router.post("/recommend")
    def recommend(session_id: UUID, body: Requirements, request: Request):
        with store.transaction(write=True) as db:
            session = owned_session(db, str(session_id), request, access)
            return save_proposal(db, session, solve(body, catalog))

    @router.post("/compare")
    def compare(session_id: UUID, body: CompareRequest, request: Request):
        with store.transaction(write=True) as db:
            session = owned_session(db, str(session_id), request, access)
            assessment = solve(body.requirements, catalog, mode="compare", compare_skus=body.skus)
            return save_proposal(db, session, assessment)

    @router.post("/consult")
    def consult(session_id: UUID, body: ConsultRequest, request: Request):
        sid = str(session_id)
        with store.transaction() as db:
            session = owned_session(db, sid, request, access)
            previous_row = active_proposal(db, sid)
            prior_id = previous_row["proposal_id"] if previous_row else None
            previous = None
            if body.proposal_id is not None:
                if prior_id != body.proposal_id or previous_row["revision"] != session["revision"]:
                    raise HTTPException(409, "Подбор устарел. Повторите исходные требования.")
                previous = Assessment.model_validate_json(previous_row["payload"]).requirements

        gateway = agent.v2.provider if agent.v2 is not None else None
        if gateway is None:
            raise HTTPException(503, "Для запроса в свободной форме включите Core v2 или задайте требования в recommend.")
        mentioned = mentioned_products(fold(body.text), store.dataset)
        catalog_names = [{"sku": p.sku, "name": p.name} for p in catalog.items if p.sku in mentioned]
        try:
            plan = read_plan(gateway, body.text, previous, catalog_names)
            if plan.compare_skus and not set(plan.compare_skus).issubset(mentioned):
                raise UnconfirmedRequirements("comparison")
        except UnconfirmedRequirements as error:
            return {"status": "clarify", "questions": [QUESTIONS[field] for field in error.fields]}
        except httpx.HTTPError:
            raise HTTPException(503, "Модель временно недоступна. Можно отправить структурированные требования.") from None
        except ValueError:
            return {"status": "clarify", "questions": [QUESTIONS["purpose"], QUESTIONS["quantity"]]}

        if plan.action == "clarify":
            return {"status": "clarify", "questions": [QUESTIONS[field] for field in plan.missing]}
        result = solve(plan.requirements, catalog, mode=plan.action, compare_skus=plan.compare_skus)
        with store.transaction(write=True) as db:
            current = owned_session(db, sid, request, access)
            active = active_proposal(db, sid)
            if (current["revision"] != session["revision"]
                    or (active["proposal_id"] if active else None) != prior_id):
                raise HTTPException(409, "Заявка или требования изменились во время подбора.")
            return {"tool": "solution_" + plan.action, **save_proposal(db, current, result)}

    @router.post("/select")
    def select(session_id: UUID, body: Selection, request: Request):
        sid = str(session_id)
        with store.transaction(write=True) as db:
            session = owned_session(db, sid, request, access)
            assessment, option = check_selection(db, session, body, catalog)
            _, after, total = pick_order(session, option, assessment.requirements, store.dataset)
            db.execute("UPDATE sa_proposals SET selected_id=? WHERE session_id=?", (option.id, sid))
            return {
                "proposal_id": body.proposal_id, "option_id": option.id, "revision": body.revision,
                "confirmation_text": confirmation_phrase(option.id, body.proposal_id),
                "preview_order": public_order(after, store.dataset), "preview_standard_total_rub": str(total),
                "pending_review": escalate_to_manager(after),
            }

    @router.post("/apply")
    def apply(session_id: UUID, body: Confirmation, request: Request):
        sid = str(session_id)
        scope = f"solution-apply:{sid}"
        with store.transaction(write=True) as db:
            session = owned_session(db, sid, request, access)
            if replay(db, scope, body):
                return snapshot(db, session, store.dataset)
            assessment, option = check_selection(db, session, body, catalog)
            if (body.confirmation_text != confirmation_phrase(option.id, body.proposal_id)
                    or active_proposal(db, sid)["selected_id"] != option.id):
                raise HTTPException(409, "Сначала выберите вариант и явно подтвердите перенос.")
            apply_option(db, session, option, assessment, body.confirmation_text, store.dataset, catalog)
            remember(db, scope, body, sid)
            return snapshot(db, session_row(db, sid), store.dataset)

    return router


def create_solution_app(
    db_path: Path | None = None, *,
    qa_dir: Path | None = None, access: Access | None = None, agent: Agent | None = None,
):
    dataset, catalog = load_architect_qa(qa_dir or Path(os.getenv("IK5_QA_DATASET_DIR") or ROOT / "qa-data"))
    access = access if access is not None else Access.from_env()
    if agent is None:
        agent = Agent.from_env(dataset)
    if agent.dataset.revision != dataset.revision:
        raise ValueError("Agent and solution catalogue must use the same dataset revision")
    filename = "ik5-solution-protected.sqlite3" if access.protected else "ik5-solution.sqlite3"
    db_path = db_path or Path(os.getenv("IK5_DB") or ROOT / "data" / filename)
    store = Store(db_path, agent.dataset, access.mode)
    app = create_app(db_path, agent, access)
    app.include_router(build_router(store, access, catalog, agent))

    parent_lifespan = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(api):
        async with parent_lifespan(api):
            with store.transaction(write=True) as db:
                db.execute(PROPOSAL_SCHEMA)
            yield

    app.router.lifespan_context = lifespan
    return app
