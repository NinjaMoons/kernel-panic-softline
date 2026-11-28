"""Clarify a Microsoft Office family request before choosing a catalog edition."""

import re

from .license_devices import DEVICE_COUNT, requested_devices
from .references import PLATFORM, SKU_REFERENCE


_FAMILY = re.compile(r"\b(?:microsoft|ms|майкрософт)\s+(?:office|офис)\b")
_REQUEST_PREFIX = re.compile(
    r"(?:(?:пожалуйста|здравствуйте|срочно)[,\s]+)*"
    r"(?:(?:для\s+дома|для\s+организации|для\s+личного\s+использования)\s+)?"
    r"(?:(?:(?:мне|нам)\s+)?(?:нуж(?:ен|на|но)|хочу(?:\s+купить)?|ищу|купить|подберите|подобрать)"
    r"(?:\s+лицензи(?:я|ю)(?:\s+на)?)?|подскажите[,\s]+какой)"
)
_NAMED_TAIL = re.compile(
    r"^\s*[,(:-]?\s*(?:(?:97|365|20[0-9]{2})\b|[0-9]{5,}\b"
    r"|(?:ltsc|professional|standard|home|personal|business|enterprise|pro|"
    r"word|excel|outlook|powerpoint|access|publisher|onenote)\b"
    r"|(?:для\s+дома|для\s+бизнеса)\s+20[0-9]{2}\b|для\s+дома\s+и\s+бизнеса\b"
    r"|(?:профессиональн\w*|стандартн\w*|корпоративн\w*)\b)"
)
_OTHER = re.compile(r"\b(?:microsoft\s+365|m365|office\s*365|libre\s*office|open\s*office)\b")
_OTHER_INTENT = re.compile(
    r"\b(?:техподдерж\w*|техническ\w*\s+поддерж\w*|настройк\w*|настроить|установить|переустановить"
    r"|обновить|продлить|продлени\w*|установлен\w*|не\s+работает|ошибк\w*|сравни\w*|чем\s+отлича\w*"
    r"|цен[аыуе]|сколько\s+стоит|стоимость|есть\s+ли|в\s+наличии|входит\s+ли|состав\s+пакета"
    r"|совместим\w*|поддержива\w*|системн\w*\s+требовани\w*|работает\s+ли|рассчитан\w*"
    r"|какие\s+(?:версии|редакции)|какой\s+срок|эт(?:а|ой|у|от|ого)\s+(?:позици\w*|вариант\w*|карточк\w*)"
    r"|(?:версия|редакция|издание)\s+20[0-9]{2})\b"
)
_DENIED = re.compile(r"\b(?:без|исключи\w*|не(?:\s+(?:нуж\w*|хоч\w*|надо|для|на))?)\s+$")
_ALREADY_OWNED = re.compile(r"\b(?:уже\s+(?:куплен\w*|приобретен\w*|установлен\w*)|у\s+(?:нас|меня)\s+уже\s+есть)\b")
_PLATFORM = re.compile(rf"{PLATFORM.pattern}|\b(?:mac|макос|виндовс)\b")
_HOME = re.compile(r"\b(?:для\s+дома|(?<!из )дома|(?:для\s+)?(?:домашн\w*|личн\w*)\s+(?:цел\w*|использован\w*))\b")
_ORGANIZATION = re.compile(
    r"\b(?:для|в)\s+(?:организаци\w*|компани\w*|бизнес\w*|предприяти\w*|офис\w*|юрлиц\w*|юридическ\w*\s+лиц\w*)\b"
)
_ONE_DEVICE = re.compile(r"\bод(?:ин|ного|ном|ним|но)\s+(?:компьютер\w*|устройств\w*|пк)\b")
_KNOWN_HOME_REQUEST_WORDS = re.compile(
    r"\b(?:здравствуйте|пожалуйста|нуж(?:ен|на|но)|хочу|купить|подберите|подобрать|лицензи[яю]|для|на|под|ос)\b"
)
_HOME_EDITION = re.compile(r"\bmicrosoft\s+office\s+для\s+дома\b(?!\s+и\s+бизнеса)")
_DEVICE_QUESTION = ("На сколько устройств нужна лицензия?", ("1 устройство",))
_DETAIL = re.compile("|".join(f"(?:{pattern.pattern})" for pattern in (
    _PLATFORM, _HOME, _ORGANIZATION, DEVICE_COUNT, _ONE_DEVICE,
)))
_DETAIL_CONNECTORS = re.compile(r"\b(?:под|на|для|ос|и)\b")


def _normalize(text: str) -> str:
    return " ".join(text.casefold().replace("ё", "е").split())


def _has_requirement(pattern: re.Pattern[str], text: str) -> bool:
    return any(not _DENIED.search(text, 0, match.start()) for match in pattern.finditer(text))


def _next_question(text: str) -> tuple[str, tuple[str, ...]] | None:
    """Ask for the first missing buying condition and keep free-text answers available."""
    text = _normalize(text)
    family = _FAMILY.search(text)
    if not family or _DENIED.search(text, 0, family.start()):
        return None
    prefix = text[:family.start()].strip(" ,.!?")
    if prefix and not _REQUEST_PREFIX.fullmatch(prefix):
        return None
    if (_NAMED_TAIL.match(text[family.end():]) or SKU_REFERENCE.search(text) or _OTHER.search(text)
            or _OTHER_INTENT.search(text) or _ALREADY_OWNED.search(text)):
        return None

    if not _has_requirement(_PLATFORM, text):
        return "На какой операционной системе будет работать Office?", ("Windows", "macOS")
    home = _has_requirement(_HOME, text)
    organization = _has_requirement(_ORGANIZATION, text)
    if home == organization:
        return "Лицензия нужна для личного использования или для организации?", ("Для дома", "Для организации")
    devices, ambiguous = requested_devices(text)
    if ambiguous or (devices is None and not _has_requirement(_ONE_DEVICE, text)):
        return _DEVICE_QUESTION
    return "Уточните редакцию Microsoft Office или приложения, которые вам нужны.", ()


def office_family_question(text: str) -> str | None:
    step = _next_question(text)
    return step[0] if step else None


def office_family_actions(text: str) -> list[dict[str, str]]:
    step = _next_question(text)
    return [{"label": option, "message": option} for option in step[1]] if step else []


def office_home_windows_request(text: str) -> bool:
    """Match an Office purchase explicitly scoped to one home Windows device."""
    text = _normalize(text)
    if not office_family_question(text) or _PLATFORM.findall(text) not in (["windows"], ["виндовс"]):
        return False
    if not _HOME.search(text) or _ORGANIZATION.search(text):
        return False
    counts = list(DEVICE_COUNT.finditer(text)) + list(_ONE_DEVICE.finditer(text))
    devices, ambiguous = requested_devices(text)
    if ambiguous or len(counts) != 1 or devices not in (1, None):
        return False
    remainder = text[:counts[0].start()] + " " + text[counts[0].end():]
    for pattern in (_FAMILY, _HOME, _PLATFORM):
        remainder = pattern.sub(" ", remainder, count=1)
    return not _KNOWN_HOME_REQUEST_WORDS.sub(" ", remainder).strip(" ,.;:!?")


def office_family_detail(text: str, previous: str) -> str | None:
    if re.fullmatch(r"[1-9][0-9]{0,5}", text):
        if _next_question(previous) != _DEVICE_QUESTION:
            return None
        count = int(text)
        unit = "устройств"
        if count % 100 not in range(11, 15):
            if count % 10 == 1:
                unit = "устройство"
            elif count % 10 in (2, 3, 4):
                unit = "устройства"
        return f"{text} {unit}"
    remaining, count = _DETAIL.subn(" ", _normalize(text))
    if count and not _DETAIL_CONNECTORS.sub(" ", remaining).strip(" ,.;:!?"):
        return text
    return None


def office_home_edition(name: str) -> bool:
    return _HOME_EDITION.search(_normalize(name)) is not None
