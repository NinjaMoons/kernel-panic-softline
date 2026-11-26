from contextlib import asynccontextmanager
from decimal import Decimal
from hashlib import sha256
from html import escape
import json
import os
from pathlib import Path
from time import perf_counter
from typing import Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request, Response
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, SecretStr
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .access import Access
from .agent import Agent
from .dataset import load_qa_dataset
from .domain import (
    ADMIN_RULES, BASELINE, CONDITIONS, ConditionName, Counteroffer, Decision, Order, Term,
    approval_error, calculate_quote, condition_description, escalate_to_manager,
    make_commercial_basis, resolve_counteroffer, standard_estimate,
)
from .metrics import WINDOW, elapsed_ms, summarize
from .quote_check import QuotePreview, preview_quote, quote_check
from .store import Store, event, message, now, record_metrics, rows, snapshot, write_order
from .support_chat import SupportDesk


ROOT = Path(__file__).resolve().parent.parent


class ManagerLogin(BaseModel):
    model_config = ConfigDict(extra="forbid")
    password: SecretStr = Field(min_length=1, max_length=4096)


class RequestId(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    request_id: UUID


class Chat(RequestId):
    text: str = Field(min_length=1, max_length=2000)


class ProposedTerm(BaseModel):
    model_config = ConfigDict(extra="forbid")
    percent: Decimal | None = Field(default=None, allow_inf_nan=False, ge=1, le=10, decimal_places=2)
    days: int | None = Field(default=None, strict=True, ge=1)


class Review(RequestId):
    revision: int = Field(strict=True, ge=0)
    decisions: dict[ConditionName, Literal["approve", "reject", "counter"]]
    note: str = Field(default="", max_length=800)
    counteroffers: dict[ConditionName, ProposedTerm] = Field(default_factory=dict, exclude_if=lambda value: not value)
    catalog_revision: str | None = Field(
        default=None, min_length=1, max_length=200, exclude_if=lambda value: value is None,
    )
    reviewed_base: str | None = Field(default=None, max_length=32, exclude_if=lambda value: value is None)
    policy_revision: str | None = Field(
        default=None, min_length=1, max_length=64, exclude_if=lambda value: value is None,
    )


class CounterofferResponse(RequestId):
    offer_id: UUID
    decision: Literal["accept", "reject"]


class NewDraft(RequestId):
    title: str = Field(min_length=4, max_length=120)
    body: str = Field(min_length=10, max_length=1600)


class ReviewDraft(RequestId):
    decision: Decision


def fingerprint(body):
    data = body.model_dump_json(exclude={"request_id"})
    canonical = json.dumps(json.loads(data), sort_keys=True, ensure_ascii=False)
    return sha256(canonical.encode()).hexdigest()


def replay(db, scope, body):
    row = db.execute(
        "SELECT fingerprint,result_id FROM requests WHERE scope=? AND id=?",
        (scope, str(body.request_id)),
    ).fetchone()
    if row and row["fingerprint"] != fingerprint(body):
        raise HTTPException(409, "Этот ключ повтора уже использован для другого запроса.")
    return row["result_id"] if row else None


def remember(db, scope, body, result_id):
    db.execute("INSERT INTO requests VALUES (?,?,?,?)",
               (scope, str(body.request_id), fingerprint(body), result_id))


def session_row(db, session_id):
    row = db.execute("SELECT * FROM sessions WHERE id=?", (session_id,)).fetchone()
    if row is None:
        raise HTTPException(404, "Диалог не найден.")
    return row


def draft_row(db, draft_id):
    row = db.execute("SELECT * FROM kb_drafts WHERE id=?", (draft_id,)).fetchone()
    if row is None:
        raise HTTPException(404, "Черновик не найден.")
    return dict(row)


def quantity_unit(quote) -> str:
    """Missing unit stays «шт.» so documents issued before pricing_unit keep their wording."""
    items = quote.get("items") or []
    code = items[0].get("pricing_unit") if len(items) == 1 else None
    labels = {
        "per_user": "лиц.", "per_item": "шт.", "per_hour": "ч", "per_visit": "выезд",
        "per_device": "устр.", "per_server": "серв.", "per_mailbox": "ящ.", "per_instance": "экз.",
    }
    if not code:
        return "шт."
    return labels.get(code, code)


def html_document(kind, version, session_id, quote):
    title = "Коммерческое предложение" if kind == "quote" else "Демонстрационный счёт"
    items = quote.get("items", [])
    item_table = ""
    fields = []
    if len(items) > 1:
        lines = []
        for item in items:
            cells = (
                escape(item["name"]), escape(item["sku"]),
                f"{item['quantity']} {quantity_unit({'items': [item]})}",
                escape(item["unit_price"]) + " ₽", escape(item["subtotal"]) + " ₽",
            )
            lines.append("<tr>" + "".join(f"<td>{cell}</td>" for cell in cells) + "</tr>")
        item_table = (
            '<div class="items"><table><caption>Позиции заявки</caption><thead><tr>'
            "<th>Товар</th><th>SKU</th><th>Кол-во</th><th>Цена за ед.</th><th>Сумма</th>"
            "</tr></thead><tbody>" + "".join(lines) + "</tbody></table></div>"
        )
    else:
        fields.append(("Позиция", quote["product"]))
        if sku := quote.get("sku"):
            fields.append(("SKU каталога", sku))
        fields.extend([
            ("Количество", f"{quote['quantity']} {quantity_unit(quote)}"),
            ("Цена за единицу", f"{quote['unit_price']} ₽"),
        ])
    fields.extend([
        ("Период", quote["period"]),
        ("Базовая сумма", f"{quote['subtotal']} ₽"),
        ("Скидка", f"{quote['discount_percent']}% · {quote['discount']} ₽"),
        ("Итого", f"{quote['total']} ₽"),
        ("Оплата", quote["payment"]),
        ("Активация", quote["delivery"]),
    ])
    if revision := quote.get("catalog_revision"):
        fields.append(("Ревизия каталога", revision))
    if payer := quote.get("payer"):
        fields.append(("Плательщик", payer["company"]))
        if kind == "invoice":
            fields.append(("Демо-ИНН", payer["tax_id_demo"]))
    table = "".join(f"<tr><th>{escape(label)}</th><td>{escape(value)}</td></tr>" for label, value in fields)
    return f"""<!doctype html>
<html lang="ru"><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>{title}</title><style>
body{{font:16px/1.6 system-ui,sans-serif;color:#182845;max-width:760px;margin:3rem auto;padding:0 1.25rem}}
p.notice{{background:#fff4d0;padding:.9rem 1rem;border-radius:8px}}
table{{border-collapse:collapse;width:100%;margin-top:2rem}} th,td{{text-align:left;border-bottom:1px solid #dbe3ee;padding:.7rem}}
.items{{overflow-x:auto}} caption{{text-align:left;font-weight:bold;margin-bottom:.4rem}}
</style><main><p class="notice">Синтетические данные · демо-документ · не для оплаты</p>
<h1>{title}</h1><p>Заявка {escape(session_id[:8])} · версия {version}</p>{item_table}<table>{table}</table>
<p>Поставщик: ООО «Демо Софт» (вымышленная компания).</p></main></html>"""


def create_app(
    db_path: Path | None = None, agent: Agent | None = None, access: Access | None = None,
    *, architect_catalog=None,
) -> FastAPI:
    if agent is None:
        qa_dir = os.getenv("IK5_QA_DATASET_DIR")
        dataset = load_qa_dataset(Path(qa_dir)) if qa_dir else BASELINE
        agent = Agent.from_env(dataset)
    baseline = agent.dataset

    def commercial_dataset():
        return agent.dataset

    def decision_dataset(db):
        view = getattr(agent, "catalog_view", None)
        from .integrations.catalog_runtime import CatalogView, authoritative_dataset
        if isinstance(view, CatalogView):
            return authoritative_dataset(db, view)
        return commercial_dataset()

    def require_fresh_basis(before: Order, dataset, body: Review):
        current = make_commercial_basis(before, dataset)
        if body.catalog_revision is not None:
            fresh = (
                body.catalog_revision == current.catalog_revision
                and body.reviewed_base == current.base
                and (body.policy_revision is None or body.policy_revision == current.policy_revision)
            )
        elif before.commercial_basis is None:
            fresh = getattr(getattr(agent, "catalog_view", None), "overlay", None) is None
        else:
            fresh = before.commercial_basis == current
        if fresh:
            return
        projected = before.model_copy(deep=True)
        for name, result in body.decisions.items():
            term = projected.terms.get(name)
            if term is None:
                continue
            if result == "approve":
                term.status = "approved"
            elif result == "reject":
                term.status = "rejected"
        preview = calculate_quote(projected, dataset)
        pinned = before.commercial_basis
        raise HTTPException(409, detail={
            "code": "stale_commercial_basis",
            "message": (
                "Прайс изменился после открытия карточки. Решение не применено. "
                "Проверьте новый расчёт и подтвердите его отдельно."
            ),
            "catalog_revision": current.catalog_revision,
            "base": current.base,
            "currency": current.currency,
            "policy_revision": current.policy_revision,
            "projected_total": None if preview is None else preview["total"],
            "pinned_catalog_revision": None if pinned is None else pinned.catalog_revision,
            "pinned_base": None if pinned is None else pinned.base,
        })

    access = access if access is not None else Access.from_env()
    db_stem = "ik5" if baseline.annual else "ik5-qa"
    db_name = db_stem + ("-protected" if access.protected else "") + ".sqlite3"
    store = Store(db_path or Path(os.getenv("IK5_DB") or ROOT / "data" / db_name), baseline, access.mode)
    support = SupportDesk(store)

    architect = None
    if architect_catalog is not None:
        from .architect_chat import ArchitectChat
        architect = ArchitectChat(store, agent, architect_catalog)

    support.preserve_preview = architect.preserve_preview if architect else None

    def client_snapshot(db, session):
        result = snapshot(db, session, commercial_dataset())
        if architect:
            result["solution"] = architect.view(db, session)
        if (state := support.client_state(db, session["id"])) is not None:
            result["support"] = state
        return result

    def client_session_row(db, session_id, request):
        if access.protected:
            owner = access.client_owner(request)
            if db.execute(
                "SELECT 1 FROM session_owners WHERE session_id=? AND owner_hash=?", (session_id, owner),
            ).fetchone() is None:
                raise HTTPException(404, "Диалог не найден.")
        return session_row(db, session_id)

    @asynccontextmanager
    async def lifespan(_app):
        store.initialize()
        support.initialize()
        if architect:
            architect.initialize()
        yield

    app = FastAPI(
        title="ИИкузница · Поддержка", lifespan=lifespan, dependencies=[Depends(access.check_origin)],
    )
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", "testserver"])
    manager = APIRouter(prefix="/api/manager", dependencies=[Depends(access.require_manager)])

    if access.protected:
        @app.middleware("http")
        async def private_responses(request: Request, call_next):
            response = await call_next(request)
            if request.url.path.startswith("/api/"):
                response.headers["Cache-Control"] = "no-store"
            return response

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request: Request, error: RequestValidationError):
        if request.url.path == "/api/manager/login":
            return JSONResponse({"detail": "Введите пароль менеджера."}, status_code=422)
        return await request_validation_exception_handler(request, error)

    @app.get("/api/access")
    def access_state(request: Request, response: Response):
        return access.bootstrap(request, response)

    @app.post("/api/manager/login")
    def manager_login(body: ManagerLogin, request: Request, response: Response):
        return access.login(request, response, body.password.get_secret_value())

    @manager.post("/logout")
    def manager_logout(request: Request, response: Response):
        return access.logout(request, response)

    @app.get("/api/health")
    def health(request: Request):
        sink = getattr(request.app.state, "smtp", None)
        port = int(getattr(sink, "port", 0) or 0) if sink is not None else 0
        return {
            "status": "ok",
            "dataset": "synthetic",
            "llm_enabled": agent.enabled,
            "local_smtp": {
                "enabled": port > 0,
                "host": getattr(sink, "host", "127.0.0.1") if sink is not None else "127.0.0.1",
                "port": port,
            },
        }

    @app.post("/api/sessions")
    def create_session(body: RequestId, request: Request, response: Response):
        owner = access.bind_client(request, response)
        if access.protected and owner is None:
            raise HTTPException(401, "Откройте клиентский экран, чтобы начать диалог.")
        scope = f"create:{owner}" if owner else "create"
        with store.transaction(write=True) as db:
            sid = replay(db, scope, body)
            if sid is None:
                sid = str(uuid4())
                db.execute(
                    "INSERT INTO sessions (id,mode,order_state,updated_at) VALUES (?,?,?,?)",
                    (sid, "demo", Order().model_dump_json(), now()),
                )
                if owner:
                    db.execute("INSERT INTO session_owners VALUES (?,?)", (sid, owner))
                message(db, sid, "assistant", "Здравствуйте! Какое ПО и для скольких сотрудников вы ищете?")
                event(db, sid, "session_created", "Начат диалог.")
                remember(db, scope, body, sid)
            # The owner cookie is on this response, not on the request that created it.
            return client_snapshot(db, session_row(db, sid))

    @app.get("/api/sessions/{session_id}")
    def get_session(session_id: UUID, request: Request):
        with store.transaction() as db:
            return client_snapshot(db, client_session_row(db, str(session_id), request))

    def mixed_message(sid: str, body: Chat, request: Request):
        """Run support and commerce from one utterance. Only the commercial executor writes the order."""
        scope = f"message:{sid}"
        support_text, commercial_text = support.intent_texts(body.text)
        if not support_text or not commercial_text:
            return None
        with store.transaction() as db:
            session = client_session_row(db, sid, request)
            if replay(db, scope, body):
                return client_snapshot(db, session)
            support.require_bot(db, sid)
            published = rows(db, "SELECT id,title,body FROM kb_drafts WHERE status='published' ORDER BY id")
            history = tuple(reversed(rows(
                db, "SELECT role,text FROM messages WHERE session_id=? ORDER BY id DESC LIMIT ?",
                (sid, 8 if agent.v2 is not None else 1),
            )))
            last_turn = db.execute(
                "SELECT * FROM agent_metrics WHERE session_id=? ORDER BY revision DESC LIMIT 1", (sid,),
            ).fetchone()
            current = Order.model_validate_json(session["order_state"])
            revision = session["revision"]

        started = perf_counter()
        turn = agent.run(
            commercial_text, current, published, last_turn=dict(last_turn) if last_turn else None,
            history=history, revision=revision, can_edit=True,
        )
        duration_ms = elapsed_ms(started)
        with store.transaction(write=True) as db:
            latest = client_session_row(db, sid, request)
            if replay(db, scope, body):
                return client_snapshot(db, latest)
            if latest["revision"] != revision or Order.model_validate_json(latest["order_state"]) != current:
                raise HTTPException(409, "Диалог обновился. Обновите карточку и повторите запрос.")
            support_answer = support.effect(sid, support_text, body.request_id, request, access, db=db)
            support_answer = support_answer.replace("Заказ не изменён.", "Поддержка заказ не меняет.")
            answer = support_answer if not turn.text else f"{support_answer}\n\n{turn.text}"
            message(db, sid, "customer", body.text, notify=not support.waiting_for_operator(db, sid))
            message(db, sid, "assistant", answer)
            event(db, sid, "support_turn", "mixed_support")
            detail = f"{turn.mode}: {', '.join(turn.tools)}" if turn.tools else "Ответ без изменения заявки."
            event(db, sid, "agent_turn", detail)
            if current.counteroffer and not turn.order.counteroffer:
                event(db, sid, "counteroffer_invalidated", "Предложение устарело после изменения заявки.")
            if turn.order != current and (reasons := escalate_to_manager(turn.order)):
                event(db, sid, "escalated", "На согласовании: " + ", ".join(reasons))
            write_order(db, latest, current, turn.order, turn.mode, turn.catalog or commercial_dataset())
            if architect and current == turn.order:
                architect.preserve_preview(db, sid, latest["revision"])
            record_metrics(db, sid, latest["revision"] + 1, turn.mode, duration_ms, turn.provider)
            remember(db, scope, body, sid)
            return client_snapshot(db, session_row(db, sid))

    @app.post("/api/sessions/{session_id}/messages")
    def send_message(session_id: UUID, body: Chat, request: Request):
        sid = str(session_id)
        held = support.hold_message(sid, body, request, client_session_row, client_snapshot)
        if held is not None:
            return held
        scope = f"message:{sid}"
        if support.route(sid, body.text) == "mixed":
            mixed = mixed_message(sid, body, request)
            if mixed is not None:
                return mixed
        handled = support.handle_message(sid, body, request, access, client_session_row, client_snapshot)
        if handled is not None:
            return handled
        if architect:
            result = architect.handle(sid, body, request, access, client_snapshot, require_bot=support.require_bot)
            if result is not None:
                return result
        with store.transaction() as db:
            session = client_session_row(db, sid, request)
            if replay(db, scope, body):
                return client_snapshot(db, session)
            support.require_bot(db, sid)
            plan_version = architect.plan_version(db, session) if architect and agent.v2 else None
            current = Order.model_validate_json(session["order_state"])
            published = rows(db, "SELECT id,title,body FROM kb_drafts WHERE status='published' ORDER BY id")
            history = tuple(reversed(rows(
                db, "SELECT role,text FROM messages WHERE session_id=? ORDER BY id DESC LIMIT ?",
                (sid, 8 if agent.v2 is not None else 1),
            )))
            last_turn = db.execute(
                "SELECT * FROM agent_metrics WHERE session_id=? ORDER BY revision DESC LIMIT 1", (sid,),
            ).fetchone()

        started = perf_counter()
        turn = agent.run(
            body.text, current, published, last_turn=dict(last_turn) if last_turn else None,
            history=history, revision=session["revision"], can_edit=True,
            **({"design_available": True} if plan_version is not None else {}),
        )
        if plan_version is not None and turn.intents == ("design_solution",) and turn.mode == "llm":
            return architect.handle(sid, body, request, access, client_snapshot,
                                    plan_version=plan_version, planner=turn, started=started,
                                    require_bot=support.require_bot)
        duration_ms = elapsed_ms(started)
        with store.transaction(write=True) as db:
            latest = client_session_row(db, sid, request)
            if replay(db, scope, body):
                return client_snapshot(db, latest)
            if latest["revision"] != session["revision"]:
                raise HTTPException(409, "Диалог обновился. Обновите карточку и повторите запрос.")
            message(db, sid, "customer", body.text)
            message(db, sid, "assistant", turn.text)
            detail = f"{turn.mode}: {', '.join(turn.tools)}" if turn.tools else "Ответ без изменения заявки."
            event(db, sid, "agent_turn", detail)
            if current.counteroffer and not turn.order.counteroffer:
                event(db, sid, "counteroffer_invalidated", "Предложение устарело после изменения заявки.")
            if turn.order != current and (reasons := escalate_to_manager(turn.order)):
                event(db, sid, "escalated", "На согласовании: " + ", ".join(reasons))
            write_order(db, latest, current, turn.order, turn.mode, turn.catalog or commercial_dataset())
            if architect and current == turn.order:
                architect.preserve_preview(db, sid, latest["revision"])
            record_metrics(db, sid, latest["revision"] + 1, turn.mode, duration_ms, turn.provider)
            remember(db, scope, body, sid)
            return client_snapshot(db, session_row(db, sid))

    @app.post("/api/sessions/{session_id}/counteroffer-response")
    def respond_to_counteroffer(session_id: UUID, body: CounterofferResponse, request: Request):
        sid = str(session_id)
        scope = f"counteroffer-response:{sid}"
        with store.transaction(write=True) as db:
            session = client_session_row(db, sid, request)
            if replay(db, scope, body):
                return client_snapshot(db, session)
            before = Order.model_validate_json(session["order_state"])
            offer = before.counteroffer
            if offer is None or offer.id != str(body.offer_id):
                raise HTTPException(409, "Предложение больше не действует. Обновите заявку.")

            accepted = body.decision == "accept"
            after = resolve_counteroffer(before, accepted)
            text = "Принимаю встречное предложение." if accepted else "Отклоняю встречное предложение."
            message(db, sid, "customer", text)
            event(db, sid, "counteroffer_" + ("accepted" if accepted else "rejected"), text)
            write_order(db, session, before, after, session["mode"], commercial_dataset())
            remember(db, scope, body, sid)
            return client_snapshot(db, session_row(db, sid))

    @app.get("/api/sessions/{session_id}/documents/{version}/{kind}", response_class=HTMLResponse)
    def get_document(session_id: UUID, version: int, kind: Literal["quote", "invoice"], request: Request):
        sid = str(session_id)
        with store.transaction() as db:
            session = client_session_row(db, sid, request)
            doc = db.execute(
                """SELECT q.payload FROM documents d JOIN quotes q
                   USING (session_id, version) WHERE d.session_id=? AND d.version=? AND d.kind=?""",
                (sid, version, kind),
            ).fetchone()
            if doc is None:
                raise HTTPException(404, "Документ не найден.")
            if session["quote_version"] != version:
                return HTMLResponse(
                    "<!doctype html><html lang='ru'><meta charset='utf-8'>"
                    "<title>Документ устарел</title><h1>Документ устарел</h1>"
                    "<p>Актуальная версия доступна в карточке заявки.</p></html>",
                    status_code=410,
                    headers={"Cache-Control": "no-store"},
                )
            return HTMLResponse(
                html_document(kind, version, sid, json.loads(doc["payload"])),
                headers={"Cache-Control": "no-store"},
            )

    @manager.get("/cases")
    def cases():
        with store.transaction() as db:
            sessions = db.execute(
                "SELECT * FROM sessions WHERE referred=1 OR quote_version IS NOT NULL ORDER BY updated_at DESC,id"
            ).fetchall()
            return [snapshot(db, row, commercial_dataset(), include_events=True) for row in sessions]

    @manager.get("/cases/{session_id}/quote-check")
    def manager_quote_check(session_id: UUID):
        with store.transaction() as db:
            return quote_check(db, str(session_id), commercial_dataset())

    @manager.post("/cases/{session_id}/quote-check/preview")
    def manager_quote_preview(session_id: UUID, body: QuotePreview):
        with store.transaction() as db:
            return preview_quote(db, str(session_id), body, commercial_dataset())

    @manager.get("/metrics")
    def metrics():
        with store.transaction() as db:
            measurements = db.execute("SELECT * FROM agent_metrics ORDER BY id DESC LIMIT ?", (WINDOW,)).fetchall()
        return summarize(measurements)

    @manager.get("/rules")
    def rules():
        return {"text": ADMIN_RULES}

    @manager.post("/cases/{session_id}/decision")
    def decision(session_id: UUID, body: Review):
        sid = str(session_id)
        scope = f"review:{sid}"
        with store.transaction(write=True) as db:
            session = session_row(db, sid)
            if replay(db, scope, body):
                return snapshot(db, session, commercial_dataset(), include_events=True)
            if body.revision != session["revision"]:
                raise HTTPException(409, "Обращение изменилось. Обновите карточку.")
            before = Order.model_validate_json(session["order_state"])
            if before.counteroffer is not None:
                raise HTTPException(409, "Ожидается ответ клиента на встречное предложение.")
            pending = {name for name, term in before.terms.items() if term.status == "pending"}
            support = before.support == "pending"
            if not pending and not support:
                raise HTTPException(409, "В обращении нет условий на согласовании.")
            if set(body.decisions) != pending or (support and not body.note):
                raise HTTPException(422, "Заполните решения по всем условиям и ответ по общему вопросу.")
            counters = {name for name, result in body.decisions.items() if result == "counter"}
            if counters != set(body.counteroffers):
                raise HTTPException(422, "Заполните значения для встречных условий.")
            dataset = decision_dataset(db)
            if counters and standard_estimate(before, dataset) is None:
                raise HTTPException(409, "Для встречного предложения нужна заявка с базовым расчётом.")
            require_fresh_basis(before, dataset, body)

            after = before.model_copy(deep=True)
            summaries = []
            proposed = {}
            for name, result in body.decisions.items():
                term = after.terms[name]
                if result == "counter":
                    value = body.counteroffers[name]
                    if name == "discount" and (value.percent is None or value.days is not None):
                        raise HTTPException(422, "Для встречной скидки укажите процент.")
                    if name != "discount" and (value.days is None or value.percent is not None):
                        raise HTTPException(422, "Для встречного срока укажите количество дней.")
                    term = Term(status="approved", requested_percent=value.percent, requested_days=value.days)
                    if error := approval_error(name, term):
                        raise HTTPException(422, error)
                    proposed[name] = term
                    summaries.append(f"Менеджер предлагает условие «{condition_description(name, term)}».")
                elif result == "approve":
                    if error := approval_error(name, term):
                        raise HTTPException(422, error)
                    term.status = "approved"
                    summaries.append(f"Одобрено: {condition_description(name, term)}.")
                else:
                    term.status = "rejected"
                    summaries.append(f"Отклонено: {CONDITIONS[name]}. Действуют стандартные условия.")
            if proposed:
                after.counteroffer = Counteroffer(id=str(uuid4()), terms=proposed)
                summaries.append("Ответьте на встречное предложение в карточке заявки.")
            if support:
                after.support = "resolved"
            if body.note:
                summaries.append(body.note)
            text = "\n".join(summaries)
            message(db, sid, "manager", text)
            event(db, sid, "counteroffer_proposed" if proposed else "manager_decision", text)
            write_order(db, session, before, after, session["mode"], dataset)
            saved = snapshot(db, session_row(db, sid), dataset, include_events=True)
            issued = saved.get("quote")
            if issued is not None and issued.get("catalog_revision") != dataset.revision:
                raise HTTPException(409, "Ревизия каталога изменилась во время выпуска документа.")
            remember(db, scope, body, sid)
            return saved

    @manager.post("/cases/{session_id}/kb-drafts")
    def create_draft(session_id: UUID, body: NewDraft):
        sid = str(session_id)
        scope = f"draft:{sid}"
        with store.transaction(write=True) as db:
            session = session_row(db, sid)
            if draft_id := replay(db, scope, body):
                return draft_row(db, draft_id)
            if not session["referred"] or snapshot(db, session, commercial_dataset())["status"] in ("review", "offer"):
                raise HTTPException(409, "Черновик доступен после решения по обращению.")
            draft_id = str(uuid4())
            db.execute(
                "INSERT INTO kb_drafts VALUES (?,?,?,?,'draft')",
                (draft_id, sid, body.title, body.body),
            )
            event(db, sid, "kb_draft_created", f"Черновик статьи: {body.title}")
            remember(db, scope, body, draft_id)
            return draft_row(db, draft_id)

    @manager.get("/kb-drafts")
    def drafts():
        with store.transaction() as db:
            return rows(db, "SELECT * FROM kb_drafts ORDER BY rowid DESC")

    @manager.post("/kb-drafts/{draft_id}/review")
    def review_draft(draft_id: UUID, body: ReviewDraft):
        did = str(draft_id)
        scope = f"draft-review:{did}"
        with store.transaction(write=True) as db:
            draft = draft_row(db, did)
            if replay(db, scope, body):
                return draft
            if draft["status"] != "draft":
                raise HTTPException(409, "Черновик уже рассмотрен.")
            state = "published" if body.decision == "approve" else "rejected"
            db.execute("UPDATE kb_drafts SET status=? WHERE id=?", (state, did))
            label = "Статья опубликована" if state == "published" else "Черновик отклонён"
            event(db, draft["session_id"], f"kb_{state}", f"{label}: {draft['title']}")
            remember(db, scope, body, did)
            return draft_row(db, did)

    support.mount(app, manager, access, client_session_row, client_snapshot)
    app.state.support = support
    app.state.architect = architect
    from .ops_queue import build_router as ops_router
    app.include_router(ops_router(store, access, support))
    app.include_router(manager)

    dist = ROOT / "frontend" / "dist"
    if (dist / "assets").is_dir():
        app.mount("/assets", StaticFiles(directory=dist / "assets"), name="assets")

    @app.get("/", include_in_schema=False)
    def root():
        return RedirectResponse("/client")

    @app.get("/client", include_in_schema=False)
    @app.get("/manager", include_in_schema=False)
    @app.get("/journey", include_in_schema=False)
    @app.get("/automation", include_in_schema=False)
    def frontend():
        if not (dist / "index.html").is_file():
            return HTMLResponse("<h1>Соберите frontend: npm ci, затем npm run build</h1>", status_code=503)
        return FileResponse(dist / "index.html", headers={"Cache-Control": "no-cache"})

    app.state.store = store
    return app


app = create_app()
