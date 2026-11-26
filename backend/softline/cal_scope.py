"""Recognize explicit client access license units without inferring capacity."""

import re
from collections.abc import Mapping
from typing import Literal


CalScope = Literal["device", "user"]
_CAL_UNIT = (
    r"(?:cals?|client\s+access\s+licen[cs]es?|клиентск\w*\s+лицензи\w*(?:\s+доступа)?"
    r"|лицензи\w*\s+клиентского\s+доступа)"
)
_CAL = re.compile(rf"\b{_CAL_UNIT}\b")
_USER = r"(?:users?|пользовател\w*|сотрудник\w*)"
_DEVICE = r"(?:devices?|пк|устройств\w*|компьютер\w*)"
_ENTITY = rf"(?:{_USER}|{_DEVICE})"
_ENTITY_PREFIX = r"(?:(?:на|для|for|per)\s+)?(?:(?:[1-9]\d{0,5}|одн\w*|кажд\w*|one)\s+)?"
_TYPED = re.compile(
    rf"\b(?:(?P<before>{_ENTITY})(?:\s+|-)\s*{_CAL_UNIT}"
    rf"|{_CAL_UNIT}\s+(?:(?:нужн?\w*|требу\w*)\s+)?(?P<denied>(?:не|not)\s+)?"
    rf"{_ENTITY_PREFIX}(?P<after>{_ENTITY}))\b"
)
_TAIL = re.compile(
    rf"\s*(?:[,;]\s*(?:а\s+)?|\b(?:или|либо|а|и|or|and|vs\.?|versus)\s+)"
    rf"(?P<denied>(?:не|not|без|without)\s+)?{_ENTITY_PREFIX}(?P<entity>{_ENTITY})\b"
)
_SHORT = re.compile(
    rf"^(?P<denied>(?:не|not)\s+)?(?:(?:на|для|for|per)\s+)?"
    rf"(?:(?:одн\w*|one)\s+)?(?P<entity>{_ENTITY})\b"
)
_DENY_VERB = r"(?:нужн?\w*|надо|требу\w*|хоч\w*|планиру\w*|рассматрива\w*|need|want)"
_DENY_BEFORE = re.compile(
    rf"\b(?:не|без|not|no|without)(?:\s+{_DENY_VERB})?\s+(?:лицензи\w*\s+)?$"
)
_DENY_AFTER = re.compile(rf"\s*(?:[,—–-]\s*)?(?:не|not)\s+(?:{_DENY_VERB}|needed|required)\b")
_USER_TOKEN = re.compile(_USER)
_ROW_UNIT = re.compile(
    rf"(?:^|[,(;])\s*[1-9]\d{{0,5}}\s+(?P<entity>{_ENTITY})"
    rf"(?=\s*(?:$|[),;]|на\s+(?:[1-9]\d{{0,5}}\s+)?(?:год\w*|мес\w*|лет)\b))"
)
_UNIT_FIELDS = {"тип cal", "тип клиентской лицензии", "единица лицензирования"}


def _normalize(value: str) -> str:
    return " ".join(value.casefold().replace("ё", "е").split())


def _scope(entity: str) -> CalScope:
    return "user" if _USER_TOKEN.fullmatch(entity) else "device"


def _denied(text: str, start: int, end: int) -> bool:
    return bool(_DENY_BEFORE.search(text, 0, start) or _DENY_AFTER.match(text, end))


def _tail_scopes(text: str, offset: int, positive: set[CalScope], excluded: set[CalScope]) -> int:
    while match := _TAIL.match(text, offset):
        (excluded if match["denied"] else positive).add(_scope(match["entity"]))
        offset = match.end()
    return offset


def requested_cal_scope(text: str, *, follow_up: bool = False) -> CalScope | Literal["ambiguous"] | None:
    """Resolve stated User/Device CAL intent; scope-only replies need prior CAL context."""
    text = _normalize(text).strip(" .?!")
    typed = list(_TYPED.finditer(text))
    markers = list(_CAL.finditer(text))
    if any(
        _denied(text, marker.start(), marker.end())
        and not any(match.start() <= marker.start() < match.end() for match in typed)
        for marker in markers
    ):
        return None
    positive: set[CalScope] = set()
    excluded: set[CalScope] = set()
    stated_exclusion = any(match["denied"] for match in typed)
    for match in typed:
        denied = match["denied"] or _denied(text, match.start(), match.end())
        (excluded if denied else positive).add(_scope(match["before"] or match["after"]))
        _tail_scopes(text, match.end(), positive, excluded)
    if not markers and follow_up and (short := _SHORT.match(text)):
        stated_exclusion = bool(short["denied"])
        (excluded if stated_exclusion else positive).add(_scope(short["entity"]))
        if _tail_scopes(text, short.end(), positive, excluded) != len(text):
            return None
    if len(positive) > 1 or positive & excluded or (stated_exclusion and not positive):
        return "ambiguous"
    return next(iter(positive), None)


def catalog_cal_scope(row: Mapping) -> CalScope | None:
    """Read an explicit CAL unit from the title or approved catalog attributes."""
    name = row.get("name")
    title = _normalize(name) if isinstance(name, str) else ""
    markers = list(_CAL.finditer(title))
    if not markers or any(_denied(title, marker.start(), marker.end()) for marker in markers):
        return None
    title_scope = requested_cal_scope(title)
    if title_scope == "ambiguous":
        return None
    if title_scope is None and any(_denied(title, match.start(), match.end()) for match in _TYPED.finditer(title)):
        return None
    evidence = {title_scope} if title_scope else set()
    evidence.update(_scope(match["entity"]) for match in _ROW_UNIT.finditer(title))
    attrs = row.get("attrs")
    if isinstance(attrs, Mapping):
        for field, value in attrs.items():
            label = _normalize(field) if isinstance(field, str) else ""
            if label not in _UNIT_FIELDS and label != "тип лицензии":
                continue
            values = value if isinstance(value, (list, tuple)) else (value,)
            for item in values:
                if not isinstance(item, str):
                    continue
                scope = requested_cal_scope(item, follow_up=label in _UNIT_FIELDS)
                if scope == "ambiguous":
                    return None
                if scope:
                    evidence.add(scope)
    return next(iter(evidence)) if len(evidence) == 1 else None
