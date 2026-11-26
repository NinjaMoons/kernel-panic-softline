"""Explicit mathematical work with separately sourced capability and offer evidence."""

import re
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal
from urllib.parse import urlsplit


SCIENTIFIC_PRODUCT_NAME = "SMath Studio"
SCIENTIFIC_SOURCES = (
    {"title": "SMath Studio в каталоге Softline", "url": "https://store.softline.ru/smath/"},
    {"title": "Документация SMath Studio · расчёты", "url": "https://docs.smath.com/user-guide/#calculations"},
)
_CATEGORY = "Расчетные системы и Научное программное обеспечение"
_PURPOSE = re.compile(
    r"\b(?:(?:численн\w*|символьн\w*|математическ\w*|научн\w*)\s+(?:расчет\w*|вычислен\w*)"
    r"|(?:решени\w*|решать|решить)\s+(?:систем\w*\s+)?уравнен\w*"
    r"|(?:numerical|scientific|symbolic|mathematical)\s+(?:computing|calculations?)"
    r"|solv(?:e|ing)\s+(?:systems?\s+of\s+)?equations?)\b"
)
_NAMED_PRODUCT = re.compile(r"\b(?:smath|эсмат|maple(?:sim)?|mathcad|matlab|mathematica)\b")
_EXCLUDED = re.compile(r"\b(?:не(?:\s+(?:для|нуж\w*|требу\w*))?|без)\s+$")
_BUYER_TYPES = {
    "legal": re.compile(r"\b(?:юрлиц\w*|юридическ\w*\s+лиц\w*|коммерческ\w*\s+организаци\w*|ооо)\b"),
    "academic": re.compile(r"\b(?:вуз\w*|университет\w*|образовательн\w*\s+учрежден\w*|"
                          r"учебн\w*\s+организаци\w*)\b"),
    "public": re.compile(r"\b(?:государственн\w*\s+учрежден\w*|госучрежден\w*)\b"),
    "personal": re.compile(r"\b(?:физлиц\w*|(?:физическ\w*|частн\w*)\s+лиц\w*|"
                          r"личн\w*\s+(?:использован\w*|целей|цели)|ип)\b"),
}
_OTHER_PLATFORM_OR_FEATURE = re.compile(
    r"\b(?:linux|ubuntu|debian|astra\s+linux|mac\s*os|macos|android|ios|"
    r"arm[ -]?64|aarch64|gpu|cuda|opencl|windows\s+(?:server|[0-9]+)|"
    r"браузер\w*|browser|офлайн|offline|без\s+интернета|символьн\w*\s+решени\w*\s+(?:систем\w*\s+)?уравнен\w*)\b"
)
_UNVERIFIED_SCALE = re.compile(
    r"\b[0-9]+\s*(?:мест\w*|сотрудник\w*|пользовател\w*|лицензи\w*|пк|компьютер\w*|"
    r"подключен\w*|сеанс\w*|users?|seats?)\b"
    r"|\b(?:плавающ\w*|сетев\w*)\s+лицензи\w*\b"
)
_ENTRY_TIER = re.compile(
    r"\bминимальная\s+покупка\s*:\s*от\s+1(?:\s+до\s+[1-9][0-9]{0,5})?\s+шт\.?(?=\s*(?:[•;]|$))"
)
_DURATION_NUMBERS = {
    "один": 1, "одна": 1, "два": 2, "две": 2, "три": 3, "четыре": 4, "пять": 5,
    "one": 1, "a": 1, "two": 2, "three": 3, "four": 4, "five": 5,
}
_DURATION_NUMBER = r"(?:[1-9][0-9]{0,2}|" + "|".join(_DURATION_NUMBERS) + r")"
_DURATION_MONTH = r"(?:мес|месяц(?:а|ев)?|months?|mos?)"
_DURATION_YEAR = r"(?:год(?:а|ов)?|лет|years?|yrs?)"
_DURATION_COUNTED = re.compile(
    rf"(?P<count>{_DURATION_NUMBER})\s+(?P<unit>{_DURATION_MONTH}|{_DURATION_YEAR})\b", re.IGNORECASE,
)
_DURATION_ADJECTIVE = r"(?:ая|ый|ое|ую|ой|ым|ом)"
_DURATION_PERPETUAL = rf"(?:бессрочн(?:{_DURATION_ADJECTIVE}|о)|perpetual)"
_DURATION_HALF = rf"(?:полгода|полугодов{_DURATION_ADJECTIVE}|half\s+(?:a\s+)?year)"
_DURATION_ANNUAL = rf"(?:годов{_DURATION_ADJECTIVE}|annual|yearly)"
_DURATION_MONTHLY = rf"(?:месячн{_DURATION_ADJECTIVE}|monthly)"
_DURATION_VALUE = (
    rf"(?:{_DURATION_NUMBER}\s+(?:{_DURATION_MONTH}|{_DURATION_YEAR})|{_DURATION_PERPETUAL}|"
    rf"{_DURATION_HALF}|{_DURATION_ANNUAL}|{_DURATION_MONTHLY}|месяц|год|month|year)"
)
_DURATION_FIELD = re.compile(rf"(?P<value>{_DURATION_VALUE})(?:\s+лицензия)?\.?", re.IGNORECASE)
_DURATION_PHRASE = re.compile(
    rf"(?<![\w.,-])(?P<lead>(?:(?:сроком\s+)?(?:на|for)\s+|срок(?:\s+действия)?\s*:\s*))?"
    rf"(?P<value>{_DURATION_VALUE})\b"
    r"(?P<license>\s+(?:лицензи[яюи]|licen[cs]e)\b)?",
    re.IGNORECASE,
)
_STANDALONE_DURATION = re.compile(
    rf"(?:(?:теперь|тогда|давайте|лучше|только|пожалуйста|нужна|нужен|хочу|лицензи[яю]|сроком)[\s,]+)*"
    rf"(?:на\s+|for\s+)?(?P<value>{_DURATION_VALUE})\b"
    r"(?:[\s,]+(?:лицензи[яю]|licen[cs]e|вариант|пожалуйста))*[.!?]*",
    re.IGNORECASE,
)
_DURATION_NEGATED_BEFORE = re.compile(r"\b(?:не(?:\s+(?:нуж\w*|хочу))?|not|не\s+надо)\s+$", re.IGNORECASE)
_DURATION_NEGATED_AFTER = re.compile(r"\s+не\s+(?:нуж\w*|подход\w*)\b", re.IGNORECASE)
_DURATION_APPROXIMATED = re.compile(
    r"\b(?:до|от|около|примерно|более|менее|больше|меньше)(?:\s+чем)?\s+$", re.IGNORECASE,
)
_DURATION_INCOMPLETE = re.compile(
    rf"\s*(?:[-–—]\s*{_DURATION_NUMBER}|или\s+{_DURATION_NUMBER}\b(?!\s*\w))", re.IGNORECASE,
)
_DURATION_JOIN = re.compile(
    r"\s*[.,;]*\s*(?:или|либо|or|и|and|а|то\s+есть)\s*(?:до\s+|от\s+)?", re.IGNORECASE,
)
_DURATION_CONTEXT = re.compile(r"\b(?:лицензи[яюи]|licen[cs]e|срок(?:\s+действия)?)\s*[:=]?\s+$", re.IGNORECASE)

Duration = int | Literal["perpetual"]


def _text(value: object) -> str:
    return unicodedata.normalize("NFKC", value).casefold().replace("ё", "е").strip() if isinstance(value, str) else ""


def _stated(pattern: re.Pattern, text: str) -> bool:
    return any(not _EXCLUDED.search(text, 0, match.start()) for match in pattern.finditer(text))


def _attrs(row: Mapping) -> Mapping:
    attrs = row.get("attrs")
    return attrs if isinstance(attrs, Mapping) else {}


def _buyer(text: str) -> str | None:
    text = _text(text)
    found = [key for key, pattern in _BUYER_TYPES.items() if _stated(pattern, text)]
    return found[0] if len(found) == 1 else None


def _duration_value(value: str) -> Duration:
    if re.fullmatch(_DURATION_PERPETUAL, value):
        return "perpetual"
    if re.fullmatch(_DURATION_HALF, value):
        return 6
    if match := _DURATION_COUNTED.fullmatch(value):
        count = int(match["count"]) if match["count"].isdigit() else _DURATION_NUMBERS[match["count"]]
        return count * 12 if re.fullmatch(_DURATION_YEAR, match["unit"]) else count
    return 1 if re.fullmatch(rf"(?:{_DURATION_MONTHLY}|месяц|month)", value) else 12


def _duration_phrases(text: str):
    matches = list(_DURATION_PHRASE.finditer(text))
    for i, match in enumerate(matches):
        if (
            match["lead"] or match["license"] or re.fullmatch(_DURATION_PERPETUAL, _text(match["value"]))
            or _DURATION_CONTEXT.search(text, 0, match.start())
            or _DURATION_APPROXIMATED.search(text, 0, match.start())
            or (i > 0 and _DURATION_JOIN.fullmatch(text[matches[i - 1].end():match.start()]))
            or (i + 1 < len(matches) and _DURATION_JOIN.fullmatch(text[match.end():matches[i + 1].start()]))
        ):
            yield match


def _duration_spans(text: str) -> list[tuple[int, int]]:
    spans = []
    for match in _duration_phrases(text):
        start, end = match.span()
        prefix = _DURATION_NEGATED_BEFORE.search(text, 0, start) or _DURATION_APPROXIMATED.search(text, 0, start)
        if prefix:
            start = prefix.start()
        suffix = _DURATION_NEGATED_AFTER.match(text, end)
        if suffix:
            end = suffix.end()
        if spans and _DURATION_JOIN.fullmatch(text[spans[-1][1]:start]):
            spans[-1] = (spans[-1][0], end)
        else:
            spans.append((start, end))
    return spans


def _requested_duration(text: str) -> Duration | None:
    if match := _STANDALONE_DURATION.fullmatch(text):
        return _duration_value(_text(match["value"]))
    choices = set()
    for match in _duration_phrases(text):
        if (
            _DURATION_NEGATED_BEFORE.search(text, 0, match.start())
            or _DURATION_NEGATED_AFTER.match(text, match.end())
        ):
            continue
        if _DURATION_APPROXIMATED.search(text, 0, match.start()) or _DURATION_INCOMPLETE.match(text, match.end()):
            return None
        choices.add(_duration_value(_text(match["value"])))
    return choices.pop() if len(choices) == 1 else None


def requested_license_duration(text: str) -> Duration | None:
    return _requested_duration(_text(text))


def confirms_license_duration(row: Mapping, requested: Duration | None) -> bool:
    field = _DURATION_FIELD.fullmatch(_text(_attrs(row).get("Срок действия")))
    return requested is not None and field is not None and _duration_value(field["value"]) == requested


@dataclass(frozen=True)
class ScientificPurpose:
    key: str = "scientific_calculation"
    category: str = _CATEGORY
    query_terms: tuple[str, ...] = ("эсмат",)

    def matches(self, row: Mapping) -> bool:
        if (
            row.get("available") is not True or _text(row.get("vendor")) != "ооо «эсмат»"
            or _text(_attrs(row).get("Тип лицензии")) != "полная версия"
        ):
            return False
        category = _text(row.get("category"))
        leaf = _text(row.get("category_path")).rsplit("/", 1)[-1].strip()
        if category != _text(_CATEGORY) or (leaf and leaf != category) or not self.confirms_platform_scope(row, ""):
            return False
        offer, url = row.get("offer_id"), row.get("url")
        if not isinstance(offer, str) or not re.fullmatch(r"[0-9]+", offer) or not isinstance(url, str):
            return False
        try:
            parsed = urlsplit(url)
        except ValueError:
            return False
        return (
            parsed.scheme == "https" and parsed.netloc == "store.softline.ru"
            and parsed.path == f"/smath/-{offer}/" and not parsed.query and not parsed.fragment
        )

    def needs_buyer_question(self, text: str) -> bool:
        return _buyer(text) is None

    def buyer_is_personal(self, text: str) -> bool:
        return _buyer(text) == "personal"

    def confirms_buyer(self, row: Mapping, text: str) -> bool:
        buyer = _buyer(text)
        attrs = _attrs(row)
        organization = _text(attrs.get("Тип организации"))
        person = _text(attrs.get("Конечный пользователь"))
        if buyer == "legal":
            return self.matches(row) and organization == "коммерческая" and person == "юрлицо"
        if buyer in {"academic", "public"}:
            # Some structured institutional rows omit end-user type. Explicit individuals conflict.
            expected = {"academic": "академическая", "public": "государственная"}[buyer]
            return self.matches(row) and organization == expected and person in {"", "юрлицо"}
        return False

    def needs_unit_question(self, text: str) -> bool:
        return False

    def requested_duration(self, text: str) -> Duration | None:
        return requested_license_duration(text)

    def needs_duration_question(self, text: str) -> bool:
        return self.requested_duration(text) is None

    def confirms_duration(self, row: Mapping, text: str) -> bool:
        return confirms_license_duration(row, self.requested_duration(text))

    def replace_duration(self, previous: str, follow_up: str) -> str | None:
        standalone = _STANDALONE_DURATION.fullmatch(_text(follow_up))
        if standalone:
            duration = _duration_value(standalone["value"])
            position = "Бессрочная лицензия." if duration == "perpetual" else f"На {duration} мес."
        else:
            position = _text(follow_up)
            spans = _duration_spans(position)
            remaining = position
            for start, end in reversed(spans):
                remaining = remaining[:start] + " " + remaining[end:]
            if not spans or remaining.strip(" .,:;!?"):
                return None
        if _STANDALONE_DURATION.fullmatch(_text(previous)):
            previous = ""
        else:
            for start, end in reversed(_duration_spans(previous)):
                previous = previous[:start] + " " + previous[end:]
        return f"{previous.rstrip(' .,:;')}. {position}" if previous.strip(" .,:;") else position

    def supports_request(self, text: str) -> bool:
        text = _text(text)
        return not (_OTHER_PLATFORM_OR_FEATURE.search(text) or _UNVERIFIED_SCALE.search(text))

    def confirms_capacity(self, row: Mapping, text: str) -> bool:
        # Without a confirmed scale, put only a documented entry tier under consideration.
        return bool(_ENTRY_TIER.search(_text(row.get("description")))) and not _UNVERIFIED_SCALE.search(_text(text))

    def confirms_platform_scope(self, row: Mapping, text: str) -> bool:
        return (
            _text(_attrs(row).get("Операционная система")) == "windows"
            and not _OTHER_PLATFORM_OR_FEATURE.search(_text(text))
        )


_SCIENTIFIC = ScientificPurpose()


def discover_scientific_purpose(text: str) -> ScientificPurpose | None:
    text = _text(text)
    return _SCIENTIFIC if _stated(_PURPOSE, text) and not _NAMED_PRODUCT.search(text) else None
