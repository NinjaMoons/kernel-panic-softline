"""Read explicit lifecycle intent and license evidence from approved catalog fields."""

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal

from .references import SKU_REFERENCE
from .scientific import Duration, requested_license_duration


@dataclass(frozen=True)
class LicenseEvidence:
    kind: Literal["new", "renewal", "unknown", "conflict"]
    locator: str | None = None
    value: str | None = None


@dataclass(frozen=True)
class LifecycleIntent:
    denied_renewal: bool = False
    denied_new: bool = False
    comparison: bool = False
    expiry: Literal["expired", "active", "conflict"] | None = None


@dataclass(frozen=True)
class RenewalExpiryEvidence:
    kind: Literal["expired", "active", "unknown"]
    locator: str | None = None
    value: str | None = None


@dataclass(frozen=True)
class PurchaseTerm:
    duration: Duration | None
    lookup_text: str
    ambiguous: bool = False


_ATTR_KEY = "Тип лицензии"
_ATTR_LOCATOR = "attrs.Тип лицензии"
_EXPLICIT_NEW_TYPES = ("новая лицензия", "new license")
_ATTRIBUTE_TYPES = {
    "полная версия": "new",
    "full": "new",
    **dict.fromkeys(_EXPLICIT_NEW_TYPES, "new"),
    "продление": "renewal",
    "продление лицензии": "renewal",
    "renewal": "renewal",
    "модуль": "other",
    "миграция": "other",
    "дополнительная лицензия": "other",
    "перекрестное обновление": "other",
    "upgrade": "other",
    "add-on": "other",
}
_TITLE_TYPES = {
    "new": re.compile(
        r"\b(?:(?:новая|первая|первичная)\s+лицензия|(?:new|initial)\s+licen[cs]e)\b", re.IGNORECASE,
    ),
    "renewal": re.compile(
        r"\b(?:продление\s+(?:(?:действующей|просроченной)\s+)?(?:лицензии|подписки)"
        r"|лицензи(?:я|и|ю)\s+(?:(?:для|на)\s+)?продлени(?:я|е)"
        r"|продление\s+(?:expired\s+)?на\s+\d+\s*(?:год(?:а|ов)?|лет|месяц(?:а|ев)?|мес)"
        r"|(?:licen[cs]e|subscription)\s+renewal|renewal\s+(?:licen[cs]e|subscription)"
        r"|обновление\s+renewal)\b",
        re.IGNORECASE,
    ),
    "other": re.compile(
        r"\b(?:upgrade|cross[ -]?grade|step[ -]?up|add[ -]?on"
        r"|additional\s+(?:seat|user)s?|дополнительная\s+лицензия|дополнительный\s+модуль"
        r"|дополнительн(?:ый|ого|ые|ых)\s+(?:пользовател(?:ь|я|ей|и)|IP[ -]адрес(?:а|ов)?)"
        r"|расширение\s+к\s+(?:платформе|лицензии)"
        r"|продление\s+(?:техподдержки|технической\s+поддержки)"
        r"|(?:technical\s+support|maintenance)\s+renewal)\b",
        re.IGNORECASE,
    ),
}
_LICENSE_CONTEXT = re.compile(r"\b(?:лицензи\w+|licen[cs]es?|subscriptions?|подписк\w+)\b", re.IGNORECASE)
_NEGATED = re.compile(
    r"\b(?:без|не(?:\s+(?:требуется|включает))?|without(?:\s+an?)?|not(?:\s+an?)?|no)\s+$",
    re.IGNORECASE,
)

_LICENSE_NOUN = r"(?:лицензи\w*|подписк\w*)"
_TERM_COUNT = r"(?:\d{1,3}|один|одна|два|две|три|четыре|пять)"
_TERM_UNIT = r"(?:год(?:а|ов)?|лет|мес(?:яц(?:а|ев)?)?)"
_TERM_RANGE = rf"{_TERM_COUNT}(?:\s*[-–—]\s*|\s+(?:до|или|либо)\s+)"
_TERM_VALUE = rf"(?:(?:{_TERM_RANGE})?{_TERM_COUNT}\s+{_TERM_UNIT}|полгода|год|месяц|бессрочно)"
_TERM_ESTIMATE = r"(?:от|до|около|примерно|(?:не\s+)?(?:более|менее|меньше|больше))(?:\s+чем)?"
_PURCHASE_TERM = re.compile(
    rf"\b(?:(?:сроком\s+)?на(?:\s+срок)?\s+|сроком\s+)"
    rf"(?:(?P<approx>{_TERM_ESTIMATE})\s+)?(?P<value>{_TERM_VALUE})\b"
    rf"|\b(?P<unbounded>{_TERM_ESTIMATE}\s+{_TERM_VALUE})\b"
    rf"|\b(?P<adjective>(?:бессрочн|годов|месячн|полугодов)(?:ая|ую|ой))\b"
    rf"(?=\s+{_LICENSE_NOUN}\b)|\b(?P<perpetual>бессрочно)\b",
    re.IGNORECASE,
)
_TERM_CLAUSE_BOUNDARY = re.compile(r"[!?;\n]|(?<!мес)\.(?=\s|$)", re.IGNORECASE)
_TERM_NEGATION = re.compile(r"\b(?:не|без)(?:\s+(?:нуж\w*|хочу|надо))?\s*$", re.IGNORECASE)
_TERM_APPROX_PREFIX = re.compile(rf"\b{_TERM_ESTIMATE}\s+$", re.IGNORECASE)
_TERM_ALTERNATIVE = re.compile(
    rf"\s*(?:(?:или|либо|до|и)\s+|[-–—]\s*)(?:на\s+)?{_TERM_VALUE}\b", re.IGNORECASE,
)
_TERM_DENIED_SUFFIX = re.compile(r"\s*,?\s*не\s+(?:нуж\w*|подход\w*|рассматрива\w*)\b", re.IGNORECASE)
_TERM_BUYING = re.compile(
    r"\b(?:нуж(?:ен|на|но|ны)|надо|требу\w*|хоч\w*|ищу|подбер\w*|подбир\w*|подобр\w*|"
    r"предлож\w*|куп(?:ить|лю|им|ите)|приобрес\w*|оформ(?:ить|лю|им|ите)|закаж\w*|продлит\w*|продлени\w*|"
    r"цен\w*|стоимост\w*|стоит\w*|(?:можно|хочу)\s+(?:ли\s+)?взять)\b",
    re.IGNORECASE,
)
_TERM_DENIED_BUYING = re.compile(
    r"\bне\s+(?:нуж\w*|надо|хоч\w*|буду|покупа\w*|подбира\w*)\b", re.IGNORECASE,
)
_TERM_EXISTING = re.compile(r"\bу\s+(?:меня|нас)\s+(?:(?:уже|еще)\s+)?(?:есть\s+)?", re.IGNORECASE)
_TERM_SUBJECT = re.compile(rf"\b{_LICENSE_NOUN}\b", re.IGNORECASE)
_TERM_NAMED_PRODUCT = re.compile(r"\b[a-z][a-z0-9.-]+\s+(?:[a-z][a-z0-9.-]+|\d{1,2})\b", re.IGNORECASE)
_TERM_FACT_QUESTION = re.compile(
    r"\b(?:како(?:й|в|ва|во)\s+(?:указанн\w*\s+)?(?:срок|период|длительность)|"
    r"на\s+какой\s+срок|сколько\s+(?:времени\s+)?(?:действ\w*|остал\w*)|"
    r"действует|истекает|истекл?а?|заканчивается|дат\w*\s+(?:окончан\w*|истечен\w*))\b",
    re.IGNORECASE,
)
_TERM_OTHER_SUBJECT = re.compile(
    r"\b(?:демо\w*|пробн\w*|гаранти\w*|техподдерж\w*|поддержк\w*|"
    r"обновлен\w*|акци\w*|скидк\w*|достав\w*|поставк\w*|рассрочк\w*|оплат\w*)\b",
    re.IGNORECASE,
)
_TERM_OTHER_SUFFIX = re.compile(
    r"\s+(?:назад|(?:гаранти|техподдерж|поддержк|обновлен|достав|поставк|рассрочк)\w*)\b",
    re.IGNORECASE,
)
_TERM_REPLY_PREFIX = re.compile(
    rf"^(?:(?:а\s+)?(?:теперь|тогда|точнее|уточню|лучше)\b[\s,:]+)?"
    rf"(?:(?:нужна|нужен|нужно|хочу|возьму)\s+{_LICENSE_NOUN}\s+)?"
)
_RENEWAL_VERB = r"\b(?:продлени\w*|продлит(?:ь|е)|продлева\w*)\b"
_RENEWAL_MENTION = (
    _RENEWAL_VERB + r"(?!\s+(?:техподдерж\w*|техническ\w*\s+поддерж\w*))"
    + rf"(?:\s+(?:(?:действующ\w*|текущ\w*|существующ\w*|просроченн\w*)(?:\s+{_LICENSE_NOUN})?"
      rf"|{_LICENSE_NOUN}))?"
)
_NEW_MENTION = (
    r"\b(?:(?:нов\w*|первичн\w*|перв(?:ая|ую|ой))\s+(?:базов\w*\s+)?лицензи\w*"
    r"|(?:первичн\w*|перв(?:ая|ую|ой))\s+(?:покупк\w*|приобретен\w*)"
    r"|впервые|в первый раз|купить\s+(?:заново|с\s+нуля))\b"
)


def _denial(mention: str) -> re.Pattern:
    intent_verbs = r"(?:нужн\w*|надо|хоч\w*|требу\w*|планиру\w*|буду|рассматрива\w*)"
    return re.compile(
        rf"\b(?:не|без)\s+(?:{intent_verbs}\s+)?{mention}"
        rf"|{mention}\s*(?:[,—–-]\s*)?не\s+{intent_verbs}\b"
    )


_DENIED_RENEWAL = _denial(_RENEWAL_MENTION)
_DENIED_NEW = _denial(_NEW_MENTION)
_RENEWAL_REQUEST = re.compile(_RENEWAL_MENTION)
_NEW_REQUEST = re.compile(_NEW_MENTION)
_COMPARE = re.compile(r"\b(?:или|либо|сравн\w*|разниц\w*|отлича\w*)\b")
_PRODUCT_WORD = r"[a-z][a-z0-9-]*"
_NEW_PRODUCT_ALTERNATIVE = re.compile(
    rf"\bнов(?:ый|ая|ое|ую)(?:\s+{_PRODUCT_WORD}){{1,4}}\s+(?:или|либо)\b"
)

_NAMED_LICENSE = rf"{_LICENSE_NOUN}(?:\s+{_PRODUCT_WORD}){{0,4}}"
_EXPIRY_SUBJECT = rf"(?:{_NAMED_LICENSE}|она|он|срок(?:\s+действия)?(?:\s+{_LICENSE_NOUN})?)"
_EXPIRED_PREDICATE = r"(?:просрочен[аоы]?|истек(?:ла|ло|ли)?|закончился|закончилась)"
_EXPIRY_STATEMENT = re.compile(
    rf"\b{_EXPIRY_SUBJECT}\s+(?:(?:уже|еще|пока)\s+)?"
    rf"(?:(?P<negated>не)\s+)?(?P<expired>{_EXPIRED_PREDICATE})\b"
)
_SHORT_EXPIRY = re.compile(
    rf"(?:(?:уже|еще|пока)\s+)?(?:(?P<negated>не)\s+)?(?P<expired>{_EXPIRED_PREDICATE})"
)
_ACTIVE_STATEMENT = re.compile(rf"\b{_EXPIRY_SUBJECT}\s+(?:еще|пока)\s+действу(?:ет|ют)\b")
_UNCERTAIN_EXPIRY = re.compile(
    r"\b(?:если|возможно|вероятно|не\s+зна\w*|может\s+быть|проверь\w*|проверить|уточнить|когда|ли)\b"
)

_ROW_EXPIRED = re.compile(
    rf"\bпродлени\w*\s+(?:просроченн\w*\s+{_LICENSE_NOUN}|expired)\b"
    r"|\brenewal\s+(?:for\s+)?expired\s+(?:licen[cs]es?|subscriptions?)\b"
    r"|(?<!non-)(?<!not )\bexpired\s+(?:licen[cs]e|subscription)\s+renewal\b"
)
_ROW_ACTIVE = re.compile(
    rf"\bпродлени\w*\s+(?:действующ\w*|активн\w*|непросроченн\w*|не\s+просроченн\w*)\s+{_LICENSE_NOUN}\b"
    r"|\brenewal\s+(?:for\s+)?(?:active|unexpired|not\s+expired)\s+(?:licen[cs]es?|subscriptions?)\b"
    r"|\b(?:active|unexpired|not\s+expired)\s+(?:licen[cs]e|subscription)\s+renewal\b"
)
_ROW_STATUS = {
    **dict.fromkeys(("просрочена", "просрочен", "истекла", "истек", "expired"), "expired"),
    **dict.fromkeys(
        ("действующая", "действующая подписка", "действует", "активна", "не просрочена",
         "не просрочен", "active", "unexpired", "not expired"),
        "active",
    ),
}


def _fold(text: str) -> str:
    return " ".join(text.casefold().replace("ё", "е").split())


def purchase_term(text: str) -> PurchaseTerm:
    """Extract an attributable acquisition term and leave all other query text intact."""
    choices = []
    start = 0
    for clause in _TERM_CLAUSE_BOUNDARY.split(text):
        for match in _PURCHASE_TERM.finditer(clause):
            before, after = clause[:match.start()], clause[match.end():]
            if not _TERM_BUYING.search(clause) or _TERM_FACT_QUESTION.search(clause):
                continue
            if not (_TERM_SUBJECT.search(clause) or SKU_REFERENCE.search(_fold(clause))
                    or _TERM_NAMED_PRODUCT.search(before)):
                continue
            if (existing := _TERM_EXISTING.search(before)) and not _TERM_BUYING.search(before, existing.end()):
                continue
            license_end = max((m.end() for m in _TERM_SUBJECT.finditer(before)), default=0)
            other_end = max((m.end() for m in _TERM_OTHER_SUBJECT.finditer(before)), default=0)
            if other_end > license_end or _TERM_OTHER_SUFFIX.match(after):
                continue
            if (match["approx"] or match["unbounded"] or _TERM_NEGATION.search(before)
                    or _TERM_APPROX_PREFIX.search(before) or _TERM_ALTERNATIVE.match(after)
                    or _TERM_DENIED_BUYING.search(before) or _TERM_DENIED_SUFFIX.match(after)):
                return PurchaseTerm(None, text, ambiguous=True)
            value = match["value"] or match["adjective"] or match["perpetual"]
            duration = requested_license_duration(value)
            if duration is None:
                return PurchaseTerm(None, text, ambiguous=True)
            end = start + match.end()
            if _fold(value).endswith(" мес") and re.match(r"\.\s+\w", text[end:]):
                end += 1
            choices.append((duration, start + match.start(), end))
        start += len(clause) + 1
    if not choices:
        return PurchaseTerm(None, text)
    if len(choices) > 1:
        return PurchaseTerm(None, text, ambiguous=True)
    duration, first, last = choices[0]
    before, after = text[:first].rstrip(), text[last:].lstrip()
    if before.endswith(",") and after[:1] in {",", ".", "!", "?", ";"}:
        before = before[:-1].rstrip()
    separator = " " if before and after and after[0] not in ".,!?:;" else ""
    return PurchaseTerm(duration, before + separator + after)


def purchase_term_reply(text: str) -> str | None:
    """Accept a complete relative term clause and leave other user intents alone."""
    clause = _TERM_REPLY_PREFIX.sub("", _fold(text).rstrip(" .!?"), count=1)
    if re.fullmatch(_TERM_VALUE, clause):
        return "на " + clause
    if not (match := _PURCHASE_TERM.match(clause)):
        return None
    tail = clause[match.end():]
    if not tail or _TERM_ALTERNATIVE.fullmatch(tail):
        return clause
    if match["adjective"] and _TERM_SUBJECT.fullmatch(tail.strip()):
        return clause
    return None


def _requested_expiry(text: str) -> Literal["expired", "active", "conflict"] | None:
    states = set()
    for clause in re.findall(r"[^.!?;]+[.!?;]?", text):
        if clause.endswith("?") or _UNCERTAIN_EXPIRY.search(clause):
            continue
        statement = clause.strip(" .!;")
        matches = list(_EXPIRY_STATEMENT.finditer(statement))
        if short := _SHORT_EXPIRY.fullmatch(statement):
            matches.append(short)
        states.update("active" if match["negated"] else "expired" for match in matches)
        if _ACTIVE_STATEMENT.search(statement):
            states.add("active")
    if len(states) > 1:
        return "conflict"
    return next(iter(states), None)


def lifecycle_intent(message: str) -> LifecycleIntent:
    """Read an explicit lifecycle denial, comparison or asserted expiry from a turn."""
    text = _fold(message)
    denied_renewal = _DENIED_RENEWAL.search(text) is not None
    denied_new = _DENIED_NEW.search(text) is not None
    positive = _DENIED_NEW.sub(" ", _DENIED_RENEWAL.sub(" ", text))
    comparison = bool(
        _COMPARE.search(positive)
        and _RENEWAL_REQUEST.search(positive)
        and (_NEW_REQUEST.search(positive) or _NEW_PRODUCT_ALTERNATIVE.search(positive))
    )
    return LifecycleIntent(denied_renewal, denied_new, comparison, _requested_expiry(text))


def renewal_expiry(row: Mapping) -> RenewalExpiryEvidence:
    """Use explicit expiry in a renewal's title, version or subscription status."""
    if license_lifecycle(row).kind != "renewal":
        return RenewalExpiryEvidence("unknown")
    attrs = row.get("attrs")
    attrs = attrs if isinstance(attrs, Mapping) else {}
    evidence = {}
    for locator, raw in (
        ("name", row.get("name")),
        ("attrs.Версия", attrs.get("Версия")),
        (_ATTR_LOCATOR, attrs.get(_ATTR_KEY)),
        ("attrs.Статус лицензии", attrs.get("Статус лицензии")),
        ("attrs.Статус подписки", attrs.get("Статус подписки")),
    ):
        if not isinstance(raw, str) or not raw.strip():
            continue
        text = _fold(raw)
        if locator.startswith("attrs.Статус") and (kind := _ROW_STATUS.get(text)):
            evidence.setdefault(kind, (locator, raw))
        if _ROW_EXPIRED.search(text):
            evidence.setdefault("expired", (locator, raw))
        if _ROW_ACTIVE.search(text):
            evidence.setdefault("active", (locator, raw))
    if len(evidence) == 1:
        kind, (locator, value) = next(iter(evidence.items()))
        return RenewalExpiryEvidence(kind, locator, value)
    return RenewalExpiryEvidence("unknown")


def license_lifecycle(row: Mapping) -> LicenseEvidence:
    attrs = row.get("attrs")
    raw = attrs.get(_ATTR_KEY) if isinstance(attrs, Mapping) else None
    attr_value = raw if isinstance(raw, str) and raw.strip() else None
    signals = {}
    tags = set()
    if attr_value:
        for part in attr_value.split(","):
            tag = " ".join(part.casefold().split()).replace("ё", "е")
            tags.add(tag)
            kind = _ATTRIBUTE_TYPES.get(tag)
            if kind:
                signals[kind] = (_ATTR_LOCATOR, attr_value)

    title = row.get("name")
    title = title if isinstance(title, str) else ""
    for kind, pattern in _TITLE_TYPES.items():
        for match in pattern.finditer(title):
            negation = _NEGATED.search(title, 0, match.start())
            if negation:
                if kind in signals:
                    signals.setdefault("other", ("name", title[negation.start():match.end()]))
                continue
            signals.setdefault(kind, ("name", match.group()))
            break

    if len(signals) > 1:
        sources = list(dict.fromkeys(signals.values()))
        return LicenseEvidence(
            "conflict",
            " | ".join(dict.fromkeys(locator for locator, _ in sources)),
            " | ".join(value for _, value in sources),
        )
    if "new" in signals:
        # The feed also labels hardware and variants "Full". Require license context for that label.
        kind = "new" if tags.intersection(_EXPLICIT_NEW_TYPES) or _LICENSE_CONTEXT.search(title) else "unknown"
        return LicenseEvidence(kind, *signals["new"])
    if "renewal" in signals:
        return LicenseEvidence("renewal", *signals["renewal"])
    if "other" in signals:
        return LicenseEvidence("unknown", *signals["other"])
    return LicenseEvidence("unknown", _ATTR_LOCATOR, attr_value) if attr_value else LicenseEvidence("unknown")
