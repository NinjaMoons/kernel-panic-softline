"""Next step for an explicit quote request on the one card the buyer selected.

The ordinary rules chat treats a quote request as a catalog-fact question. When
the card has no extra characteristics, the buyer hears that, even though the
quote form is already available. A request is a cue plus a quote noun aimed at
that one current card, including a polite question. Past or expired documents,
negation, another article, alternatives, ambiguous terms and financial promises
stay on the original answer.

Prices use the catalog quote parser. This module does not open, price or store
a quote, and it does not change a verdict, an assessment status or a source.

The shared router is intentionally not modified. On the rules branch,
immediately after ``apply_decision(...)``, call::

    describe_selected_quote(result, body.message, selected, quote_enabled)
"""

import re
from decimal import Decimal

from backend.intent import fold

from .quote import CURRENCY, PRICE
from .references import SKU_REFERENCE


_NEGATION = re.compile(r"\b(?:не|нет|без|ни)\b")
_PAST = re.compile(
    r"\b(?:уже|прежн\w*|прошл\w*|старо\w*|истек\w*|просроч\w*|ранее)\b|"
    r"которое\s+(?:вы\s+)?(?:прислал\w*|отправил\w*|выслал\w*|состав\w*|действу\w*)|"
    r"\b(?:где|когда|сколько)\b|\bесть\s+ли\b"
)
_ALTERNATIVE = re.compile(r"\b(?:или|либо)\b")
_AMBIGUOUS = re.compile(
    r"\b(?:какой|какая|какое|какие|каков\w*|любой|любая|любое|примерно|около|"
    r"некий|некая|некое|какой-нибудь|что-нибудь)\b"
)
_PROMISE = re.compile(
    r"\b(?:скидк\w*|бесплатн\w*|гарантир\w*|фиксирован\w*|подар\w*|дешевле|дороже|"
    r"бюджет\w*|руб(?:\.|л\w*)?|доллар\w*|евро|юан\w*|процент\w*)\b|\d+\s*%"
)
_QUOTE = re.compile(r"\bкп\b|коммерческ\w*\s+предложени\w*")
_DEICTIC = r"(?:эт(?:от|а|у|о|ой|ого|ом|и)|выбранн\w*|текущ\w*|указанн\w*|данн\w*)"
_PRODUCT = r"(?:программ\w*|лицензи\w*|модул\w*|товар\w*|продукт\w*|позици\w*|вариант\w*|карточк\w*)"
_SELECTED_REF = re.compile(rf"\b(?:на|по|для)\s+{_DEICTIC}\s+{_PRODUCT}\b")
_REQUEST = ("состав", "подготов", "оформ", "пришл", "присла", "сдела", "сформир", "вышл", "высла",
            "мож", "прошу", "нужно", "надо", "хочу", "хотим")
_GLUE = frozenset({
    "пожалуйста", "мне", "нам", "ли", "новое", "новый", "новую", "нового", "новом", "черновик",
    "на", "по", "для",
})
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
    cards = [offer for offer in offers if isinstance(offer, dict)]
    if len(cards) != 1 or cards[0].get("offer_id") != selected:
        return result
    result["answer"] = _guidance(result, cards[0], selected)
    return result


def _explicit(message, selected):
    """A request cue, a quote noun, and no competing product, aimed at one card."""
    if not isinstance(message, str) or not isinstance(selected, str) or not selected:
        return False
    text = fold(message)
    if (_NEGATION.search(text) or _PAST.search(text) or _ALTERNATIVE.search(text)
            or _AMBIGUOUS.search(text) or _PROMISE.search(text) or _foreign(text, selected)):
        return False
    if not _QUOTE.search(text):
        return False
    stripped = _SELECTED_REF.sub(" ", _QUOTE.sub(" ", text))
    for match in SKU_REFERENCE.finditer(stripped):
        if match.group(1).rstrip(".").casefold() == selected.casefold():
            stripped = stripped.replace(match.group(0), " ", 1)
    tokens = re.sub(r"[^a-zа-я0-9]+", " ", stripped).split()
    if not any(token.startswith(_REQUEST) for token in tokens):
        return False
    return all(token.startswith(_REQUEST) or token in _GLUE for token in tokens)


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
    """Same catalog amount and currency gate as a quote line, without a new total."""
    reported = str(offer.get("price") or "")
    amount = Decimal(reported) if PRICE.fullmatch(reported) else None
    amount = amount if amount and amount > 0 else None
    currency = CURRENCY.get(str(offer.get("currency") or "").strip().upper())
    return amount is not None and currency is not None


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
