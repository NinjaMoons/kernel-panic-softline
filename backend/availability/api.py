import re
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Request

from backend.agent_core import Turn
from backend.domain import mentioned_products, selection_pattern
from backend.intent import fold, numbers
from backend.solution_architect.api import owned_session

from .source import AvailabilityResult, SKU


INVENTORY = re.compile(r"\b(?:наличи[еяию]|остат(?:ок|ки|ков|ка)|склад[ае]?|срок\w* поставк\w*)\b")
OTHER_INTENT = re.compile(
    r"\b(?:кп|счет\w*|закаж\w*|оформ\w*|резерв\w*|заброниру\w*|купи\w*|добав\w*|"
    r"измен\w*|исправ\w*|поменя\w*|замени\w*|удал\w*|отправ\w*|сформир\w*|"
    r"перенес\w*|подтвержда\w*|выбира\w*|подбер\w*|"
    r"подобра\w*|подбор\w*|комплект\w*|сравн\w*|бюджет\w*|цен[ауые]|стоимост\w*|стоит|стоят|"
    r"скидк\w*|постоплат\w*|отсроч\w*|плательщик\w*)\b"
)
REASONS = {
    "not_covered": "Источник не содержит данных об этой позиции.",
    "stale": "Срок актуальности источника истёк.",
    "conflict": "Текущие источники расходятся.",
    "source_error": "Источник недоступен или содержит ошибку.",
    "future_timestamp": "Временная отметка источника ещё не наступила.",
    "quantity_unverified": "В источнике нет подтверждённого количества.",
    "confirmation_required": "Источник указывает, что поставка требует уточнения.",
}


def is_availability_question(text):
    normalized = fold(text)
    return bool(INVENTORY.search(normalized) and not OTHER_INTENT.search(normalized))


def requested_quantity(remainder, current_quantity):
    if re.search(r"\b(?:минус|тыс\w*|сот\w*|миллион\w*|дюжин\w*|половин\w*|завтра|послезавтра)\b"
                 r"|[+−-]\s*\d|\bк\s+\d|\d+\s*[/:–]\s*\d+", remainder):
        raise ValueError("Ambiguous quantity")
    counts = numbers(remainder)
    if not counts and not re.search(r"\d", remainder):
        return current_quantity
    if len(counts) != 1:
        raise ValueError("Expected one quantity")
    count = counts.pop()
    if count != count.to_integral_value() or not 1 <= count <= 10000:
        raise ValueError("Invalid quantity")
    return int(count)


def describe(result: AvailabilityResult):
    lines = [f"Проверка наличия {result.sku} на {result.checked_at.isoformat(timespec='seconds')}."]
    if result.reason in REASONS:
        lines.append(REASONS[result.reason])
    elif result.status == "unavailable":
        lines.append("Источник указывает, что позиция недоступна.")
    elif result.qty_available is not None:
        lines.append(f"По источнику доступно {result.qty_available} ед.")
        if result.reason == "partial":
            lines.append(f"Запрошенные {result.quantity} ед. доступны только частично.")
    else:
        lines.append("Источник отмечает позицию как доступную." if result.status == "available"
                     else "Источник указывает на ограниченную доступность.")
    if result.eta:
        lines.append(f"Ожидаемая дата по источнику {result.eta.isoformat()}.")
    if result.needs_manager:
        lines.append("Требуется подтверждение менеджера.")
    for evidence in result.evidence:
        kind = {"physical_stock": "физический склад", "electronic_license": "электронные лицензии",
                "vendor_confirmation": "сведения поставщика"}[evidence.fulfillment]
        label = "Синтетический источник" if evidence.source_kind == "synthetic" else "Источник"
        lines.append(f"{label} {evidence.source_id} · {evidence.source_revision} · {kind} · "
                     f"{evidence.timestamp.isoformat(timespec='seconds')}.")
    return "\n".join(lines)


class AvailabilityAgent:
    is_availability_question = staticmethod(is_availability_question)

    def __init__(self, base, source):
        self.base = base
        self.source = source

    @property
    def dataset(self):
        return self.base.dataset

    @property
    def enabled(self):
        return self.base.enabled

    @property
    def v2(self):
        return self.base.v2

    def run(self, latest, current, published, **context):
        if not is_availability_question(latest):
            return self.base.run(latest, current, published, **context)
        text = fold(latest)
        items = mentioned_products(text, self.dataset)
        if not items and re.fullmatch(r"(?:проверь(?:те)?\s+)?наличие (?:по заявке|в заказе)[?.!]?", text):
            items = list(current.items)
        if len(items) != 1:
            answer = "Уточните одну позицию каталога по названию или SKU и нужное количество."
            if not items and re.search(r"склад|гаранти", text):
                answer = "Достоверных складских остатков для этого запроса пока нет. " + answer
        else:
            sku = items[0]
            remainder = re.sub(selection_pattern(self.dataset.products[sku]), " ", text)
            try:
                quantity = requested_quantity(remainder, current.items.get(sku))
            except ValueError:
                answer = "Уточните одно целое количество от 1 до 10 000."
            else:
                result = self.source.check_availability(sku, quantity)
                answer = describe(result)
                if not result.eta and re.search(r"\b(?:когда|срок\w*|дат[ауые])\b", text):
                    answer += "\nДата поставки требует подтверждения менеджера."
        return Turn(current, answer, "demo", ["check_availability"])


def build_router(store, access, source):
    router = APIRouter(tags=["Availability"])

    @router.get("/api/sessions/{session_id}/availability/{sku}", response_model=AvailabilityResult)
    def check(session_id: UUID, sku: SKU, request: Request,
              quantity: Annotated[int | None, Query(ge=1, le=10000)] = None):
        with store.transaction() as db:
            owned_session(db, str(session_id), request, access)
        if sku not in store.dataset.products:
            raise HTTPException(404, "Позиция отсутствует в каталоге.")
        return source.check_availability(sku, quantity)

    return router
