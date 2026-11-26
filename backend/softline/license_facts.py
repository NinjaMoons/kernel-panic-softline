"""Read explicit lifecycle intent and license evidence from approved catalog fields."""

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal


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
