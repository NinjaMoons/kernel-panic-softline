"""Match device licenses in the units stated by the source."""

import re
from collections.abc import Mapping


_DEVICE_UNIT = r"(?:устройств\w*|компьютер\w*|пк|devices?|computers?|pcs?)"
DEVICE_COUNT = re.compile(rf"\b([1-9]\d{{0,5}})\s+(?:(?:мобильн\w*|рабоч\w*)\s+)?{_DEVICE_UNIT}\b")
DEVICE_PURPOSE = re.compile(r"\b(?:для\s+дома|личн\w*\s+(?:цел\w*|использован\w*))\b")
_NON_EXACT = re.compile(r"\b(?:без|не|около|примерно|от|до|не менее|не более)\s+(?:(?:на|для)\s+)?$")
_RANGE = re.compile(r"\b\d+\s*[-–—]\s*\d+\s+(?:(?:мобильн\w*|рабоч\w*)\s+)?" + _DEVICE_UNIT)
_FIELD = re.compile(r"^(?:количеств\w*|к-во|число)\s+" + _DEVICE_UNIT + r"$")
_NODE_FIELD = re.compile(r"^(?:количеств\w*|к-во|число)\s+узлов$")
_TIER = re.compile(r"(?:от\s+([1-9]\d{0,5})\s+до\s+)?(?:до\s+)?([1-9]\d{0,5})")
_PACKAGE = re.compile(rf"\b(?:на|до)\s+([1-9]\d{{0,5}})\s+(?:пк\s*/\s*мобильн\w*\s+)?{_DEVICE_UNIT}\b")
_FIXED_PACKAGE = re.compile(rf"\bна\s+([1-9]\d{{0,5}})\s+(?:пк\s*/\s*мобильн\w*\s+)?{_DEVICE_UNIT}\b")
_LICENSE = re.compile(r"\b(?:лицензи\w*|подписк\w*|licen[cs]\w*|subscription)\b")
_PURCHASE_UNIT_FIELDS = frozenset({
    "единица измерения", "единица лицензирования", "единица цены", "единица продажи",
})
_PRICE_PARAM_FIELDS = frozenset({"цена", "стоимость", "цена за единицу"})
_PRICE_CURRENCIES = frozenset({
    "rub", "rur", "руб", "руб.", "рубль", "рубля", "рублей", "₽", "usd", "eur", "евро", "cny", "$", "€",
})
_MISSING_UNITS = frozenset({"", "-", "не указано", "нет данных"})
_WHOLE_UNITS = frozenset({"пакет", "комплект", "лицензия"})
_PER_ENTITY_TITLE = re.compile(rf"\bлицензи\w*\s+на\s+кажд\w*\s+(?:{_DEVICE_UNIT}|пользовател\w*)\b")
_PRICE_TERM = r"(?:цена|стоимость)\s+(?:за|на)"
_TITLE_PRICE_TERM = re.compile(rf"\b{_PRICE_TERM}\b")
_ONE_WHOLE_TITLE_UNIT = re.compile(
    rf"{_PRICE_TERM}\s+(?:1\s+(?:пакет|комплект|лицензию)"
    r"|один\s+(?:пакет|комплект)|одну\s+лицензию)\.?"
)
_TITLE_SEPARATORS = re.compile(r"[(),;|\[\]]|\s+[-–—]\s+")


def requested_devices(text: str) -> tuple[int | None, bool]:
    mentions = list(DEVICE_COUNT.finditer(text))
    counts = {int(mention[1]) for mention in mentions}
    if _RANGE.search(text) or len(counts) > 1 or any(_NON_EXACT.search(text, 0, m.start()) for m in mentions):
        return None, True
    return next(iter(counts), None), False


def _bounds(row: Mapping) -> set[tuple[int, int]]:
    attrs = row.get("attrs") or {}
    bounds = set()
    if isinstance(attrs, Mapping):
        for field, value in attrs.items():
            if _FIELD.fullmatch(str(field).casefold().strip()):
                if match := _TIER.fullmatch(str(value).strip().casefold()):
                    cap = int(match[2])
                    bounds.add((int(match[1]) if match[1] else 1, cap))
    title = str(row.get("name") or "").casefold()
    if bounds:
        title_caps = {int(match[1]) for match in _PACKAGE.finditer(title)}
        if title_caps and title_caps != {cap for _, cap in bounds}:
            return set()
    elif _LICENSE.search(title):
        bounds.update((1, int(match[1])) for match in _PACKAGE.finditer(title))
    return bounds


def supports_devices(row: Mapping, count: int, *, private_buyer=False) -> bool:
    if row.get("available") is False:
        return False
    if private_buyer and (row.get("attrs") or {}).get("Конечный пользователь") != "Физлицо":
        return False
    limits = _bounds(row)
    return len(limits) == 1 and all(lower <= count <= upper for lower, upper in limits)


def fixed_package_size(row: Mapping) -> int | None:
    title = str(row.get("name") or "").casefold()
    if not _LICENSE.search(title):
        return None
    sizes = {int(match[1]) for match in _FIXED_PACKAGE.finditer(title)}
    return next(iter(sizes)) if len(sizes) == 1 else None


def _unit_text(value: str) -> str:
    return " ".join(value.casefold().replace("ё", "е").split())


def confirms_fixed_purchase_unit(row: Mapping, devices: int) -> bool:
    """Confirm one whole purchase unit for a fixed marketed device count."""
    if type(devices) is not int or devices < 1 or fixed_package_size(row) != devices:
        return False
    title = _unit_text(str(row.get("name") or ""))
    package_caps = {int(match[1]) for match in _PACKAGE.finditer(title)}
    if (
        package_caps != {devices} or _RANGE.search(title) or _PER_ENTITY_TITLE.search(title)
        or not supports_devices(row, devices)
        or any(_NON_EXACT.search(title, 0, match.start()) for match in _FIXED_PACKAGE.finditer(title))
    ):
        return False

    units = set()
    for container, fields, ignored in (
        (row.get("attrs"), _PURCHASE_UNIT_FIELDS, frozenset()),
        (row.get("param_units"), _PRICE_PARAM_FIELDS | _PURCHASE_UNIT_FIELDS, _PRICE_CURRENCIES),
    ):
        if not isinstance(container, Mapping):
            continue
        for field, declaration in container.items():
            if not isinstance(field, str) or _unit_text(field) not in fields or declaration is None:
                continue
            values = declaration if isinstance(declaration, (tuple, list)) else (declaration,)
            if any(not isinstance(value, str) for value in values):
                return False
            units.update({_unit_text(value) for value in values} - ignored - _MISSING_UNITS)
    if units - _WHOLE_UNITS:
        return False

    price_clauses = [
        clause.strip() for clause in _TITLE_SEPARATORS.split(title) if _TITLE_PRICE_TERM.search(clause)
    ]
    if any(not _ONE_WHOLE_TITLE_UNIT.fullmatch(clause) for clause in price_clauses):
        return False
    return bool(units or price_clauses)


def requires_device_evidence(row: Mapping) -> bool:
    attrs = row.get("attrs") or {}
    title = str(row.get("name") or "").casefold()
    return bool(_PACKAGE.search(title) or any(
        _FIELD.fullmatch(str(key).casefold().strip()) or _NODE_FIELD.fullmatch(str(key).casefold().strip())
        for key in attrs
    ))
