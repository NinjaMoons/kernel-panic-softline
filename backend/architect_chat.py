"""Transactional bridge between the normal chat endpoint and the solution tools."""

import re
from time import perf_counter

from fastapi import HTTPException
from pydantic import ValidationError
import httpx

from .dataset import Dataset
from .domain import Order, mentioned_products
from .intent import fold
from .main import remember, replay, session_row
from .metrics import ProviderMeasurement, combine_measurements, elapsed_ms
from .solution_architect.api import (
    PROPOSAL_SCHEMA, Selection, active_proposal, apply_option, check_selection,
    confirmation_phrase, owned_session, pick_order, save_proposal,
)
from .solution_architect.models import Assessment
from .solution_architect.offline import offline_plan
from .solution_architect.planner import (
    PLATFORM, PURPOSE_WORDS, QUESTIONS, UNIT_WORDS, UnconfirmedRequirements, amounts,
    bind_shared_needs, named_purposes, read_plan,
)
from .solution_architect.catalog import Catalog
from .solution_architect.solver import solve
from .store import event, message, record_metrics, write_order


SELECT = re.compile(r"(?:выбираю|выбрать|покажи)\s+вариант\s+([1-3])(?:[.!])?", re.I)
APPLY = re.compile(r"Подтверждаю перенос (SA-[A-F0-9]{10}) ([a-f0-9]{32})")
FOLLOWUP = re.compile(r"\b(?:бюджет\w*|лимит\w*|руб\w*|пользовател\w*|устройств\w*|сотрудник\w*)\b")


def intake_request(text):
    need = any(re.search(rf"\b(?:{marker})\b", text) for marker in PURPOSE_WORDS.values())
    return (bool(re.search(r"\b(?:комплект\w*|подбор\w*)\b", text))
            or (need and bool(re.search(r"подбер\w*|подбир\w*|бюджет\w*|лимит\w*", text))))


def procurement_specification(text, dataset):
    # The architect accepts a narrow, read-only specification. Leave named
    # products and explicit quote/order commands with their own tools.
    if mentioned_products(text, dataset) or re.search(r"\b(?:кп|счет\w*|оформ\w*|добав\w*|закаж\w*)\b", text):
        return False
    return bool(amounts(text) and any(re.search(rf"\b(?:{v})\b", text) for v in UNIT_WORDS.values())
                and any(re.search(rf"\b(?:{v})\b", text) for v in PURPOSE_WORDS.values()))


def recover_intake(text, previous, problem):
    """One server-side recovery after the model plan is rejected. No second model call.

    A purpose-only rejection still tries the shared-count reader first. If that cannot
    bind the message, the explicit parser may answer only when it names every purpose
    the customer actually wrote. A plan that drops a purpose is not accepted.
    """
    purpose_only = isinstance(problem, UnconfirmedRequirements) and problem.fields == ("purpose",)
    partial = getattr(problem, "plan", None)
    # A parsed recommendation that failed the purpose check is not replaced by the broad
    # parser: that would hide a model which dropped a purpose the customer named.
    if purpose_only and partial is not None and partial.action == "recommend":
        return bind_shared_needs(text, previous)
    if purpose_only:
        try:
            return bind_shared_needs(text, previous)
        except ValueError:
            plan = explicit_plan(text, previous)
            got = {need.purpose for need in plan.requirements.needs} if plan.requirements else set()
            if named_purposes(text) != got:
                raise problem
            return plan
    return explicit_plan(text, previous)


def explicit_plan(text, previous):
    """Prefer the strict parser. A shared headcount is recovered only when that parser rejects the wording."""
    try:
        return offline_plan(text, previous)
    except ValueError as offline_error:
        try:
            return bind_shared_needs(text, previous)
        except ValueError:
            raise offline_error


def options_text(assessment, *, compare=False):
    if not assessment.candidates:
        return "\n".join(f"{item.detail} {item.possible_change}" for item in assessment.violations)
    lines = []
    for index, option in enumerate(assessment.candidates, 1):
        products = ", ".join(f"{item.name} ({item.sku}) × {item.quantity}" for item in option.lines)
        lines.append(f"Вариант {index}. {products} — {option.total_rub} ₽.")
        if compare:
            for item in option.lines:
                description = next((fact.value for fact in item.evidence if fact.field == "description"), "")
                platforms = ", ".join(item.platforms) or "не указаны"
                lines.append(f"  {item.sku} · {description}. ОС по каталогу: {platforms}. "
                             f"Цена за единицу: {item.unit_price_rub} ₽.")
    if compare:
        lines.append(f"Источник цен и характеристик: каталог {assessment.catalog_revision}.")
    lines.append("Чтобы увидеть расчёт всей заявки, напишите «Выбираю вариант 1» с нужным номером.")
    return "\n".join([*lines, *assessment.notices])


class MeasuredGateway:
    def __init__(self, core):
        self.core = core
        self.measurement = None
        self.recovered = False

    def request(self, name, prompt, data, schema):
        started = perf_counter()
        try:
            result = self.core.provider.request(name, prompt, data, schema)
        except httpx.HTTPError:
            self.measurement = ProviderMeasurement(elapsed_ms(started), False)
            raise
        rates = self.core.rates
        cost = rates.estimate(result.usage) if rates and result.usage else None
        self.measurement = ProviderMeasurement(elapsed_ms(started), True, result.usage, cost)
        return result


class ArchitectChat:
    def __init__(self, store, agent, catalog):
        self.store, self.agent, self.catalog = store, agent, catalog

    def commercial_dataset(self) -> Dataset:
        view = getattr(self.agent, "catalog_view", None)
        current = getattr(view, "current", None)
        if isinstance(current, Dataset):
            return current
        return self.store.dataset

    def bind_published_catalog(self, dataset: Dataset):
        units = {sku: raw.get("pricing_unit") for sku, raw in dataset.products.items()}
        self.catalog = Catalog.from_dataset(dataset, units)

    def initialize(self):
        with self.store.transaction(write=True) as db:
            db.execute(PROPOSAL_SCHEMA)
            db.execute("""CREATE TABLE IF NOT EXISTS sa_chat_intake (
                session_id TEXT PRIMARY KEY REFERENCES sessions(id), revision INTEGER NOT NULL, text TEXT NOT NULL
            )""")

    def view(self, db, session):
        row = active_proposal(db, session["id"])
        if row is None or row["revision"] != session["revision"]:
            return None
        assessment = Assessment.model_validate_json(row["payload"])
        if assessment.catalog_revision != self.catalog.revision:
            return None
        selected = next((o for o in assessment.candidates if o.id == row["selected_id"]), None)
        total = None
        if selected:
            _, _, total = pick_order(session, selected, assessment.requirements, self.commercial_dataset())
        return {
            **assessment.model_dump(mode="json"), "proposal_id": row["proposal_id"],
            "revision": row["revision"], "selected_id": row["selected_id"],
            "confirmation_text": confirmation_phrase(selected.id, row["proposal_id"]) if selected else None,
            "preview_standard_total_rub": str(total) if total is not None else None,
        }

    def intake(self, text, previous, gateway):
        if gateway:
            mentioned = mentioned_products(fold(text), self.commercial_dataset())
            names = [{"sku": p.sku, "name": p.name} for p in self.catalog.items if p.sku in mentioned]
            try:
                plan = read_plan(gateway, text, previous, names)
                if plan.action == "clarify":
                    raise UnconfirmedRequirements(*plan.missing)
            except (UnconfirmedRequirements, ValidationError) as problem:
                # The model is not called again. A second completion did not add a grounded
                # plan in the scripted comparison, and it would spend another provider call.
                try:
                    plan = recover_intake(text, previous, problem)
                except ValueError:
                    raise problem from None
                gateway.recovered = True
            if not set(plan.compare_skus).issubset(mentioned):
                raise UnconfirmedRequirements("comparison")
        else:
            plan = explicit_plan(text, previous)
        if plan.action == "clarify":
            raise UnconfirmedRequirements(*plan.missing)
        return solve(plan.requirements, self.catalog, mode=plan.action, compare_skus=plan.compare_skus)

    def preserve_preview(self, db, sid, revision):
        # A read-only chat turn advances the conversation revision, while the
        # products, quoted terms and preview remain valid for this order.
        db.execute("UPDATE sa_proposals SET revision=? WHERE session_id=? AND revision=?",
                   (revision + 1, sid, revision))
        db.execute("UPDATE sa_chat_intake SET revision=? WHERE session_id=? AND revision=?",
                   (revision + 1, sid, revision))

    def plan_version(self, db, session):
        row = active_proposal(db, session["id"])
        return session["revision"], tuple(row) if row else None

    def handle(self, sid, body, request, access, snapshot, *, plan_version=None, planner=None,
               started=None, require_bot=None):
        if getattr(self.agent, "is_availability_question", lambda _: False)(body.text):
            return None
        scope = f"message:{sid}"
        text = body.text
        normalized = fold(text)
        select = SELECT.fullmatch(text)
        confirming = normalized.startswith("подтверждаю перенос")
        started = started if started is not None else perf_counter()
        with self.store.transaction() as db:
            original = owned_session(db, sid, request, access)
            if replay(db, scope, body):
                return snapshot(db, original)
            if require_bot is not None:
                require_bot(db, sid)
            previous_row = active_proposal(db, sid)
            token = tuple(previous_row) if previous_row else None
            if plan_version is not None and (original["revision"], token) != plan_version:
                raise HTTPException(409, "Заявка изменилась во время планирования. Обновите карточку.")
            valid = previous_row is not None and previous_row["revision"] == original["revision"]
            pending = db.execute("SELECT text FROM sa_chat_intake WHERE session_id=? AND revision=?",
                                 (sid, original["revision"])).fetchone()
        previous = Assessment.model_validate_json(previous_row["payload"]) if valid else None
        if previous and previous.catalog_revision != self.catalog.revision:
            valid, previous = False, None
        compare_current = previous and normalized in {"сравни варианты", "покажи варианты", "сравнить варианты"}
        followup = bool((pending or previous) and (FOLLOWUP.search(normalized) or PLATFORM.search(normalized)))
        if planner is not None:
            # A model-selected tool only has read access. Explicit UI commands take a separate path.
            select, confirming, compare_current = None, False, False
        elif not (select or confirming or compare_current or intake_request(normalized) or followup
                  or procurement_specification(normalized, self.commercial_dataset())):
            return None
        assessment = None
        recovered = False
        problem = None
        measurement = None
        source = text
        if not (select or confirming or compare_current):
            if pending and followup and not intake_request(normalized):
                source = pending["text"] + ". " + text
            core = self.agent.v2
            gateway = MeasuredGateway(core) if core and core.provider else None
            try:
                if len(source) > 3200:
                    raise UnconfirmedRequirements("purpose", "quantity", "budget")
                assessment = self.intake(source, previous.requirements if previous else None, gateway)
            except UnconfirmedRequirements as error:
                problem = " ".join(QUESTIONS[field] for field in error.fields)
            except ValueError:
                problem = QUESTIONS["purpose"] + " " + QUESTIONS["quantity"]
            except httpx.HTTPError:
                problem = "Модель подбора недоступна. Повторите исходный запрос."
            if gateway:
                measurement = gateway.measurement
                recovered = gateway.recovered

        measurement = combine_measurements(planner.provider if planner else None, measurement)
        mode = "llm" if measurement else "demo"
        with self.store.transaction(write=True) as db:
            session = owned_session(db, sid, request, access)
            if replay(db, scope, body):
                return snapshot(db, session)
            row = active_proposal(db, sid)
            if (session["revision"] != original["revision"] or (tuple(row) if row else None) != token):
                raise HTTPException(409, "Подбор или заявка изменились. Обновите карточку.")
            if confirming:
                match = APPLY.fullmatch(text)
                if not match or not valid or match[2] != row["proposal_id"] or match[1] != row["selected_id"]:
                    raise HTTPException(409, "Подтвердите точный выбранный вариант из действующего расчёта.")
                selection = Selection(proposal_id=match[2], option_id=match[1], revision=session["revision"])
                assessment, option = check_selection(db, session, selection, self.catalog)
                apply_option(db, session, option, assessment, text, self.commercial_dataset(), self.catalog)
                action = "solution_apply"
            else:
                order = Order.model_validate_json(session["order_state"])
                message(db, sid, "customer", text)
                write_order(db, session, order, order, mode, self.commercial_dataset())
                updated = session_row(db, sid)
                if select or compare_current:
                    if not valid:
                        raise HTTPException(409, "Подбор устарел. Запросите актуальные варианты.")
                    if select:
                        index = int(select[1]) - 1
                        if index >= len(previous.candidates):
                            raise HTTPException(422, "Такого варианта нет в текущем подборе.")
                        selected = previous.candidates[index]
                        _, _, total = pick_order(session, selected, previous.requirements, self.commercial_dataset())
                        phrase = confirmation_phrase(selected.id, row["proposal_id"])
                        answer = f"Предварительный расчёт всей заявки {total} ₽. Для переноса отправьте: {phrase}"
                        db.execute("UPDATE sa_proposals SET selected_id=? WHERE session_id=?", (selected.id, sid))
                        action = "solution_select"
                    else:
                        answer = options_text(previous, compare=True)
                        action = "solution_compare"
                    db.execute("UPDATE sa_proposals SET revision=? WHERE session_id=?", (updated["revision"], sid))
                elif assessment is not None:
                    save_proposal(db, updated, assessment)
                    answer = options_text(assessment, compare=assessment.mode == "compare")
                    action = "solution_" + assessment.mode
                else:
                    answer = problem
                    action = "solution_clarify"
                    db.execute("INSERT OR REPLACE INTO sa_chat_intake VALUES (?,?,?)",
                               (sid, updated["revision"], source if len(source) <= 3200 else ""))
                if planner and planner.text:
                    answer += "\n\n" + planner.text
                message(db, sid, "assistant", answer)
            route = " → ".join([*planner.tools, "solution_intake", ""]) if planner else ""
            if recovered:
                route += "intake_clarify → verify_explicit_requirements → "
            event(db, sid, "agent_turn", route + action + " · " + self.catalog.revision)
            record_metrics(db, sid, session["revision"] + 1, mode, elapsed_ms(started), measurement)
            remember(db, scope, body, sid)
            return snapshot(db, session_row(db, sid))

