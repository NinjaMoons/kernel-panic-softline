"""Next step for an explicit quote request on the card the buyer already selected.

The ordinary rules chat treats «Составьте КП» as a catalog-fact question. When the
card has no extra characteristics, the buyer hears that, even though the quote
form is already available. This module only rewrites that answer from the
current result. It does not open, price or store a quote, and it does not
change a verdict.

The shared router is intentionally not modified. On the rules branch,
immediately after ``apply_decision(...)``, call::

    describe_selected_quote(result, body.message, selected, quote_enabled)
"""

import re

from backend.intent import fold

from .references import SKU_REFERENCE


_NEGATION = re.compile(r"\b(?:не|нет|без|ни)\b")
_EXISTING = re.compile(
    r"которое\s+(?:вы\s+)?(?:прислал\w*|отправил\w*|выслал\w*|состав\w*)|"
    r"\bуже\b|"
    r"\b(?:где|когда|сколько|какой|какое|какая|каков\w*|есть\s+ли)\b|"
    r"\b(?:готово\w+|прежн\w+|прошл\w+|существующ\w+|мое|мой|наше|ваш\w*)\s+(?:кп|коммерческ)"
)
_QUOTE_WORDS = frozenset({"кп", "коммерческое", "предложение"})
_FILLERS = frozenset({
    "пожалуйста", "прошу", "можно", "мне", "нам", "нужно", "надо", "хочу",
    "новое", "новый", "новую", "нового", "новом", "черновик",
    "на", "по", "для",
    "эту", "этот", "это", "этой", "этого", "этом",
    "выбранную", "выбранный", "выбранное", "выбранной", "выбранного",
    "программу", "программа", "программы",
    "лицензию", "лицензия", "лицензии",
    "модуль", "модуля",
    "товар", "товара",
    "позицию", "позиция", "позиции",
    "вариант", "варианта",
    "карточку", "карточка", "карточки",
})
_CUES = ("состав", "подготов", "оформ", "пришл", "присла", "сдела", "сформир", "вышл", "высла",
         "можно", "прошу", "нужно", "надо", "хочу")
_LABELS = {
    "platform": "операционная система",
    "seats": "число пользователей",
    "devices": "число устройств",
    "term_months": "срок в месяцах",
    "license_kind": "тип лицензии",
    "other": "другое условие",
}


def describe_selected_quote(result, message, selected, quote_enabled):
    """Return ``result`` unchanged, or the same object with quote guidance in the answer."""
    if quote_enabled is not True or not isinstance(result, dict) or not _explicit(message, selected):
        return result
    state = result.get("state")
    offers = result.get("offers")
    if (not isinstance(state, dict) or state.get("selected_offer_id") != selected
            or not isinstance(offers, list)):
        return result
    matched = [offer for offer in offers if isinstance(offer, dict) and offer.get("offer_id") == selected]
    if len(matched) != 1:
        return result
    result["answer"] = _guidance(result, matched[0], selected)
    return result


def _explicit(message, selected):
    if not isinstance(message, str) or not isinstance(selected, str) or not selected:
        return False
    text = fold(message)
    if _NEGATION.search(text) or _EXISTING.search(text) or _foreign(text, selected):
        return False
    for match in SKU_REFERENCE.finditer(text):
        text = text.replace(match.group(0), " ", 1)
    tokens = re.sub(r"[^a-zа-я0-9]+", " ", text).split()
    if not tokens:
        return False
    has_quote = "кп" in tokens or {"коммерческое", "предложение"} <= set(tokens)
    has_cue = False
    for token in tokens:
        if token in _QUOTE_WORDS or token in _FILLERS:
            if token in {"можно", "прошу", "нужно", "надо", "хочу"}:
                has_cue = True
            continue
        if any(token.startswith(stem) for stem in _CUES):
            has_cue = True
            continue
        return False
    return has_quote and has_cue


def _foreign(text, selected):
    codes = [match.group(1).rstrip(".").casefold() for match in SKU_REFERENCE.finditer(text)]
    return len(codes) > 1 or any(code != selected.casefold() for code in codes)


def _guidance(result, offer, selected):
    name = offer.get("name")
    title = name.strip() if isinstance(name, str) and name.strip() and "\n" not in name and "\r" not in name else selected
    parts = [
        f"{title}.",
        "Коммерческое предложение ещё не создано.",
        "Следующий шаг: проверьте количество, показанные ограничения и подтвердите состав в форме предпросмотра.",
    ]
    if limits := _limits(result, selected):
        parts.append("Показанные ограничения: " + "; ".join(limits) + ".")
    if offer.get("available") is False:
        parts.append("В выгрузке позиция отмечена как недоступная.")
    if not _shown_price(offer):
        parts.append("Цены в карточке нет. Запросите цену.")
    if source := _source_line(result, selected):
        parts.append(source)
    return " ".join(parts)


def _limits(result, selected):
    assessment = result.get("assessment")
    if not isinstance(assessment, dict):
        return []
    ref = assessment.get("ref")
    if isinstance(ref, str) and ref not in {selected, "catalog:" + selected}:
        return []
    lines = []
    for condition in assessment.get("conditions") or []:
        if not isinstance(condition, dict):
            continue
        label = _LABELS.get(condition.get("key"))
        status = condition.get("status")
        if label and status == "contradicted":
            lines.append(f"{label} — противоречит условию")
        elif label and status == "unknown":
            lines.append(f"{label} — не подтверждено")
    return lines


def _shown_price(offer):
    price = offer.get("price")
    currency = offer.get("currency")
    if isinstance(price, bool) or not isinstance(price, (int, float, str)):
        return False
    if not isinstance(currency, str) or not currency.strip():
        return False
    try:
        return float(str(price).replace(" ", "").replace(",", ".")) > 0
    except ValueError:
        return False


def _source_line(result, selected):
    sources = result.get("sources")
    if not isinstance(sources, list):
        return None
    for source in sources:
        if not isinstance(source, dict) or source.get("offer_id") != selected:
            continue
        url, revision = source.get("url"), source.get("revision")
        if (isinstance(url, str) and url.startswith("https://") and not any(ch.isspace() for ch in url)
                and isinstance(revision, str) and revision.strip() and "\n" not in revision):
            return f"Источник карточки: {url}. Ревизия {revision.strip()}."
    return None
