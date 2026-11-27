"""Recognize unqualified Windows purchase requests and short replies."""

import re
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
