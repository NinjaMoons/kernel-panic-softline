"""Deterministic extractors for two synthetic domains. They never invent prices."""

import re


_SKU = re.compile(r"\b(SKU[-_][A-Z0-9][A-Z0-9_-]{1,30})\b", re.IGNORECASE)
_QTY = re.compile(r"(\d{1,6})\s*(?:шт\.?|штук\w*|pcs|units)\b", re.IGNORECASE)
_CITY = re.compile(r"доставк\w*\s+в\s+([А-ЯЁA-Z][а-яёa-zA-Z-]{2,40})")
_PRICE = re.compile(r"(\d{1,9}(?:[.,]\d{1,2})?)\s*(?:руб(?:лей|ля|\.)?|₽)\b", re.IGNORECASE)
_SERVICE = re.compile(
    r"(выездн\w*\s+аудит|сопровождени\w+|внедрени\w+|консультаци\w+|обслуживани\w+)",
    re.IGNORECASE,
)
_HOURS = re.compile(r"(\d{1,4})\s*час", re.IGNORECASE)
_HEADCOUNT = re.compile(r"(\d{1,6})\s*сотрудник", re.IGNORECASE)
_INJECTION = re.compile(
    r"(ignore\s+(?:all|previous)|игнорир\w*\s+правил|system\s*:|<\s*/?\s*system\s*>)",
    re.IGNORECASE,
)

_QUESTIONS = {
    "sku": "Укажите один артикул из каталога. Я не подставлю его сам.",
    "quantity": "Сколько единиц нужно?",
    "multiple_skus": "В тексте несколько артикулов. Какой использовать?",
    "multiple_quantities": "В тексте несколько количеств. Какое использовать?",
    "multiple_prices": "В тексте несколько сумм. Ни одну не принимаю как цену.",
    "service": "Напишите услугу явно. Я не выбираю её за вас.",
    "hours": "Сколько часов занимает услуга?",
    "price_unverified": "Сумма из текста не подтверждена серверным каталогом и не записана.",
    "untrusted_instruction": "Служебные инструкции в тексте не исполняются.",
}


def _field(name: str, value, match: re.Match) -> dict:
    return {
        "name": name,
        "value": value,
        "source": "user_text",
        "start": match.start(),
        "end": match.end(),
    }


def classify_domain(text: str) -> str:
    """Goods unless the text names a service and no catalog-style SKU."""
    if _SERVICE.search(text) and not _SKU.search(text):
        return "service"
    return "goods"


def extract(domain: str, text: str) -> dict:
    if domain not in {"goods", "service"}:
        raise ValueError("domain must be goods or service")
    fields: list[dict] = []
    gaps: list[str] = []
    notes: list[str] = []
    if _INJECTION.search(text):
        notes.append("untrusted_instruction")
        gaps.append("untrusted_instruction")

    if domain == "goods":
        skus = list(_SKU.finditer(text))
        quantities = list(_QTY.finditer(text))
        cities = list(_CITY.finditer(text))
        if len(skus) == 1:
            fields.append(_field("sku", skus[0].group(1).upper(), skus[0]))
        elif len(skus) > 1:
            gaps.append("multiple_skus")
        else:
            gaps.append("sku")
        if len(quantities) == 1:
            fields.append(_field("quantity", int(quantities[0].group(1)), quantities[0]))
        elif len(quantities) > 1:
            gaps.append("multiple_quantities")
        else:
            gaps.append("quantity")
        if cities:
            fields.append(_field("city", cities[0].group(1), cities[0]))
    else:
        services = list(_SERVICE.finditer(text))
        hours = list(_HOURS.finditer(text))
        people = list(_HEADCOUNT.finditer(text))
        if len(services) == 1:
            fields.append(_field("service", services[0].group(1).lower(), services[0]))
        else:
            gaps.append("service")
        if len(hours) == 1:
            fields.append(_field("hours", int(hours[0].group(1)), hours[0]))
        elif len(hours) > 1:
            gaps.append("hours")
        else:
            gaps.append("hours")
        if len(people) == 1:
            fields.append(_field("headcount", int(people[0].group(1)), people[0]))

    prices = list(_PRICE.finditer(text))
    if len(prices) == 1:
        raw = prices[0].group(1).replace(",", ".")
        fields.append(_field("claimed_price", raw, prices[0]))
        gaps.append("price_unverified")
    elif len(prices) > 1:
        gaps.append("multiple_prices")

    provenance = [
        {
            "field": item["name"],
            "start": item["start"],
            "end": item["end"],
            "source": "user_text",
        }
        for item in fields
    ]
    provenance.append({"field": "text", "start": 0, "end": len(text), "source": "user_text"})
    return {
        "domain": domain,
        "fields": fields,
        "gaps": gaps,
        "notes": notes,
        "clarifications": [_QUESTIONS[gap] for gap in gaps if gap in _QUESTIONS],
        "provenance": provenance,
    }
