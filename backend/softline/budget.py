"""Recognize explicit price ceilings without confusing quantities with money."""

from decimal import Decimal
import re


_NUMBER = r"\d(?:[\d ]{0,11}\d)?(?:[,.]\d{1,2})?"
_THOUSAND = r"(?:тысяч(?:а|и)?|тыс\.?|[кk])(?![a-zа-я])"
_AMOUNT = rf"{_NUMBER}(?:\s*{_THOUSAND})?"
_EXPLICIT_HEAD = (
    r"не\s+(?:дороже|более|больше|выше)"
    r"|бюджет(?:ом)?(?:\s*[:=–—-])?(?:\s+до)?"
    r"|цен[аы]\s+(?:максимум|не\s+выше|до)"
    r"|только\s+до"
)
_CURRENCY = r"₽|рубл(?:ь|я|ей)\b|руб\b\.?|р\b\.?|rub\b|rur\b|usd\b|eur\b|доллар\w*\b|евро\b|[$€]"
BUDGET = re.compile(rf"\b(?:{_EXPLICIT_HEAD}|до)\s*({_AMOUNT})\s*({_CURRENCY})")
_EXPLICIT_LIMIT = re.compile(rf"\b(?:{_EXPLICIT_HEAD})\s*[$€₽]?\s*{_AMOUNT}(?!\d)")
_LOOSE_MONETARY_LIMIT = re.compile(rf"\bдо\s+\d[\d.,\s]{{0,16}}(?:{_THOUSAND})?\s*(?:{_CURRENCY})")
_NON_MONEY_UNIT = re.compile(
    r"\s*(?:пользовател\w*|сотрудник\w*|устройств\w*|компьютер\w*|пк|"
    r"рабоч\w*\s+мест\w*|год\w*|лет|месяц\w*|мес\.?|дн\w*)\b"
)
_THOUSAND_SUFFIX = re.compile(rf"\s*{_THOUSAND}$")


def budget_amount(value: str) -> Decimal:
    scale = 1000 if _THOUSAND_SUFFIX.search(value) else 1
    normalized = _THOUSAND_SUFFIX.sub("", value).replace(" ", "").replace(",", ".")
    return Decimal(normalized) * scale


def _currency_key(value: str) -> str:
    if value.startswith(("ру", "р.")) or value in {"₽", "р", "rub", "rur"}:
        return "rub"
    if value.startswith("доллар") or value in {"usd", "$"}:
        return "usd"
    return "eur"


def unresolved_price_cap(text: str) -> bool:
    """Fail closed on unpriced or competing explicit money limits."""
    budgets = list(BUDGET.finditer(text))
    for match in (*_EXPLICIT_LIMIT.finditer(text), *_LOOSE_MONETARY_LIMIT.finditer(text)):
        if _NON_MONEY_UNIT.match(text, match.end()):
            continue
        if not any(budget.start() <= match.start() < budget.end() for budget in budgets):
            return True
    return len({(budget_amount(match[1]), _currency_key(match[2])) for match in budgets}) > 1
