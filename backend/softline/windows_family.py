"""Recognize Windows purchase requests and verify primary desktop licenses."""

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal


_PURCHASE_PREFIX = (
    r"(?:(?:(?:мне|нам)\s+)?(?:нужен|нужна|нужно|ищу|ищем|интересует|"
    r"хочу\s+купить|хотим\s+купить|купить|подберите|подобрать)\s+)?"
)
_LICENSE_PREFIX = r"(?:(?:базов(?:ая|ую)\s+)?лицензи(?:я|ю)\s+)?"
_BRAND = r"(?:microsoft\s+)?windows"
_OFFICE = r"(?:\s+(?:для\s+офиса|в\s+офис))?"
_SERVER_LICENSE_TAIL = (
    r"(?:\s*,\s*(?:нужна\s+)?базовая\s+лицензия(?:\s+без\s+cal)?"
    r"|(?:\s+|\s*,\s*)без\s+cal)?"
)
_WINDOWS = re.compile(rf"{_PURCHASE_PREFIX}{_LICENSE_PREFIX}{_BRAND}{_OFFICE}")
_SERVER = re.compile(rf"{_PURCHASE_PREFIX}{_LICENSE_PREFIX}{_BRAND}\s+server{_OFFICE}{_SERVER_LICENSE_TAIL}")
_SERVER_RELEASE = re.compile(r"(?:2012(?:\s+r2)?|2016|2019|2022|2025)\s+(?:standard|datacenter|essentials)")
_DESKTOP_CHOICES = {
    "пк", "рабочие пк", "рабочие компьютеры", "для пк", "для компьютера",
    "для компьютеров", "для рабочего пк", "для рабочих пк", "для рабочих компьютеров",
    "на пк", "на рабочие пк", "на рабочие компьютеры", "для ноутбука",
}
_SERVER_CHOICES = {"сервер", "для сервера", "на сервер", "windows server"}

DesktopEdition = Literal["home", "pro"]
DesktopLicenseType = Literal["full", "oem", "retail", "esd"]
_EDITIONS: dict[str, DesktopEdition] = {
    "home": "home", "домашняя": "home", "домашнюю": "home",
    "pro": "pro", "professional": "pro", "профессиональная": "pro", "профессиональную": "pro",
}
_LICENSE_TYPES: dict[str, DesktopLicenseType] = {
    "full": "full", "полная версия": "full", "полную версию": "full",
    "полная лицензия": "full", "полную лицензию": "full",
    "oem": "oem", "retail": "retail", "esd": "esd",
}
_EDITION_WORD = "(?:" + "|".join(_EDITIONS) + ")"
_LICENSE_WORD = "(?:" + "|".join(_LICENSE_TYPES) + ")"
_DESKTOP_VERSION = rf"(?P<version>10|11)(?:\s+(?P<edition>{_EDITION_WORD}))?"
_DESKTOP_LICENSE = rf"(?:(?:\s*,\s*|\s+)(?P<license>{_LICENSE_WORD}))?"
_DESKTOP_REQUEST = re.compile(
    rf"{_PURCHASE_PREFIX}(?:(?P<prefix>{_LICENSE_WORD})(?:[-\s]+лицензи(?:я|ю))?\s+|{_LICENSE_PREFIX})"
    rf"{_BRAND}\s+{_DESKTOP_VERSION}{_DESKTOP_LICENSE}{_OFFICE}"
)
_DESKTOP_VERSION_REPLY = re.compile(rf"(?:windows\s+)?{_DESKTOP_VERSION}{_DESKTOP_LICENSE}")
_DESKTOP_EDITION_REPLY = re.compile(rf"(?P<edition>{_EDITION_WORD}){_DESKTOP_LICENSE}")
_DESKTOP_TITLE = re.compile(
    rf"(?P<vendor>microsoft(?:\s+corporation)?\s+)?windows\s+(?P<version>10|11)\s+"
    rf"(?P<edition>{_EDITION_WORD})\b(?P<tail>.*)"
)
_MICROSOFT_VENDOR = re.compile(r"(?:программы и лицензии\s+)?microsoft(?:\s+corporation)?")
_SPECIAL_EDITION = re.compile(
    r"[\s,;—–-]*\(?\s*(?:n|kn|s|single\s+language|для\s+одного\s+языка|for\s+workstations|"
    r"для\s+рабочих\s+станций|enterprise|education|корпоративн\w*|образовательн\w*)\b"
)
_DESKTOP_ACCESSORY = re.compile(
    r"\b(?:upgrade|updates?|обновлен\w*|support|техподдерж\w*|техническ\w*\s+поддерж\w*|"
    r"add[ -]?on|cal|renewal|продлен\w*|дополнительн\w*|активатор\w*|kms|activation|активац\w*)\b"
)
_DESKTOP_KEY = re.compile(r"\b(?:activation\s+key|ключ\w*\s+активац\w*)\b")
_OS_VERSION = re.compile(rf"\bwindows(?:\s+{_EDITION_WORD})?\s+(\d{{1,4}})\b")
_OS_EDITION_WORD = rf"(?:{_EDITION_WORD}|enterprise|education|корпоративн\w*|образовательн\w*)"
_OS_EDITION = re.compile(rf"\bwindows(?:\s+\d{{1,4}})?\s+({_OS_EDITION_WORD})\b")
_SHORT_OS = re.compile(rf"(\d{{1,4}})(?:\s+({_OS_EDITION_WORD}))?")
_OTHER_OS = re.compile(r"\b(?:windows\s+server|linux|ubuntu|debian|macos|android|ios)\b")
_LICENSE_CHANNEL_FIELDS = ("Тип лицензии", "Канал лицензирования", "Лицензионная программа", "Формат поставки")
_TITLE_LICENSE = re.compile(r"\b(?:full|oem|retail|esd)\b")
_DENIED_LICENSE = re.compile(r"\b(?:не|без|not|without)\s+$")


@dataclass(frozen=True, slots=True)
class WindowsDesktopRequest:
    version: int | None = None
    edition: DesktopEdition | None = None
    license_type: DesktopLicenseType | None = None

    @property
    def canonical(self) -> str:
        edition = self.edition.title() if self.edition else ""
        license_type = ("Full" if self.license_type == "full" else self.license_type.upper()) if self.license_type else ""
        return " ".join(part for part in ("Windows", str(self.version or ""), edition, license_type) if part)


def _words(text: str) -> str:
    return " ".join(text.casefold().split()).rstrip(" .!?")


def windows_family(text: str) -> Literal["windows", "windows server"] | None:
    """Match a whole purchase turn without a year, edition, SKU, or other task."""
    wording = _words(text)
    if _SERVER.fullmatch(wording):
        return "windows server"
    if _WINDOWS.fullmatch(wording):
        return "windows"
    return None


def windows_server_release_reply(text: str) -> str | None:
    """Return a normalized year and edition for an active Server clarification."""
    wording = _words(text)
    return wording if _SERVER_RELEASE.fullmatch(wording) else None


def windows_use_case(text: str) -> Literal["desktop", "server"] | None:
    """Accept a literal PC or server choice during a Windows clarification."""
    wording = _words(text)
    if wording in _DESKTOP_CHOICES:
        return "desktop"
    if wording in _SERVER_CHOICES:
        return "server"
    return None


def windows_desktop_request(text: str) -> WindowsDesktopRequest | None:
    """Match a full desktop Windows request containing one version and at most one type."""
    match = _DESKTOP_REQUEST.fullmatch(_words(text))
    if not match or (match["prefix"] and match["license"]):
        return None
    return WindowsDesktopRequest(
        int(match["version"]), _EDITIONS.get(match["edition"] or ""),
        _LICENSE_TYPES.get(match["prefix"] or match["license"] or ""),
    )


def windows_desktop_reply(text: str) -> WindowsDesktopRequest | None:
    """Read a short Windows version, edition, or license detail in an active clarification."""
    wording = _words(text)
    if match := _DESKTOP_VERSION_REPLY.fullmatch(wording):
        return WindowsDesktopRequest(int(match["version"]), _EDITIONS.get(match["edition"] or ""),
                                     _LICENSE_TYPES.get(match["license"] or ""))
    if match := _DESKTOP_EDITION_REPLY.fullmatch(wording):
        return WindowsDesktopRequest(edition=_EDITIONS[match["edition"]],
                                     license_type=_LICENSE_TYPES.get(match["license"] or ""))
    if license_type := _LICENSE_TYPES.get(wording):
        return WindowsDesktopRequest(license_type=license_type)
    return None


def merge_windows_desktop(previous: WindowsDesktopRequest, reply: WindowsDesktopRequest) -> WindowsDesktopRequest:
    return WindowsDesktopRequest(
        reply.version or previous.version, reply.edition or previous.edition,
        reply.license_type or previous.license_type,
    )


def _identity_agrees(raw: object, request: WindowsDesktopRequest) -> bool:
    if not isinstance(raw, str):
        return True
    text = _words(raw)
    versions = set(_OS_VERSION.findall(text))
    mentions = list(_OS_EDITION.finditer(text))
    editions = {mention[1] for mention in mentions}
    if match := _SHORT_OS.fullmatch(text):
        versions.add(match[1])
        if match[2]:
            editions.add(match[2])
    if re.fullmatch(_OS_EDITION_WORD, text):
        editions.add(text)
    return (
        not _OTHER_OS.search(text)
        and versions <= {str(request.version)}
        and all(_EDITIONS.get(edition) == request.edition for edition in editions)
        and not any(
            _SPECIAL_EDITION.match(re.sub(r"^\s+\d{1,4}\b", "", text[mention.end():], count=1))
            for mention in mentions
        )
    )


def _license_types(title: str, attrs: Mapping) -> set[DesktopLicenseType]:
    labels = {
        _LICENSE_TYPES[match[0]] for match in _TITLE_LICENSE.finditer(title)
        if not _DENIED_LICENSE.search(title, 0, match.start())
    }
    for key in _LICENSE_CHANNEL_FIELDS:
        if raw := attrs.get(key):
            if not isinstance(raw, str):
                continue
            for item in re.split(r"[,;/]", raw):
                text = _words(item)
                if text == "electronic license delivery":
                    labels.add("esd")
                elif claim := _LICENSE_TYPES.get(text):
                    labels.add(claim)
    return labels


def _desktop_identity(row: Mapping) -> tuple[WindowsDesktopRequest, str, Mapping] | None:
    name, vendor, attrs = row.get("name"), row.get("vendor"), row.get("attrs") or {}
    if not isinstance(name, str) or not isinstance(attrs, Mapping):
        return None
    title = _words(name)
    match = _DESKTOP_TITLE.fullmatch(title)
    if not match:
        return None
    if vendor and (not isinstance(vendor, str) or not _MICROSOFT_VENDOR.fullmatch(_words(vendor))):
        return None
    if not (vendor or match["vendor"]):
        return None
    if _SPECIAL_EDITION.match(match["tail"]) or any(
        isinstance(value, str) and _DESKTOP_ACCESSORY.search(_DESKTOP_KEY.sub(" ", _words(value)))
        for value in (name, attrs.get("Тип лицензии"), attrs.get("Версия"))
    ):
        return None
    return WindowsDesktopRequest(int(match["version"]), _EDITIONS[match["edition"]]), title, attrs


def _identity_conflicts(attrs: Mapping, identity: WindowsDesktopRequest) -> bool:
    return any(not _identity_agrees(attrs.get(key), identity) for key in ("Операционная система", "Версия", "Редакция"))


def desktop_windows_conflicts(row: Mapping) -> bool:
    """Detect contradictory identity fields on a primary desktop Windows license."""
    primary = _desktop_identity(row)
    if not primary:
        return False
    identity, _, attrs = primary
    return _identity_conflicts(attrs, identity)


def windows_desktop_matches(row: Mapping, request: WindowsDesktopRequest) -> bool:
    """Require an available primary desktop license and independently corroborated type."""
    if row.get("available") is not True or request.version is None or request.edition is None:
        return False
    primary = _desktop_identity(row)
    if not primary:
        return False
    identity, title, attrs = primary
    if identity.version != request.version or identity.edition != request.edition or _identity_conflicts(attrs, identity):
        return False
    labels = _license_types(title, attrs)
    return not {"oem", "retail"} <= labels and (request.license_type is None or request.license_type in labels)
