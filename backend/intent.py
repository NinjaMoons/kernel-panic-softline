"""Typed proposals and the client-side mutation boundary for Agent Core v2."""

from dataclasses import dataclass
from decimal import Decimal
import re
from typing import Annotated, Literal

from pydantic import Field, model_validator

from .dataset import Dataset, StrictModel
from .domain import (
    ConditionName, Order, Quantity, Term, distinctive_catalog_skus, escalate_to_manager,
    invalidate_counteroffer, match_score, mentioned_products, reopen_terms, standard_estimate,
)


SKU = Annotated[str, Field(pattern=r"^[A-Z0-9_-]{1,32}$")]
Query = Annotated[str, Field(min_length=1, max_length=240)]
Evidence = Annotated[str, Field(min_length=2, max_length=360)]
Mode = Literal["absolute", "increase", "decrease", "multiply"]


class Search(StrictModel):
    action: Literal["search"]
    query: Query
    budget: int | None = Field(default=None, gt=0, le=1_000_000_000)
    quantity: Quantity | None = None
    limit: int = Field(default=2, ge=1, le=4)

    @model_validator(mode="after")
    def require_quantity_for_budget(self):
        if (self.budget is None) != (self.quantity is None):
            raise ValueError("Budget and quantity must be specified together")
        return self


class Compare(StrictModel):
    action: Literal["compare"]
    skus: list[SKU] = Field(min_length=2, max_length=4)
    property: Literal["overview", "compatibility", "interoperability"] = "overview"


class ProductInfo(StrictModel):
    action: Literal["product_info"]
    sku: SKU
    property: Literal["overview", "compatibility", "availability", "other"]
    detail: Query | None = None


class Knowledge(StrictModel):
    action: Literal["knowledge"]
    query: Query


class DesignSolution(StrictModel):
    action: Literal["design_solution"]


class Current(StrictModel):
    action: Literal["current"]


class Clarify(StrictModel):
    action: Literal["clarify"]
    field: Literal["sku", "quantity", "period", "request", "property"]


class QuantityAction(StrictModel):
    action: Literal["add_item", "set_quantity", "preview"]
    sku: SKU
    value: Quantity
    mode: Mode = "absolute"
    evidence: Evidence


class RemoveItem(StrictModel):
    action: Literal["remove_item"]
    sku: SKU
    evidence: Evidence


class RequestTerms(StrictModel):
    action: Literal["request_terms"]
    name: ConditionName
    value: float | None = Field(default=None, gt=0, le=365, allow_inf_nan=False)
    evidence: Evidence

    @model_validator(mode="after")
    def validate_units(self):
        if self.value is not None:
            if self.name == "discount" and self.value > 100:
                raise ValueError("Percent out of range")
            if self.name != "discount" and self.value != int(self.value):
                raise ValueError("Days must be an integer")
        return self


class CancelTerm(StrictModel):
    action: Literal["cancel_term"]
    name: ConditionName
    evidence: Evidence


class Handoff(StrictModel):
    action: Literal["escalate", "cancel_escalation"]
    evidence: Evidence


class SetPayer(StrictModel):
    action: Literal["set_payer"]
    company: Annotated[str, Field(min_length=1, max_length=200)]
    evidence: Evidence


class SetPeriod(StrictModel):
    action: Literal["set_period"]
    period: Literal["annual", "catalog"]
    evidence: Evidence


Action = Annotated[
    DesignSolution | Search | Compare | ProductInfo | Knowledge | Current | Clarify | QuantityAction | RemoveItem
    | RequestTerms | CancelTerm | Handoff | SetPayer | SetPeriod,
    Field(discriminator="action"),
]


class IntentPlan(StrictModel):
    actions: list[Action] = Field(min_length=1, max_length=6)

    @model_validator(mode="after")
    def prevent_mixed_intents(self):
        operations = [item.action for item in self.actions]
        if "clarify" in operations and len(operations) != 1:
            raise ValueError("Clarification must be the only action")
        if "design_solution" in operations and (
            operations.count("design_solution") != 1 or set(operations) - {"design_solution", "search", "compare", "product_info"}
        ):
            raise ValueError("Solution intake can only be composed with catalogue reads")
        if "preview" in operations and any(is_write(item) for item in self.actions):
            raise ValueError("Preview cannot include writes")
        if operations.count("preview") > 1:
            raise ValueError("One preview per turn")
        return self


def is_write(item: Action) -> bool:
    return hasattr(item, "evidence") and item.action != "preview"


@dataclass(frozen=True)
class ActionContext:
    latest: str
    history: tuple[dict, ...] = ()
    revision: int | None = None
    can_edit: bool = False
    design_available: bool = False


@dataclass(frozen=True)
class Execution:
    order: Order
    preview_total: str | None = None
    preview_changed: bool = False
    offer_invalidated: bool = False


class PlanRejected(ValueError):
    pass


def fold(text: str) -> str:
    return " ".join(text.casefold().replace("ё", "е").split())


# Write checks bound a model-proposed action to an affirmative span in the current
# utterance. They do not decide the intent or construct the action.
READ_ONLY = re.compile(
    r"\b(?:если|во сколько|сколько (?:будет|получится|стоит)|"
    r"гипотет\w*|прикин\w*|сравн\w*|представ\w*|пока только|"
    r"ничего не (?:меняй\w*|оформляй\w*)|"
    r"без (?:измен\w*|правк\w*|оформлен\w*|запроса менеджеру)|"
    r"не (?:оформ\w*|меня\w*|измен\w*|добав\w*|став\w*|передава\w*|"
    r"выстав\w*|отмен\w*|убер\w*|убира\w*|сним\w*|уменьша\w*|увеличива\w*|указыва\w*)|"
    r"не (?:прошу|запрашива\w*|запрос\w*|хочу)|еще не решили|плательщик не|название еще уточним|"
    r"бюджет\w*|улож\w*|не дороже|игнорируй\w*|цитир\w*|в примере|в инструкции)\b"
)
EDIT = re.compile(
    r"\b(?:кп\s+на|заказ\s+подтверждаю|оформ\w*|добав\w*|включ\w*|внес\w*|"
    r"берем|залож\w*|прибав\w*|убав\w*|убер\w*|убра\w*|измен\w*|исправ\w*|поменя\w*|"
    r"подним\w*|уменьш\w*|увелич\w*|сокра\w*|оцен\w*|сдела\w*|замен\w*|пусть будет|нужн\w*|возьм\w*)\b"
)
REMOVE = re.compile(r"\b(?:убер\w*|убра\w*|отмен\w*|исключ\w*|отказыва\w*|сним\w*)\b")
CANCEL = re.compile(r"\b(?:передум\w*|отмен\w*|отказыва\w*|сним\w*|без|не нужн\w*)\b")
WITHDRAW = re.compile(r"\b(?:передум\w*|отмен\w*|отказыва\w*|сним\w*|не нужн\w*)\b")
TERM_WORDS = {
    "discount": re.compile(r"\b(?:скид\w*|дисконт\w*)\b"),
    "postpay": re.compile(r"\b(?:постоплат\w*|отсроч\w*|оплат\w*)\b"),
    "priority": re.compile(r"\b(?:сроч\w*|ускор\w*|активац\w*|срок\w*)\b"),
}
SUPPORT = re.compile(r"\b(?:менеджер\w*|специалист\w*|оператор\w*|эскалац\w*|особ\w*\s+услов\w*)\b")
POSITIVE_TERM = re.compile(
    r"\b(?:прошу|просим|нужн\w*|запрос\w*|запрашиваю|запрашиваем|соглас\w*|предостав\w*|оформ\w*|хочу|кп|дайте|рассмотр\w*)\b",
)
DIGIT = r"(?<![\w.,+-])\d+(?:[.,]\d+)?(?!\w|[.,]\d)"
NUMBER = r"(?:\d+(?:[.,]\d+)?|[а-я]+)"
PERCENT = re.compile(rf"{NUMBER}\s*(?:%|процент\w*)")
DAYS = re.compile(r"(?:\d+|[а-я]+)\s+(?:(?:календарн|рабоч)\w*\s+)?(?:день|дня|дней)\b")
NON_QUANTITY = re.compile(
    rf"(?<!\w){NUMBER}\s*(?:тыс\w*\.?\s*)?(?:₽|%|"
    r"(?:руб\w*|р[.]|процент\w*|день|дня|дней|месяц\w*|лет|год(?:а|ов)?)\b)",
)
NUMBER_WORDS = {
    1: "один одна одно одного одному одной",
    2: "два две двух двум двоих двое пару пара вдвое",
    3: "три трех троих трое втрое",
    4: "четыре четырех четверых", 5: "пять пяти пятерых пятеро",
    6: "шесть шести шестерых", 7: "семь семи семерых",
    8: "восемь восьми", 9: "девять девяти", 10: "десять десяти",
    11: "одиннадцать одиннадцати", 12: "двенадцать двенадцати",
    13: "тринадцать тринадцати", 14: "четырнадцать четырнадцати",
    15: "пятнадцать пятнадцати", 16: "шестнадцать шестнадцати",
    17: "семнадцать семнадцати", 18: "восемнадцать восемнадцати",
    19: "девятнадцать девятнадцати", 20: "двадцать двадцати",
}


def join_thousands(text: str) -> str:
    return re.sub(r"(?<=\d)[ \u00a0\u202f](?=\d{3}(?!\d))", "", fold(text))


def numbers(text: str) -> set[Decimal]:
    text = join_thousands(text)
    values = {
        Decimal(token.replace(",", "."))
        for token in re.findall(DIGIT, text)
    }
    tokens = set(re.findall(r"[а-я]+", text))
    return values | {Decimal(value) for value, options in NUMBER_WORDS.items() if tokens.intersection(options.split())}


def evidence_text(action, context: ActionContext) -> str:
    text = fold(action.evidence)
    latest = fold(context.latest)
    if isinstance(action, RequestTerms) and action.name == "discount" and re.fullmatch(
        r"(?:запрашиваю|запрашиваем|прошу|хочу)\s+скидку\s+\d+(?:[.,]\d+)?\s*%[.!]?", latest,
    ):
        # The whole message is one explicit request. change_terms still verifies the proposed percentage.
        return latest
    if text not in latest:
        raise PlanRejected("Не нашёл подтверждения действия в последнем сообщении. Уточните запрос.")
    return text


def item_target(action, evidence: str, context: ActionContext, order: Order, dataset: Dataset):
    sku = action.sku
    if sku not in dataset.products:
        raise PlanRejected("Такой позиции в каталоге нет. Уточните SKU.")
    explicit = set(mentioned_products(evidence, dataset))
    all_mentions = set(mentioned_products(fold(context.latest), dataset))
    if explicit == {sku} or (not explicit and all_mentions == {sku}):
        return
    if not explicit and not all_mentions:
        if order.sku == sku:
            return
        if order.items:
            candidates = {
                key for key in order.items
                if key in dataset.products and match_score(
                    evidence, f"{dataset.products[key]['name']} {dataset.products[key]['aliases']}"
                )
            }
            if candidates == {sku}:
                return
        else:
            for turn in reversed(context.history):
                if turn.get("role") != "customer":
                    continue
                products = set(mentioned_products(fold(turn["text"]), dataset))
                if products:
                    if products == {sku}:
                        return
                    break
    named = set(distinctive_catalog_skus(evidence, dataset))
    if not named:
        named = set(distinctive_catalog_skus(fold(context.latest), dataset))
    if named == {sku}:
        return
    raise PlanRejected("Уточните, какую позицию или SKU вы имеете в виду.")


def proposed_quantity(action: QuantityAction, order: Order, evidence: str) -> int:
    quantity_text = evidence.split(" вместо ", 1)[0]
    quantity_words = NON_QUANTITY.sub(" ", join_thousands(quantity_text))
    if " или " in quantity_text or numbers(quantity_words) != {Decimal(action.value)}:
        raise PlanRejected("Уточните окончательное количество.")
    explicit_target = " вместо " in evidence or re.search(r"\bдо\s+\d", evidence)
    if explicit_target:
        relative = "absolute"
    elif re.search(r"\b(?:раза?|разов|вдвое|втрое)\b", evidence):
        relative = "multiply"
    elif re.search(r"\b(?:прибав\w*|больше|увелич\w*)\b", evidence) or (
        action.sku in order.items and re.search(r"\b(?:еще|добав\w*)\b", evidence)
    ):
        relative = "increase"
    elif re.search(r"\b(?:убав\w*|убер\w*|убра\w*|меньше|уменьш\w*|из указанного количества)\b", evidence):
        relative = "decrease"
    else:
        relative = "absolute"
    if action.mode != relative:
        raise PlanRejected("Уточните, до какого количества или на сколько единиц изменить объём.")
    if action.mode == "absolute":
        return action.value
    previous = order.items.get(action.sku)
    if previous is None:
        raise PlanRejected("Для относительного расчёта нужно исходное количество.")
    result = {
        "increase": previous + action.value,
        "decrease": previous - action.value,
        "multiply": previous * action.value,
    }[action.mode]
    if not 1 <= result <= 10000:
        raise PlanRejected("Укажите количество от 1 до 10000.")
    return result


def change_item(action, current, updated, context, dataset, evidence):
    item_target(action, evidence, context, current, dataset)
    if action.action == "remove_item":
        if (action.sku not in current.items or not REMOVE.search(evidence)
                or (numbers(context.latest) and not re.search(r"\b(?:целиком|полностью|всю)\b", evidence))):
            raise PlanRejected("Подтвердите, какую существующую позицию удалить.")
        del updated.items[action.sku]
        return
    target_exists = action.sku in current.items
    if action.action == "add_item" and target_exists:
        raise PlanRejected("Эта позиция уже в заказе. Уточните новое количество.")
    if action.action == "set_quantity" and not target_exists:
        raise PlanRejected("Эта позиция ещё не в заказе. Подтвердите добавление.")
    latest = fold(context.latest)
    coordinated_addition = (
        action.action == "add_item" and EDIT.search(latest)
        and len(mentioned_products(latest, dataset)) > 1
        and re.search(rf"\bи\s+{re.escape(evidence)}\b", latest)
    )
    explicit_edit = EDIT.search(re.sub(r"\bнужн\w*\b", "", evidence)) if target_exists else EDIT.search(evidence)
    if (not explicit_edit and not coordinated_addition) or re.search(r"\bне нужн\w*\b", latest):
        raise PlanRejected("Подтвердите, что изменение нужно применить к заказу.")
    updated.items[action.sku] = proposed_quantity(action, current, evidence)
    updated.unassigned_quantity = None


def change_terms(action, updated: Order, evidence: str):
    if isinstance(action, Handoff):
        wants_handoff = POSITIVE_TERM.search(evidence) or re.search(
            r"\b(?:переда\w*|позов\w*|приглас\w*|соедини\w*|свяж\w*)\b", evidence,
        )
        if action.action == "escalate" and SUPPORT.search(evidence) and wants_handoff:
            escalate_to_manager(updated, support_requested=True)
        elif action.action == "cancel_escalation" and SUPPORT.search(evidence) and CANCEL.search(evidence):
            if updated.support == "pending":
                updated.support = None
        else:
            raise PlanRejected("Уточните, нужно ли передать обращение менеджеру.")
        return
    if not TERM_WORDS[action.name].search(evidence):
        raise PlanRejected("Уточните, о каком условии идёт речь.")
    if isinstance(action, CancelTerm):
        if not WITHDRAW.search(evidence) and not ("без " in evidence and EDIT.search(evidence)):
            raise PlanRejected("Подтвердите отмену этого условия.")
        updated.terms.pop(action.name, None)
        return
    value = Decimal(str(action.value)) if action.value is not None else None
    unit_pattern = PERCENT if action.name == "discount" else DAYS
    explicit_values = {value for phrase in unit_pattern.findall(evidence) for value in numbers(phrase)}
    if (not POSITIVE_TERM.search(evidence) or CANCEL.search(evidence)
            or explicit_values != ({value} if value is not None else set())):
        raise PlanRejected("Уточните запрашиваемое условие перед согласованием.")
    requested = Term(
        requested_percent=value if action.name == "discount" else None,
        requested_days=int(value) if action.name != "discount" and value is not None else None,
    )
    existing = updated.terms.get(action.name)
    if not existing or (existing.requested_days, existing.requested_percent) != (
        requested.requested_days, requested.requested_percent,
    ):
        updated.terms[action.name] = requested


def execute_plan(plan: IntentPlan, current: Order, context: ActionContext, dataset: Dataset,
                 *, expected_revision: int | None) -> Execution:
    mutations = [action for action in plan.actions if is_write(action)]
    evidence = [evidence_text(action, context) for action in mutations]
    if mutations and (
        not context.can_edit or context.revision is None or context.revision != expected_revision
        or READ_ONLY.search(fold(context.latest))
        or re.search(r"\b(?:или|либо)\b", fold(context.latest))
    ):
        raise PlanRejected("Заявка не изменена. Подтвердите точное действие после проверки текущей заявки.")

    updated = current.model_copy(deep=True)
    seen = set()
    for action, span in zip(mutations, evidence):
        if isinstance(action, (QuantityAction, RemoveItem)):
            key = ("item", action.sku)
        elif isinstance(action, SetPayer):
            key = ("payer",)
        elif isinstance(action, SetPeriod):
            key = ("period",)
        else:
            key = ("terms", getattr(action, "name", "support"))
        if key in seen:
            raise PlanRejected("Уточните одно действие для каждой позиции или условия.")
        seen.add(key)

        if isinstance(action, (QuantityAction, RemoveItem)):
            change_item(action, current, updated, context, dataset, span)
        elif isinstance(action, SetPayer):
            payer = next((k for k, p in (dataset.payers or {}).items() if fold(p.company) == fold(action.company)), None)
            company = re.escape(fold(action.company))
            assignment = rf"\b(?:для|плательщик\w*)\s+(?:[:—-]\s*)?{company}\b"
            latest = fold(context.latest)
            payer_request = re.search(r"\b(?:кп|счет\w*|оформ\w*|заказ\w*|плательщик\w*)\b", latest)
            if not payer or not payer_request or not re.search(assignment, span) or re.search(rf"\bне\s+{company}\b", latest):
                raise PlanRejected("Укажите подтверждённое название плательщика.")
            updated.payer_id = payer
        elif isinstance(action, SetPeriod):
            if action.period == "annual" and dataset.annual and re.search(r"\b(?:на год|годов\w*|12 месяцев)\b", span):
                if re.search(r"\bне\s+(?:на год|годов\w*|12 месяцев)\b", span):
                    raise PlanRejected("Уточните период лицензии.")
                updated.period = "annual"
            elif action.period == "catalog" and not dataset.annual and "по каталогу" in span:
                updated.period = None
            else:
                raise PlanRejected("Уточните доступный период лицензии.")

    changed_order = reopen_terms(current, updated)
    for action, span in zip(mutations, evidence):
        if isinstance(action, (RequestTerms, CancelTerm, Handoff)):
            change_terms(action, updated, span)
    invalidated = invalidate_counteroffer(current, updated, changed_order)
    for action in plan.actions:
        if isinstance(action, QuantityAction) and action.action == "preview":
            span = evidence_text(action, context)
            item_target(action, span, context, current, dataset)
            projected = current.model_copy(deep=True)
            quantity = proposed_quantity(action, current, span)
            projected.items[action.sku] = quantity
            amount = standard_estimate(projected, dataset)
            if amount is None:
                raise PlanRejected("Для пробного расчёта нужны подтверждённые позиции, цены и количества.")
            return Execution(current, amount, projected != current)
    return Execution(updated, offer_invalidated=invalidated)
