"""Explicit mathematical work with separately sourced capability and offer evidence."""

import re
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass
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
    "personal": re.compile(r"\b(?:физлиц\w*|физическ\w*\s+лиц\w*|"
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
