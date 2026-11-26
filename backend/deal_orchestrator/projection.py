"""Project recorded business state without granting new powers."""

from decimal import Decimal
import re
from typing import Literal

from pydantic import Field

from backend.dataset import Dataset, StrictModel
from backend.domain import ConditionName, Order, Term, approval_error, money, standard_estimate


Audience = Literal["client", "manager"]
EVENT_LABELS = {
    "session_created": "Создана заявка",
    "solution_applied": "Клиент подтвердил перенос комплекта",
    "escalated": "Условия переданы на согласование",
    "manager_decision": "Менеджер принял решение по условиям",
    "counteroffer_proposed": "Менеджер предложил другие условия",
    "counteroffer_accepted": "Клиент принял встречное предложение",
    "counteroffer_rejected": "Клиент отклонил встречное предложение",
    "counteroffer_invalidated": "Встречное предложение отозвано после изменения",
    "quote_issued": "Сервер сформировал документы",
    "quote_superseded": "Сервер отозвал предыдущую версию",
}
AUTOMATED = {"quote_issued", "quote_superseded", "counteroffer_invalidated"}
RULE_SOURCE = "manager_rules:demo"


class Blocker(StrictModel):
    field: str
    reason: str
    source: str


class NextAction(StrictModel):
    kind: Literal[
        "respond_to_offer", "review_case", "verify_document_release", "verify_source",
        "request_field", "open_documents",
    ]
    actor: Literal["client", "manager", "system"]
    description: str


class ConditionCheck(StrictModel):
    name: ConditionName
    status: Literal["pending", "approved", "rejected"]
    requested_percent: Decimal | None
    requested_days: int | None
    approval_blocker: str | None = None
    allowed_decisions: list[Literal["approve", "reject", "counter"]] = Field(default_factory=list)
    counter_terms: Term | None = None
    source: str = RULE_SOURCE


class TraceEntry(StrictModel):
    kind: str
    occurred_at: str
    label: str
    document_version: int | None = None
    option_id: str | None = None
    catalog_revision: str | None = None
    source: str


class CatalogSource(StrictModel):
    sku: str
    revision: str
    unit_price_rub: str | None


class DealView(StrictModel):
    status: Literal["blocked", "pending", "ready"]
    revision: int
    catalog_revision: str
    standard_estimate_rub: str | None
    document_version: int | None
    documents: dict[str, str | None]
    outstanding: list[Blocker]
    conditions: list[ConditionCheck]
    offered_terms: dict[ConditionName, Term] = Field(default_factory=dict)
    catalog_sources: list[CatalogSource]
    next_actions: list[NextAction]
    trace: list[TraceEntry]
    automatic_steps_in_trace: int
    manual_effort_estimate_seconds: int | None = None


def fields_to_verify(order: Order, dataset: Dataset, document_version, has_invoice: bool) -> list[Blocker]:
    result = []
    if not order.items:
        result.append(Blocker(field="items", reason="Нужна хотя бы одна позиция.", source="current_order"))
    for sku, quantity in order.items.items():
        product = dataset.products.get(sku)
        source = f"{dataset.revision}:{sku}"
        if quantity is None:
            result.append(Blocker(field=f"{sku}.quantity", reason="Уточните количество.", source="current_order"))
        if not product or product["price"] is None:
            result.append(Blocker(field=f"{sku}.price", reason="Подтвердите цену по действующему каталогу.",
                                  source=source))
    if order.items and ((dataset.annual and order.period != "annual") or
                        (not dataset.annual and order.period is not None)):
        result.append(Blocker(field="period", reason="Подтвердите доступный период лицензии.", source=dataset.revision))
    if dataset.payers is not None and order.items and order.payer_id not in dataset.payers:
        result.append(Blocker(
            field="payer", reason="Для счёта нужно подтверждённое юридическое лицо.", source="payer_registry",
        ))
    if document_version is not None and not has_invoice and not any(item.field == "payer" for item in result):
        result.append(Blocker(field="invoice", reason="Проверьте наличие счёта текущей версии.", source="documents"))
    return result


def inspect_condition(name, term, audience, has_offer) -> ConditionCheck:
    item = ConditionCheck(name=name, status=term.status, requested_percent=term.requested_percent,
                          requested_days=term.requested_days)
    if term.status != "pending" or has_offer:
        return item
    item.approval_blocker = approval_error(name, term)
    if audience == "manager":
        item.allowed_decisions = ["reject", "counter"] if item.approval_blocker else ["approve", "reject", "counter"]
        proposed = {
            "discount": Term(requested_percent=Decimal("5")),
            "postpay": Term(requested_days=15),
            "priority": Term(requested_days=1),
        }[name]
        if approval_error(name, proposed) is None:
            item.counter_terms = proposed
    return item


def recorded_trace(events) -> list[TraceEntry]:
    trace = []
    for event in events:
        kind = event["type"]
        if kind not in EVENT_LABELS:
            continue
        version = option = revision = None
        if kind in ("quote_issued", "quote_superseded") and (
            found := re.search(r"\bверсии (\d+)", event["detail"])
        ):
            version = int(found[1])
        if kind == "solution_applied" and (found := re.match(
            r"^(SA-[0-9A-F]{10}) · ([A-Za-z0-9:_-]{1,100}) · ", event["detail"],
        )):
            option, revision = found.groups()
        trace.append(TraceEntry(
            kind=kind, occurred_at=event["created_at"], label=EVENT_LABELS[kind],
            document_version=version, option_id=option, catalog_revision=revision, source="recorded_business_event",
        ))
    return trace


def project(
    order: Order, dataset: Dataset, *, revision: int, document_version: int | None,
    document_kinds: set[str], events, audience: Audience, session_id: str,
    manual_seconds_per_step: int | None = None,
) -> DealView:
    blockers = fields_to_verify(order, dataset, document_version, "invoice" in document_kinds)
    pending = [inspect_condition(name, term, audience, order.counteroffer is not None)
               for name, term in order.terms.items()]
    actions = []
    if order.counteroffer is not None:
        state = "pending"
        actions.append(NextAction(
            kind="respond_to_offer", actor="client", description="Клиенту нужно ответить на текущее предложение.",
        ))
    elif order.support == "pending" or any(term.status == "pending" for term in pending):
        state = "pending"
        actions.append(NextAction(
            kind="review_case", actor="manager",
            description="Менеджер проверяет заявку и принимает решение по ожидающим условиям.",
        ))
    elif blockers:
        state = "blocked"
    elif document_version is None:
        state = "pending"
        actions.append(NextAction(
            kind="verify_document_release", actor="system", description="Проверьте состояние выпуска документов.",
        ))
    else:
        state = "ready"

    for blocker in blockers:
        if blocker.field.endswith(".price") or blocker.field == "invoice":
            kind, role = "verify_source", "manager"
        else:
            kind, role = "request_field", "client"
        actions.append(NextAction(kind=kind, actor=role, description=blocker.reason))
    docs = {}
    if document_version is not None:
        actions.append(NextAction(
            kind="open_documents", actor="client", description="Клиент может открыть документы актуальной версии.",
        ))
        if audience == "client":
            docs = {kind: f"/api/sessions/{session_id}/documents/{document_version}/{kind}"
                    for kind in sorted(document_kinds)}

    trace = recorded_trace(events)
    automated = sum(entry.kind in AUTOMATED for entry in trace)
    sources = [
        CatalogSource(sku=sku, revision=dataset.revision, unit_price_rub=money(price) if price is not None else None)
        for sku in order.items for price in [dataset.products.get(sku, {}).get("price")]
    ]
    return DealView(
        status=state, revision=revision, catalog_revision=dataset.revision,
        standard_estimate_rub=standard_estimate(order, dataset), document_version=document_version,
        documents=docs, outstanding=blockers, conditions=pending,
        offered_terms=order.counteroffer.terms if order.counteroffer else {}, catalog_sources=sources,
        next_actions=actions, trace=trace,
        automatic_steps_in_trace=automated,
        manual_effort_estimate_seconds=automated * manual_seconds_per_step if manual_seconds_per_step else None,
    )
