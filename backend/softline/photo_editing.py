"""Verified editor families for still-photo discovery in the Softline feed."""

import re
from collections.abc import Mapping
from typing import Any


_EDITOR = re.compile(r"\b(?:фоторедактор\w*|редактор\w*\s+(?:фото|фотографи\w*|снимк\w*))\b")
_PHOTOS = re.compile(r"\b(?:фото|фотографи\w*|фотоснимк\w*|снимк\w*|снимок|портрет\w*)\b")
_OPERATION = re.compile(
    r"\b(?:редактир\w*|ретуш\w*|обрабатыв\w*|обработк\w*|цветокоррек\w*"
    r"|коррек\w*\s+цвет\w*|выравнива\w*\s+цвет\w*|убира\w*\s+дефект\w*)\b"
)
_NAMED = re.compile(r"\b(?:alivecolors|paintshop|photoshop|lightroom|photodirector|фотомастер|gimp|affinity)\b")
_NON_PHOTO = r"(?:видео\w*|монтаж\w*|сапр|cad|плагин\w*)"
_EXCLUDED_NON_PHOTO = re.compile(r"\bбез\s+" + _NON_PHOTO + r"(?:(?:\s*,\s*|\s+(?:и|или)\s+)" + _NON_PHOTO + r")*\b")
_EXTRA_SCOPE = re.compile(
    r"\b(?:одновременн\w*|конкурентн\w*|сетев\w*\s+лицензи\w*|плавающ\w*\s+лицензи\w*"
    r"|браузер\w*|офлайн|offline|android|подписк\w*|" + _NON_PHOTO +
    r"|(?:на|сроком)\s+(?:\d+\s+)?(?:месяц\w*|полгода|год\w*|лет))\b"
)
_NEGATED = re.compile(r"\b(?:без|не(?:\s+(?:нуж\w*|требу\w*|надо))?)\s+$")
_PERPETUAL = re.compile(r"\b(?:бессрочн\w*|без\s+подписк\w*)\b")
_NONCOMMERCIAL = re.compile(
    r"\b(?:для\s+дома|личн\w*\s+(?:цел\w*|использован\w*)|некоммерческ\w*|вуз\w*"
    r"|образовательн\w*|академическ\w*|госучрежден\w*|государственн\w*|физлиц\w*|бесплатн\w*)\b"
)
_TEAM_SIZE = re.compile(
    r"(?<![\w.,-])(\d{1,6})\s*(?:специалист\w*|дизайнер\w*|фотограф\w*|ретушер\w*"
    r"|сотрудник\w*|пользовател\w*|пк|компьютер\w*|рабоч\w*\s+мест\w*|лицензи\w*)\b"
)
_INEXACT = re.compile(r"\b(?:около|примерно|от|до|не\s+менее|не\s+более|не|без)\s+$")
_RANGE = re.compile(r"(?<!\w)\d+\s*[-–—]\s*\d")
_OS_TOKEN = (
    r"windows(?:\s+(?:server(?:\s+20\d{2})?|\d{1,2}))?"
    r"|(?:astra linux|linux|macos|ubuntu|android|ios)(?:\s+\d{1,2}(?:\.\d{1,2}){0,2})?"
)
_OS = re.compile(rf"\b(?:{_OS_TOKEN})\b")
_OS_CLAUSE = re.compile(rf"(?:\b(?:для|под|на|только|и|или|ос)\s+)*{_OS.pattern}")
_SIZE_CLAUSE = re.compile(
    r"(?:\b(?:около|примерно|не\s+менее|не\s+более|от|до|не|без)\s+)?" + _TEAM_SIZE.pattern
)
_FOLLOW_UP_FILLER = re.compile(r"\b(?:нужн\w*|пожалуйста|давайте|хоч\w*)\b")
_FOLLOW_UP_CONNECTOR = re.compile(r"\b(?:а|на|для|под|только|ос|и|или|не|без)\b")
_RESIDUE_WORD = re.compile(r"[a-zа-яё0-9]+")
_CATEGORY = "графические редакторы"

SEARCH_TERMS = ("alivecolors business", "paintshop pro 2023 ultimate")
DOCUMENTATION = {
    "alivecolors": (
        {"title": "AliveColors Business — редактор и ретушь для организаций", "url": "https://alivecolors.com/en/business.php"},
        {"title": "AliveColors — цветокоррекция и обработка фото", "url": "https://alivecolors.com/en/index.php"},
    ),
    "paintshop": (
        {"title": "PaintShop Pro 2023 Ultimate — редактирование фото", "url": "https://www.paintshoppro.com/en/products/paintshop-pro/ultimate/"},
    ),
}


def requested(text: str) -> bool:
    if _NAMED.search(text):
        return False
    return _stated(_EDITOR, text) or bool(_PHOTOS.search(text) and _stated(_OPERATION, text))


def _stated(pattern: re.Pattern, text: str) -> bool:
    return any(not _NEGATED.search(text, 0, match.start()) for match in pattern.finditer(text))


def unsupported_scope(text: str) -> bool:
    return _stated(_EXTRA_SCOPE, _EXCLUDED_NON_PHOTO.sub(" ", text)) or _stated(_NONCOMMERCIAL, text)


def perpetual_only(text: str) -> bool:
    return bool(_PERPETUAL.search(text))


def replace_constraints(previous: str, follow_up: str) -> str | None:
    """Keep the photo request when the new turn only replaces the seat count or OS."""
    previous = previous.casefold().replace("ё", "е")
    follow_up = follow_up.casefold().replace("ё", "е")
    if _NAMED.search(follow_up) or not (_TEAM_SIZE.search(follow_up) or _OS.search(follow_up)):
        return None
    residue = _FOLLOW_UP_CONNECTOR.sub(
        " ", _FOLLOW_UP_FILLER.sub(" ", _OS_CLAUSE.sub(" ", _SIZE_CLAUSE.sub(" ", follow_up))),
    )
    if _RESIDUE_WORD.search(residue):
        return None
    updated = _SIZE_CLAUSE.sub(" ", previous) if _TEAM_SIZE.search(follow_up) else previous
    if _OS.search(follow_up):
        updated = _OS_CLAUSE.sub(" ", updated)
    return " ".join(f"{updated} {follow_up}".split())


def requested_size(text: str) -> tuple[int | None, bool]:
    numbers: set[int] = set()
    for match in _TEAM_SIZE.finditer(text):
        if _INEXACT.search(text, 0, match.start()) or _RANGE.search(text, 0, match.end()):
            return None, True
        numbers.add(int(match[1]))
    if len(numbers) > 1 or 0 in numbers:
        return None, True
    return next(iter(numbers), None), False


def family(row: Mapping[str, Any]) -> str | None:
    attrs = row.get("attrs")
    if row.get("available") is not True or not isinstance(attrs, Mapping):
        return None
    if attrs.get("Тип лицензии") != "Полная версия" or attrs.get("Тип организации") != "Коммерческая":
        return None
    if str(row.get("category") or "").casefold() != _CATEGORY:
        return None
    leaf = str(row.get("category_path") or _CATEGORY).rsplit("/", 1)[-1].strip().casefold()
    if leaf != _CATEGORY or attrs.get("Операционная система") != "Windows":
        return None
    vendor = str(row.get("vendor") or "").casefold()
    title = str(row.get("name") or "").casefold()
    code = str(row.get("vendor_code") or "").casefold()
    offer = str(row.get("offer_id") or "")
    url = str(row.get("url") or "")
    if not offer.isascii() or not offer.isdigit():
        return None
    if (
        vendor == "«аквис»" and "alivecolors business (коммерческая лицензия)" in title
        and re.fullmatch(r"ac-b-\d+(?:-\d+|\+)?", code)
        and re.fullmatch(rf"https://store\.softline\.ru/akvis-1/ac-b-[0-9-]+-{offer}/", url)
        and attrs.get("Срок действия") == "бессрочная лицензия"
    ):
        return "alivecolors"
    if (
        vendor == "corel corporation" and "corel paintshop pro 2023 (лицензия ultimate)" in title
        and code == "esdpsp2023ulml" and url == f"https://store.softline.ru/corel/esdpsp2023ulml-{offer}/"
    ):
        return "paintshop"
    return None
