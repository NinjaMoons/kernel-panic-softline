"""Owner-scoped web context and a synthetic, capability-authenticated email adapter."""

from contextlib import contextmanager
from decimal import Decimal
from hashlib import sha256
import json
import re
from secrets import token_urlsafe
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Header, HTTPException, Request
from pydantic import Field

from .customer_context.core import GuardedSessionCore
from .customer_context.runtime import StoreGate
from .customer_context.service import ContextError, ContextService
from .dataset import StrictModel
from .domain import Order, manager_review_pending, standard_estimate
from .intent import ActionContext, IntentPlan, PlanRejected, QuantityAction, execute_plan
from .solution_architect.api import active_proposal, owned_session
from .solution_architect.models import Assessment, SKU
from .store import event, message, write_order


class Address(StrictModel):
    address: str = Field(pattern=r"^[A-Za-z0-9._+-]{1,64}@[A-Za-z0-9.-]{1,100}\.test$")


class Binding(Address):
    token: str = Field(min_length=20, max_length=160)


class Incoming(Address):
    message_id: str = Field(min_length=6, max_length=160)
    body: str = Field(min_length=1, max_length=8000)
    subject: str = Field(default="", max_length=300)


class Consent(StrictModel):
    request_id: UUID = Field(strict=False)
    case_revision: int = Field(ge=1)
    session_revision: int = Field(ge=0)
    sku: SKU
    quantity: int = Field(ge=1, le=10000)


def digest(value):
    return sha256(value.encode("utf-8")).hexdigest()


def initialize(app, store):
    # Only the previous unified schema established link ownership at creation.
    with store.transaction(write=True) as db:
        old_bridge = db.execute("SELECT 1 FROM sqlite_master WHERE name='cc_ingress_credentials'").fetchone()
        if old_bridge and "owner_hash" not in {r["name"] for r in db.execute("PRAGMA table_info(cc_session_links)")}:
            db.execute("INSERT OR IGNORE INTO cc_meta VALUES ('upgrade_unified_owner_v1', 'pending')")
    service = ContextService(store.path, gate=StoreGate(store))
    app.state.customer_context = service
    with store.transaction(write=True) as db:
        if db.execute("SELECT 1 FROM cc_meta WHERE key='upgrade_unified_owner_v1' AND value='pending'").fetchone():
            bound = service.in_transaction(db)
            links = db.execute("""SELECT l.*,o.owner_hash AS proven_owner,c.organization_id
                FROM cc_session_links l JOIN session_owners o USING(session_id)
                JOIN cc_cases c ON c.id=l.case_id WHERE l.owner_hash IS NULL""").fetchall()
            for link in links:
                actor = bound.contact_for_owner(link["proven_owner"])
                bound.add_membership(link["linked_by"], actor, link["organization_id"], "account_owner")
                db.execute("UPDATE cc_session_links SET owner_hash=?,linked_by=? WHERE session_id=?",
                           (link["proven_owner"], actor, link["session_id"]))
            db.execute("UPDATE cc_challenges SET used_at=CURRENT_TIMESTAMP WHERE used_at IS NULL")
            db.execute("UPDATE cc_channels SET status='revoked', revoked_at=CURRENT_TIMESTAMP WHERE status='active'")
            db.execute("UPDATE cc_meta SET value='complete' WHERE key='upgrade_unified_owner_v1'")
        db.execute("""CREATE TABLE IF NOT EXISTS cc_ingress_credentials (
            channel_id TEXT PRIMARY KEY REFERENCES cc_channels(id), token_hash TEXT NOT NULL UNIQUE)""")
        db.execute("""CREATE TABLE IF NOT EXISTS cc_ingress_receipts (
            external_id TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, receipt TEXT NOT NULL)""")
        db.execute("""CREATE TABLE IF NOT EXISTS cc_bound_offers (
            proposal_id TEXT PRIMARY KEY REFERENCES cc_proposals(id), session_id TEXT NOT NULL REFERENCES sessions(id),
            revision INTEGER NOT NULL, consent TEXT, result TEXT)""")


def session_binding(db, sid):
    return db.execute("""SELECT l.case_id,l.linked_by FROM cc_session_links l JOIN session_owners o USING(session_id)
        JOIN cc_principals p ON p.owner_hash=o.owner_hash AND p.contact_id=l.linked_by
        WHERE l.session_id=? AND l.owner_hash=o.owner_hash""", (sid,)).fetchone()


def sync(db, context, session):
    sid = session["id"]
    binding = session_binding(db, sid)
    if not binding:
        organization = context.register_organization("Демоорганизация клиента")
        owner = db.execute("SELECT owner_hash FROM session_owners WHERE session_id=?", (sid,)).fetchone()
        actor = context.contact_for_owner(owner["owner_hash"])
        context.add_membership(actor, actor, organization["id"], "account_owner")
        case = context.open_case(actor, organization["id"], "Коммерческое обращение")
        context.link_session(actor, case["id"], sid)
        binding = session_binding(db, sid)
    case, actor = binding
    last = db.execute("SELECT order_revision FROM cc_order_refs WHERE case_id=? ORDER BY rowid DESC LIMIT 1",
                      (case,)).fetchone()
    if not last or last[0] != session["revision"]:
        context.observe_order(actor, case, sid, session["revision"], session["quote_version"])
    proposal = active_proposal(db, sid)
    if proposal:
        candidates = Assessment.model_validate_json(proposal["payload"]).candidates
        options = [option.lines[0].sku for option in candidates if len(option.lines) == 1]
        if len(options) == len(candidates) and len(options) >= 2 and context._latest_options(db, case) != options:
            context.record_options(actor, case, options)
    for row in db.execute("""SELECT m.id,m.text FROM messages m WHERE m.session_id=? AND m.role='customer'
            AND NOT EXISTS (SELECT 1 FROM cc_messages c WHERE c.case_id=? AND c.external_id='web:'||m.id)
            ORDER BY m.id""", (sid, case)):
        context.post_message(actor, case, row["text"], external_id=f"web:{row['id']}")
    return case, actor


def edit_preview(db, sid, proposal_id, dataset):
    row = db.execute("""SELECT p.payload_json,p.instruction,p.status,o.* FROM cc_bound_offers o
        JOIN cc_proposals p ON p.id=o.proposal_id WHERE o.session_id=? AND p.id=?""",
                     (sid, proposal_id)).fetchone()
    if not row:
        raise HTTPException(404, "Предложение отсутствует в этом обращении.")
    session = db.execute("SELECT * FROM sessions WHERE id=?", (sid,)).fetchone()
    if row["revision"] != session["revision"] or row["status"] != "proposed":
        raise HTTPException(409, "Предложение устарело. Запросите новый расчёт.")
    payload = json.loads(row["payload_json"])
    sku, count = payload["option"], payload["quantity"]
    if sku not in dataset.products or type(count) is not int or not 1 <= count <= 10000:
        raise HTTPException(409, "Подтвердите позицию и количество.")
    offer = active_proposal(db, sid)
    assessment = Assessment.model_validate_json(offer["payload"]) if offer else None
    if (not assessment or assessment.catalog_revision != dataset.revision or len(assessment.candidates) < 2
            or any(len(option.lines) != 1 for option in assessment.candidates)
            or assessment.candidates[1].lines[0].sku != sku):
        raise HTTPException(409, "Варианты изменились. Повторите подбор и проверьте позицию.")
    current = Order.model_validate_json(session["order_state"])
    kind = "set_quantity" if sku in current.items else "add_item"
    phrase = f"Измени количество {sku} до {count} лицензий" if kind == "set_quantity" else f"Добавь {count} лицензий {sku}"
    plan = IntentPlan(actions=[QuantityAction(action=kind, sku=sku, value=count, evidence=phrase)])
    action_context = ActionContext(phrase, revision=row["revision"], can_edit=True)
    try:
        after = execute_plan(plan, current, action_context, dataset, expected_revision=session["revision"]).order
    except PlanRejected as error:
        raise HTTPException(409, str(error)) from None
    if after == current:
        raise HTTPException(409, "В заявке уже указано это количество.")
    total = standard_estimate(after, dataset)
    budget = assessment.requirements.budget_rub
    if total is None or (budget is not None and Decimal(total) > budget):
        raise HTTPException(409, "Проверьте цену и бюджет всей заявки перед переносом из письма.")
    return row, session, current, after, {
        "sku": sku, "quantity": count, "operation": kind, "session_revision": row["revision"],
        "quote_version": session["quote_version"], "standard_total_rub": total,
        "requires_manager": manager_review_pending(after), "catalog_revision": dataset.revision,
    }


def build_router(store, access):
    router = APIRouter(tags=["Customer Context"])
    prefix = "/api/sessions/{session_id}/context"

    @contextmanager
    def transaction(request):
        if not access.protected:
            raise HTTPException(403, "Для межканального обращения включите защищённый режим.")
        try:
            with store.transaction(write=True) as db:
                yield db, request.app.state.customer_context.in_transaction(db)
        except ContextError as error:
            raise HTTPException(error.status, error.detail) from None

    @contextmanager
    def owned(request, sid, *, synchronize=False):
        with transaction(request) as (db, context):
            session = owned_session(db, str(sid), request, access)
            binding = sync(db, context, session) if synchronize else session_binding(db, str(sid))
            if not binding:
                raise HTTPException(404, "Межканальное обращение ещё не открыто.")
            yield db, context, *binding

    @router.post(prefix)
    def synchronize(session_id: UUID, request: Request):
        with owned(request, session_id, synchronize=True) as (_, context, case, actor):
            return context.snapshot(actor, case)

    @router.get(prefix)
    def read_context(session_id: UUID, request: Request, q: str = ""):
        with owned(request, session_id) as (_, context, case, actor):
            return context.snapshot(actor, case, q[:300])

    @router.get(prefix + "/proposals")
    def pending_proposal(session_id: UUID, request: Request):
        with owned(request, session_id) as (_, context, case, _actor):
            proposal = context._open_proposal(case)
            if proposal is None or proposal["status"] != "proposed":
                return {"proposal": None}
            return {"proposal": {"id": proposal["id"], "status": proposal["status"], "kind": proposal["kind"]}}

    @router.post(prefix + "/challenges")
    def challenge(session_id: UUID, body: Address, request: Request):
        with owned(request, session_id) as (_, context, case, actor):
            return context.issue_challenge(actor, case, body.address)

    @router.post(prefix + "/bind")
    def bind(session_id: UUID, body: Binding, request: Request):
        with owned(request, session_id) as (db, context, case, _):
            bound = context.bind_channel(body.token, body.address)
            if bound["case_id"] != case:
                raise HTTPException(404, "Канал не найден.")
            secret = token_urlsafe(32)
            db.execute("INSERT OR REPLACE INTO cc_ingress_credentials VALUES (?,?)",
                       (bound["channel_id"], digest(secret)))
            return {"channel_id": bound["channel_id"], "synthetic_email_token": secret}

    @router.post("/api/context/synthetic-email")
    def ingest(body: Incoming, request: Request, authorization: Annotated[str | None, Header()] = None):
        with transaction(request) as (db, context):
            bearer = re.fullmatch(r"Bearer ([a-zA-Z0-9_-]{40,64})", authorization or "")
            channel = None if not bearer else db.execute("""SELECT c.* FROM cc_ingress_credentials i
                JOIN cc_channels c ON c.id=i.channel_id WHERE token_hash=? AND c.status='active'
                AND c.address=?""", (digest(bearer[1]), body.address.lower())).fetchone()
            if not channel:
                raise HTTPException(401, "Требуется подтверждённый демонстрационный канал.")
            external = "mail-" + digest(channel["id"] + "|" + body.message_id)
            fingerprint = digest(body.model_dump_json())
            known = db.execute("SELECT * FROM cc_ingress_receipts WHERE external_id=?", (external,)).fetchone()
            if known:
                if known["fingerprint"] != fingerprint:
                    raise HTTPException(409, "Идентификатор письма уже использован.")
                return json.loads(known["receipt"])
            session = db.execute("""SELECT s.* FROM sessions s JOIN cc_session_links l ON l.session_id=s.id
                WHERE l.case_id=?""", (channel["case_id"],)).fetchone()
            sync(db, context, session)
            incoming = context.accept_verified(context.ingress_grant, external, body.address, body.subject, body.body)
            proposal = incoming.get("proposal") or {}
            if proposal.get("status") == "proposed":
                db.execute("INSERT INTO cc_bound_offers(proposal_id,session_id,revision) VALUES (?,?,?)",
                           (proposal["id"], session["id"], session["revision"]))
            receipt = {"status": incoming["status"], "proposal_id": proposal.get("id"),
                       "proposal_status": proposal.get("status")}
            db.execute("INSERT INTO cc_ingress_receipts VALUES (?,?,?)", (external, fingerprint, json.dumps(receipt)))
            return receipt

    @router.get(prefix + "/proposals/{proposal_id}")
    def preview(session_id: UUID, proposal_id: UUID, request: Request):
        with owned(request, session_id) as (db, context, case, actor):
            *_, data = edit_preview(db, str(session_id), str(proposal_id), store.dataset)
            return {**data, "case_revision": context.snapshot(actor, case)["revision"]}

    @router.post(prefix + "/proposals/{proposal_id}/confirm")
    def confirm(session_id: UUID, proposal_id: UUID, body: Consent, request: Request):
        sid, pid = str(session_id), str(proposal_id)
        with owned(request, session_id) as (db, context, case, actor):
            previous = db.execute("SELECT consent,result FROM cc_bound_offers WHERE proposal_id=? AND session_id=?",
                                  (pid, sid)).fetchone()
            fingerprint = digest(body.model_dump_json())
            if previous and previous["result"]:
                if previous["consent"] != fingerprint:
                    raise HTTPException(409, "Предложение уже подтверждено.")
                return json.loads(previous["result"])
            row, session, before, after, data = edit_preview(db, sid, pid, store.dataset)
            if any(data[name] != getattr(body, name) for name in ("session_revision", "sku", "quantity")):
                raise HTTPException(409, "Параметры подтверждения отличаются от расчёта.")

            def live(key):
                if key == sid:
                    return {"revision": session["revision"], "quote_version": session["quote_version"],
                            "owner_hash": access.client_owner(request)}
                return None

            def commit(key, instruction, request_id, expected_revision):
                if expected_revision != session["revision"]:
                    return {"status": 409}
                if key != sid or instruction != row["instruction"] or request_id != str(body.request_id):
                    return {"status": 409}
                message(db, sid, "customer", f"Подтверждаю изменение по письму: {body.sku} × {body.quantity}.")
                message(db, sid, "assistant", "Изменение по письму применено к заявке.")
                event(db, sid, "context_proposal_confirmed", f"{pid} · {body.sku} × {body.quantity}")
                if before.counteroffer and not after.counteroffer:
                    event(db, sid, "counteroffer_invalidated", "Количество изменено после подтверждения письма.")
                if manager_review_pending(after):
                    event(db, sid, "escalated", "После изменения количества требуется повторное согласование.")
                write_order(db, session, before, after, session["mode"], store.dataset)
                updated = db.execute("SELECT revision,quote_version FROM sessions WHERE id=?", (sid,)).fetchone()
                return {"status": 200, **dict(updated)}

            context.core = GuardedSessionCore(live, commit)
            result = context.confirm_proposal(actor, pid, body.case_revision, str(body.request_id))
            db.execute("UPDATE cc_bound_offers SET consent=?,result=? WHERE proposal_id=?",
                       (fingerprint, json.dumps(result), pid))
            return result

    return router
