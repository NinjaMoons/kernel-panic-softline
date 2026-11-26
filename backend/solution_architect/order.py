"""Convert a confirmed, server-built option into the existing order executor."""

from decimal import Decimal

from backend.dataset import Dataset
from backend.domain import Order, standard_estimate
from backend.intent import ActionContext, IntentPlan, PlanRejected, execute_plan

from .models import CandidateSolution, Requirements


def prepare_order(
    current: Order, option: CandidateSolution, requirements: Requirements, dataset: Dataset, revision: int,
) -> tuple[Order, Decimal]:
    actions = []
    for line in option.lines:
        raw = dataset.products.get(line.sku)
        if raw is None or raw["price"] != line.unit_price_rub:
            raise PlanRejected("Каталог изменился. Выполните подбор заново.")
        if current.items.get(line.sku) == line.quantity:
            continue
        verb = "set_quantity" if line.sku in current.items else "add_item"
        text = (f"Измени количество {line.sku} до {line.quantity}" if verb == "set_quantity"
                else f"Добавь {line.quantity} лицензий {line.sku}")
        actions.append({"action": verb, "sku": line.sku, "value": line.quantity, "evidence": text})

    terms = requirements.commercial
    for name, value, evidence in (
        ("discount", terms.discount_percent, f"Прошу скидку {terms.discount_percent:f}%"
         if terms.discount_percent is not None else ""),
        ("postpay", terms.postpay_days, f"Прошу постоплату на {terms.postpay_days} дней"),
        ("priority", terms.priority_days, f"Прошу ускоренную активацию за {terms.priority_days} рабочих дней"),
    ):
        if value is not None:
            actions.append({"action": "request_terms", "name": name, "value": float(value), "evidence": evidence})

    if actions:
        plan = IntentPlan.model_validate({"actions": actions})
        envelope = ". ".join(action["evidence"] for action in actions)
        updated = execute_plan(
            plan, current, ActionContext(envelope, revision=revision, can_edit=True), dataset,
            expected_revision=revision,
        ).order
    else:
        updated = current.model_copy(deep=True)

    estimate = standard_estimate(updated, dataset)
    if estimate is None:
        raise PlanRejected("Уточните незаполненные позиции, цены или период текущей заявки.")
    total = Decimal(estimate)
    if requirements.budget_rub is not None and total > requirements.budget_rub:
        raise PlanRejected("После переноса общая сумма заявки превышает бюджет. Состав заявки сохранён.")
    return updated, total
