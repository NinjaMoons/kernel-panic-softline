"""Commercial rules confirmed for the Softline contest profile on 27.11.2026.

A catalog price can be shown and placed on a quote or invoice even when the
offer is not in stock. The agent may apply a discount of at most 5% when the
client has no coupon. Deferred payment goes to a manager and is not invented.
"""

from dataclasses import dataclass
from decimal import Decimal
import re

from backend.intent import fold


_DEFER = re.compile(r"\b(?:отсроч\w*|постоплат\w*)\b")
_COUPON = re.compile(r"(?<!без\s)(?<!без)\b(?:купон\w*|промокод\w*)\b")
_DISCOUNT = re.compile(r"\b(?:скидк\w*|дисконт\w*)\b")
_PERCENT = re.compile(r"(\d{1,2}(?:[.,]\d{1,2})?)\s*%")
_APPLY = re.compile(
    r"\b(?:дайте|дашь|сделайте|сделай|хочу|прошу|можно|примените|применить|предложите|предложи)\b"
)
_CATALOG_DISCOUNT = re.compile(
    r"\b(?:срок\w*|продолжительн\w*|поле|какая|какой|какое|указан\w*|записан\w*)\b"
)
_NOT_HELPED = re.compile(r"не помог")
_KEY = re.compile(r"ключ")
_KEY_MISSING = re.compile(r"не приш|не получ|не приход")
_ACTIVATE = re.compile(r"не активир")
_REFUND = re.compile(r"\bвозврат")
_CARD = re.compile(r"системн\w*\s+требован|правил\w*\s+лицензир|тип\w*\s+лиценз")

_KEY_HELP = "После входа в личный кабинет откройте раздел «Дистрибутивы и ключи»."
_ACTIVATE_HELP = (
    "Проверьте ключ в разделе «Дистрибутивы и ключи» и повторите активацию по инструкции производителя."
)
_REFUND_HELP = (
    "Откройте заказ в разделе «Счета и платежи» личного кабинета и проверьте, доступен ли возврат для этой лицензии."
)
_MANAGER = "Инструкция не закрыла вопрос. Подключаю менеджера, срок и индивидуальные условия он подтвердит сам."


@dataclass(frozen=True)
class CommercialPolicy:
    percent: Decimal | None = None
    deferral: bool = False
    reason: str | None = None

    @property
    def answer(self) -> str:
        if self.deferral:
            return "Отсрочку сразу передаю менеджеру. Сам срок оплаты не назначаю."
        if self.reason == "купон":
            return "Купон не проверяю по каталогу. Подключаю менеджера."
        if self.reason == "скидка":
            return "Скидку больше 5% сам не применяю. Подключаю менеджера."
        if self.percent is not None:
            return f"Могу применить скидку {self.percent:f}% к цене каталога. Купон для этого не нужен."
        return ""


def card_attribute(text: str) -> str | None:
    folded = fold(text or "")
    if re.search(r"системн\w*\s+требован", folded):
        return "Системные требования"
    if re.search(r"правил\w*\s+лицензир|тип\w*\s+лиценз", folded):
        return "Тип лицензии"
    return None


def commercial_policy(text: str) -> CommercialPolicy:
    folded = fold(text or "")
    if _DEFER.search(folded):
        return CommercialPolicy(deferral=True, reason="отсрочка")
    asks = bool(_DISCOUNT.search(folded)) and (
        bool(_PERCENT.search(folded)) or bool(_APPLY.search(folded))
    )
    if asks and _CATALOG_DISCOUNT.search(folded) and not _PERCENT.search(folded):
        asks = False
    if not asks:
        return CommercialPolicy()
    if _COUPON.search(folded):
        return CommercialPolicy(reason="купон")
    percents = [Decimal(match.group(1).replace(",", ".")) for match in _PERCENT.finditer(folded)]
    if not percents:
        return CommercialPolicy(percent=Decimal("5"))
    if len(percents) != 1 or percents[0] <= 0 or percents[0] > Decimal("5"):
        return CommercialPolicy(reason="скидка")
    return CommercialPolicy(percent=percents[0])


@dataclass(frozen=True)
class AfterSale:
    answer: str
    status: str
    escalate: bool
    source_url: str


def after_sale_decision(text: str) -> AfterSale | None:
    folded = fold(text or "")
    key = bool(_KEY.search(folded) and _KEY_MISSING.search(folded))
    activate = bool(_ACTIVATE.search(folded))
    refund = bool(_REFUND.search(folded))
    if not (key or activate or refund or (_NOT_HELPED.search(folded) and "инструкц" in folded)):
        return None
    if _NOT_HELPED.search(folded):
        return AfterSale(_MANAGER, "unknown", True, "https://docs.softline.com/ru-ru/lk/fulfillment")
    if key:
        return AfterSale(_KEY_HELP, "answered", False, "https://docs.softline.com/ru-ru/lk/fulfillment")
    if activate:
        return AfterSale(_ACTIVATE_HELP, "answered", False, "https://docs.softline.com/ru-ru/lk/fulfillment")
    return AfterSale(_REFUND_HELP, "answered", False, "https://docs.softline.com/ru-ru/lk/view-statuses")
