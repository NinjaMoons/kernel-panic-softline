"""Catalogue identity checks for primary 1C accounting and platform licenses."""

from collections.abc import Mapping
from dataclasses import dataclass
import re
from typing import Literal

from .enrichment_sources import build_anchor
from .license_facts import license_lifecycle


_BRAND = r"1[сc]"
_PRODUCT = rf"{_BRAND}\s*:?\s*(?P<product>бухгалтер(?:ия|ию)|предприятие)\b"
_VERSION = r"8(?:\.\d{1,2}){0,2}"
_EDITION = r"базовая|проф|корп"
_IDENTITY = rf"{_PRODUCT}(?:\s+(?P<version>{_VERSION}))?(?:[\s.,(]+(?P<edition>{_EDITION})\b)?"
_PURCHASE = re.compile(
    r"(?:(?:мне|нам)\s+)?(?:(?:нуж(?:на|ен|но|ны)|ищу|ищем|хочу|хотим|требуется)\s+)?"
    r"(?:(?:купить|приобрести)\s+)?(?:(?:новая\s+|новую\s+)?лицензи(?:я|ю)\s+(?:на\s+)?)?"
)
_GENERIC = re.compile(rf"{_BRAND}\s+для\s+(?:бухгалтерии|(?:ведения\s+)?бухгалтерского\s+учета)")
_REQUEST = re.compile(
    rf"{_IDENTITY}(?:\s+(?:версия|редакция))?"
    r"(?:[\s.,]+для\s+(?P<buyer>ип|ооо|физлица|дома|работы дома как физлицо|"
    r"(?:(?:нашей|своей)\s+)?(?:организации|компании)))?"
)
_VENDOR = re.compile(rf"(?:(?:фирма|ооо|ао)\s+)?[«\"]?{_BRAND}[»\"]?")
_TITLE = re.compile(rf"(?:{_BRAND}\s+)?{_IDENTITY}(?P<tail>.*)")
_TITLE_TAIL = re.compile(
    r"(?:[\s.,:()–-]+(?:версия|редакция|основная поставка|(?:новая |электронная |бессрочная )?лицензия|"
    r"полная версия|электронная поставка|коробочная поставка|esd))*[\s.,:()–-]*"
)
_ATTR_VERSION = re.compile(rf"\b({_VERSION})\b(?!\.\d)")
_ATTR_EDITION = re.compile(rf"\b({_EDITION})\b")
_ADDON = re.compile(
    r"\b(?:клиентск\w*|дополнительн\w*|обновлени\w*|продлени\w*|апгрейд\w*|подписк\w*|"
    r"интеграц\w*|коннектор\w*|модул\w*|техподдерж\w*|сопровожд\w*|итс)\b"
)
_BUYERS = {
    "ип": "entrepreneur", "индивидуальный предприниматель": "entrepreneur",
    "физлица": "personal", "физлицо": "personal", "физическое лицо": "personal",
    "дома": "personal", "работы дома как физлицо": "personal",
    "юрлицо": "organization", "юридическое лицо": "organization",
}


@dataclass(frozen=True)
class AccountingRequest:
    family: Literal["accounting", "enterprise"]
    generic: bool = False
    version: str | None = None
    edition: str | None = None
    buyer: str | None = None

    @property
    def query(self) -> str:
        return "1С:Бухгалтерия" if self.family == "accounting" else "1С:Предприятие"


def _fold(value: object) -> str:
    return " ".join(value.casefold().replace("ё", "е").split()) if isinstance(value, str) else ""


def _family(product: str) -> Literal["accounting", "enterprise"]:
    return "accounting" if product.startswith("бухгалтер") else "enterprise"


def accounting_request(text: str) -> AccountingRequest | None:
    subject = _PURCHASE.sub("", _fold(text).rstrip(" .!"), count=1)
    if _GENERIC.fullmatch(subject):
        return AccountingRequest("accounting", generic=True)
    if match := _REQUEST.fullmatch(subject):
        buyer = _BUYERS.get(match["buyer"], "organization") if match["buyer"] else None
        return AccountingRequest(_family(match["product"]), version=match["version"], edition=match["edition"], buyer=buyer)
    return None


def matches_primary(row: Mapping, request: AccountingRequest) -> bool:
    if request.generic or row.get("available") is not True or not _VENDOR.fullmatch(_fold(row.get("vendor"))):
        return False
    title = _TITLE.fullmatch(_fold(row.get("name")))
    if not title or _family(title["product"]) != request.family or not _TITLE_TAIL.fullmatch(title["tail"]):
        return False
    attrs = row.get("attrs")
    if not isinstance(attrs, Mapping) or not build_anchor(row, "/name"):
        return False
    version, edition, license_type = (_fold(attrs.get(key)) for key in ("Версия", "Редакция", "Тип лицензии"))
    if any(_ADDON.search(value) for value in (version, edition, license_type)):
        return False
    lifecycle = license_lifecycle(row).kind
    if lifecycle != "new" and not (lifecycle == "unknown" and license_type == "полная версия"):
        return False
    versions = set(_ATTR_VERSION.findall(version)) | ({title["version"]} if title["version"] else set())
    editions = set(_ATTR_EDITION.findall(f"{edition} {version}")) | ({title["edition"]} if title["edition"] else set())
    if len(versions) > 1 or len(editions) > 1:
        return False
    return ((request.version is None or request.version in versions)
            and (request.edition is None or request.edition in editions)
            and (request.buyer is None or request.buyer == _BUYERS.get(_fold(attrs.get("Конечный пользователь")))))
