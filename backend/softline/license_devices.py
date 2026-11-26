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


def requires_device_evidence(row: Mapping) -> bool:
    attrs = row.get("attrs") or {}
    title = str(row.get("name") or "").casefold()
    return bool(_PACKAGE.search(title) or any(
        _FIELD.fullmatch(str(key).casefold().strip()) or _NODE_FIELD.fullmatch(str(key).casefold().strip())
        for key in attrs
    ))
