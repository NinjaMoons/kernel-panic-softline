"""Read license lifecycle only from explicit Softline offer evidence."""

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal


@dataclass(frozen=True)
class LicenseEvidence:
    kind: Literal["new", "renewal", "unknown", "conflict"]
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
