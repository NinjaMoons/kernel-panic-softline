"""Narrow discovery purposes backed by the Softline feed taxonomy."""

import re
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal

from .references import PLATFORM, SKU_REFERENCE


_ARCHIVE = re.compile(r"\bархиватор\w*\b")
_ARCHIVE_ACTION = re.compile(r"\b(?:сжим\w*|сжат\w*|распаков\w*|архивир\w*|упаков\w*)\b")
_ARCHIVE_FORMAT = re.compile(r"\b(?:zip|rar|7z)\b")
_ARCHIVE_TITLE = re.compile(r"\b(?:архиватор\w*|archiver|winrar|winzip|7[ -]?zip)\b")
_MECHANICAL = re.compile(r"\b(?:механич\w*|механик\w*|механизм\w*|машиностро\w*|станк\w*|mechanic(?:al|s)?)\b")
_DESIGN = re.compile(r"\b(?:проектир\w*|моделир\w*|черт\w*|сапр|cad)\b")
_CAD_MARKER = re.compile(r"\b(?:3[дd]|трехмерн\w*|cad|сапр)\b")
_BACKUP = re.compile(r"\b(?:резервн\w*\s+копир\w*|(?:кибер)?б[эе]кап\w*|back[ -]?up)\b")
_VM = re.compile(r"\b(?:вм|vm|виртуальн\w*\s+машин\w*|virtual\s+machines?)\b")
_REMOTE = re.compile(r"\b(?:удален\w*|remote)\b")
_REMOTE_ACTION = re.compile(r"\b(?:доступ\w*|подключ\w*|управлен\w*|контрол\w*|поддержк\w*|access|control|desktop|support)\b")
_WORKSTATION = re.compile(r"\b(?:рабоч\w+\s+(?:стол\w*|станци\w*)|компьютер\w*|пк|desktops?|workstations?)\b")
_GUEST_UNIT = r"(?:компьютер\w*|пк|ноутбук\w*|рабоч\w+\s+станци\w*)"
_GUEST_PC = re.compile(rf"\b{_GUEST_UNIT}\b")
_GUEST_ACTION = re.compile(r"\b(?:запуск\w*|запуст\w*|созда\w*|настрои\w*)\b")
_GUEST_MENTION = re.compile(r"\b(?:гостев\w*|гость)\b")
_GUEST_EXCLUDED = re.compile(
    r"\b(?:облачн\w*|облак\w*|cloud|кластер\w*|проксмокс|восстанов\w*|"
    r"(?:на|для)\s+сервер\w*|серверн\w*\s+виртуализаци\w*)\b"
)
_GUEST_WINDOWS_PRODUCT = re.compile(
    r"\b(?:нуж(?:на|ен|но)|куп(?:ить|лю|ите)|приобрест\w*|закаж\w*|подбер\w*|покаж\w*)"
    r"\s+(?:лицензи\w*\s+)?windows\b"
)
_HOST_EDITION = r"(?:home|pro(?:fessional)?|enterprise|education|домашн\w*|профессиональн\w*|корпоративн\w*)"
_WINDOWS_DESKTOP = rf"windows(?:\s+(?:10|11))?(?:\s+{_HOST_EDITION})?"
_HOST_REFERENCE = (
    r"(?:(?:основн\w*|хостов\w*)\s+(?:ос|операционн\w+\s+систем\w*)"
    r"|(?:на\s+)?хост(?:е|а)?)"
)
_HOST_WINDOWS = re.compile(
    rf"\b(?:{_HOST_REFERENCE}\s*[:–—-]?\s+|{_GUEST_UNIT}\s+(?:(?:с|под|на)\s+(?:ос\s+)?)?)"
    rf"(?P<host>{_WINDOWS_DESKTOP})\b(?!\s+(?:server\b|\d))"
)
_HOST_ALTERNATIVE = re.compile(r"\s*(?:[,/]|(?:или|либо|и)\b)\s*(?:" + PLATFORM.pattern + r")")
_HOST_SHORT = re.compile(rf"windows\s+(?:10|11)\s+{_HOST_EDITION}")
_GUEST_DESCRIPTION = r"(?:гость|гостев\w*(?:\s+(?:операционн\w*\s+)?(?:ос|систем\w*|вм))?)"
_GUEST_PLATFORM = (
    rf"(?:{PLATFORM.pattern}|\b(?:debian|fedora|centos|opensuse|rhel)"
    r"(?:\s+\d{1,2}(?:\.\d{1,2}){0,2})?\b)(?:\s+lts\b)?"
)
_GUEST_PLATFORMS = rf"{_GUEST_PLATFORM}(?:(?:\s*,\s*|\s+и\s+){_GUEST_PLATFORM}){{0,3}}"
_GUEST_NAMED_OS = re.compile(
    rf"\b{_GUEST_DESCRIPTION}(?:\s+|\s*:\s*)(?P<after>{_GUEST_PLATFORMS})"
    rf"|(?P<before>{_GUEST_PLATFORMS})\s+как\s+{_GUEST_DESCRIPTION}\b"
)
_GUEST_SHORT = re.compile(rf"\b{_GUEST_DESCRIPTION}(?:\s+|\s*:\s*){_GUEST_PLATFORMS}")
_GUEST_COUNT = re.compile(
    rf"(?:[1-9]\d?|одн(?:а|у)|две|два|три|четыре|пять)\s+гостев\w*\s+(?:ос|систем\w*|вм)"
    r"(?:\s+одновременно)?"
)
_GUEST_WORD = re.compile(r"\b[a-z][a-z-]*\b")
_GUEST_PLATFORM_WORDS = {
    "windows", "server", "linux", "astra", "ubuntu", "macos", "android", "ios", "debian", "fedora",
    "centos", "opensuse", "rhel", "lts", "home", "pro", "professional", "enterprise", "education",
}
_GUEST_DISPLAY = {"macos": "macOS", "ios": "iOS", "centos": "CentOS", "opensuse": "openSUSE", "rhel": "RHEL"}
_GUEST_CLAUSE = re.compile(r"[!?;]|\.(?=\s|$)")
_REMOTE_TITLE = re.compile(r"\b(?:anydesk|удален\w+\s+(?:доступ\w*|управлен\w*)|remote\s+(?:desktop|access|control|support))\b")
_REMOTE_ADDON = re.compile(
    r"\b(?:custom\s+namespace|additional|remote\s+workers\s*\(bundle"
    r"|дополнительн\w+\s+(?:подключен\w*|сеанс\w*)|управляющ\w+\s+сервер\w*)\b"
)
_REMOTE_CONDITION = re.compile(
    r"\b(?:vpn|rdp|vnc|ssh|без\s+установки|без\s+(?:доступа\s+в\s+)?интернета|через\s+браузер\w*)\b"
)
_REMOTE_SCALE = re.compile(
    r"\b(?P<count>[1-9][0-9]{0,5}(?:[.,][0-9]+)?)\s+"
    r"(?:(?P<device>рабоч\w+\s+мест\w*|пк|компьютер\w*|workstations?)"
    r"|(?P<person>пользовател\w*|сотрудник\w*|users?)"
    r"|(?P<session>подключен\w*|сеанс\w*|connections?|sessions?))\b"
)
_NEGATED = re.compile(r"\b(?:без|не(?:\s+(?:нуж\w*|требу\w*|надо))?)\s+$")
_SECONDARY = re.compile(
    r"\b(?:дополнени\w*|плагин\w*|библиотек\w*|учебн\w*|обучени\w*|plm[ -]компонент\w*|add[ -]?on)\b"
    r"|\(\s*(?:(?:перекрестное|платное)\s+)?(?:обновлени\w*|продлени\w*|техподдержк\w*|upgrade|renewal)\b"
    r"|\(\s*подписка\s+на\s+обновлени\w*"
    r"|\b(?:upgrade\s+from|renewal\s+only|support\s+only)\b"
)
_LICENSE_TITLE = re.compile(r"\b(?:лицензи\w*|licen[cs]\w*)\b")
_UNIT = re.compile(
    r"(?<![\w.,])(?:(?P<maximum>до|не\s+более|up\s+to)\s+)?(?P<count>[1-9][0-9]{0,5})\s*"
    r"(?:(?P<host>хост(?:а|ов|ы)?|hosts?|физическ\w*\s+сервер\w*|physical\s+servers?)"
    r"|(?P<vm>вм|vms?|виртуальн\w*\s+машин\w*|virtual\s+machines?)"
    r"|(?P<cpu>cpus?(?!\s+(?:cores?|ядр\w*)\b)|процессор(?:а|ов|ы)?))\b"
)
_RANGE = re.compile(r"\b(?:от\s+[0-9]+\s+до\s+|[0-9]+\s*[-–—]\s*)(?=[0-9])")
_INEXACT = re.compile(r"\b(?:около|примерно|не\s+менее|более|свыше|от|more\s+than|at\s+least)\s+$")
_UNQUALIFIED_SERVERS = re.compile(r"\b([1-9][0-9]{0,5})\s+(?:сервер\w*|servers?)\b")
_UNIT_CLARIFICATION = re.compile(r"\b(?:уточнен\w*|то\s+есть|имею\s+в\s+виду)\b")
_NUMERIC_WORKLOAD = re.compile(
    r"\b[0-9]+\s*(?:вм|vms?|виртуальн\w*\s+машин\w*|virtual\s+machines?|"
    r"хост\w*|hosts?|(?:физическ\w*\s+)?сервер\w*|(?:physical\s+)?servers?|"
    r"cpus?|vcpus?|процессор\w*|сокет\w*|sockets?|яд[ер]\w*|cores?)\b"
    r"|\b(?:для|на|for)\s+[0-9]+\b"
)
_PLATFORMS = tuple(re.compile(pattern) for pattern in (
    r"\bproxmox\b", r"\b(?:vmware|esxi|vsphere)\b", r"\besxi\b", r"\bvsphere\b",
    r"\bhyper[ \-‐‑–—]?v\b", r"\bkvm\b", r"\b(?:arm[ -]?64|aarch64)\b",
))
_PLATFORM_FIELDS = {
    "операционная система", "поддерживаемые ос", "платформа", "архитектура",
    "поддерживаемая архитектура", "поддерживаемые платформы", "поддерживаемые гипервизоры", "гипервизор",
}
_PLATFORM_NO_BEFORE = re.compile(
    r"\b(?:не|без|без\s+поддержки|не\s+поддержива\w*|except|not|without(?:\s+support\s+for)?"
    r"|no\s+support\s+for|does\s+not\s+support)\s+$"
)
_PLATFORM_NO_AFTER = re.compile(r"^\s+(?:не\s+поддержива\w*|not\s+supported)\b")
_REMOTE_CATEGORIES = {
    "другие решения удаленного доступа",
    "российские решения удаленного доступа (импортозамещение)",
}


def _plain(value: object) -> str:
    return unicodedata.normalize("NFKC", value).casefold().replace("ё", "е").strip() if isinstance(value, str) else ""


def _stated(pattern: re.Pattern, text: str) -> bool:
    return any(not _NEGATED.search(text, 0, match.start()) for match in pattern.finditer(text))


def _scope(value: str) -> tuple[str, int, bool] | None:
    text = _plain(value)
    if _RANGE.search(text):
        return None
    found = set()
    for match in _UNIT.finditer(text):
        if _INEXACT.search(text, 0, match.start()) or _NEGATED.search(text, 0, match.start()):
            return None
        found.add((match.lastgroup, int(match["count"]), bool(match["maximum"])))
    if len(found) != 1:
        return None
    unit, count, maximum = found.pop()
    for generic in _UNQUALIFIED_SERVERS.finditer(text):
        if int(generic[1]) != count or not _UNIT_CLARIFICATION.search(text, generic.end()):
            return None
    return unit, count, maximum


def _platform_signs(pattern: re.Pattern, texts: list[str]) -> set[bool]:
    return {
        not (_PLATFORM_NO_BEFORE.search(text, 0, match.start())
             or _PLATFORM_NO_AFTER.search(text[match.end():]))
        for text in texts for match in pattern.finditer(text)
    }


def _remote_capacity(title: str, text: str) -> bool:
    text = _plain(text)
    requested = list(_REMOTE_SCALE.finditer(text))
    if not requested:
        return True
    supplied = list(_REMOTE_SCALE.finditer(title)) if _LICENSE_TITLE.search(title) else []
    if len(requested) != 1 or len(supplied) != 1 or _RANGE.search(text) or _RANGE.search(title):
        return False
    need, offer = requested[0], supplied[0]
    return (
        need.lastgroup == offer.lastgroup and need["count"].isdigit() and need["count"] == offer["count"]
        and not _INEXACT.search(text, 0, need.start()) and not _NEGATED.search(text, 0, need.start())
    )


@dataclass(frozen=True)
class Purpose:
    key: Literal["archive", "mechanical_cad", "vm_backup", "remote_access"]
    category: str
    query_terms: tuple[str, ...]

    def matches(self, row: Mapping) -> bool:
        category = _plain(row.get("category"))
        leaf = _plain(row.get("category_path")).rsplit("/", 1)[-1].strip()
        categories = {part for part in (category, leaf) if part}
        title = _plain(row.get("name"))
        allowed = _REMOTE_CATEGORIES if self.key == "remote_access" else {_plain(self.category)}
        if row.get("available") is False or len(categories) != 1 or not categories <= allowed or _SECONDARY.search(title):
            return False
        if self.key == "archive":
            return bool(_ARCHIVE_TITLE.search(title))
        if self.key == "mechanical_cad":
            return bool(_MECHANICAL.search(title) or _CAD_MARKER.search(title))
        if self.key == "remote_access":
            return bool(_REMOTE_TITLE.search(title) and not _REMOTE_ADDON.search(title))
        return bool(_BACKUP.search(title) and _VM.search(title))

    def requested_unit(self, text: str) -> str | None:
        scope = _scope(text) if self.key == "vm_backup" else None
        return scope[0] if scope else None

    def needs_unit_question(self, text: str) -> bool:
        return (
            self.key == "vm_backup" and bool(_NUMERIC_WORKLOAD.search(_plain(text)))
            and self.requested_unit(text) is None
        )

    def confirms_capacity(self, row: Mapping, text: str) -> bool:
        if self.key == "remote_access":
            return _remote_capacity(_plain(row.get("name")), text)
        if self.key != "vm_backup" or not _NUMERIC_WORKLOAD.search(_plain(text)):
            return True
        requested = _scope(text)
        title = _plain(row.get("name"))
        supplied = _scope(title) if _LICENSE_TITLE.search(title) and self.matches(row) else None
        if not requested or not supplied or requested[0] != supplied[0]:
            return False
        return requested[1] <= supplied[1] if supplied[2] else requested[1] == supplied[1]

    def confirms_platform_scope(self, row: Mapping, text: str) -> bool:
        requested = [_plain(text)]
        if self.key == "remote_access" and _REMOTE_CONDITION.search(requested[0]):
            return False
        evidence = [_plain(row.get("name"))]
        attrs = row.get("attrs")
        if isinstance(attrs, Mapping):
            evidence.extend(_plain(value) for key, value in attrs.items() if _plain(key) in _PLATFORM_FIELDS)
        for platform in _PLATFORMS:
            signs = _platform_signs(platform, requested)
            if signs and (signs != {True} or _platform_signs(platform, evidence) != {True}):
                return False
        return True


_PURPOSES = (
    Purpose("archive", "Архиваторы", ("архиваторы",)),
    Purpose("mechanical_cad", "Программы для машиностроения", ("программы для машиностроения", "механика")),
    Purpose(
        "vm_backup",
        "Программное обеспечение для резервного копирования",
        ("vm backup", "резервное копирование", "программное обеспечение для резервного копирования"),
    ),
    Purpose(
        "remote_access",
        "Другие решения удаленного доступа",
        ("удаленный доступ", "другие решения удаленного доступа", "решения удаленного доступа"),
    ),
)


def _purposes(text: str) -> tuple[Purpose, ...]:
    text = _plain(text)
    archive = _stated(_ARCHIVE, text) or (_stated(_ARCHIVE_ACTION, text) and _stated(_ARCHIVE_FORMAT, text))
    cad = _stated(_MECHANICAL, text) and _stated(_DESIGN, text) and _stated(_CAD_MARKER, text)
    vm_backup = _stated(_BACKUP, text) and _stated(_VM, text)
    remote = all(_stated(pattern, text) for pattern in (_REMOTE, _REMOTE_ACTION, _WORKSTATION))
    return tuple(purpose for purpose, stated in zip(_PURPOSES, (archive, cad, vm_backup, remote), strict=True) if stated)


def discover_purpose(text: str) -> Purpose | None:
    purposes = _purposes(text)
    return purposes[0] if len(purposes) == 1 else None


def purpose_conflict(text: str) -> bool:
    return len(_purposes(text)) > 1


def desktop_guest_detail(normalized_text: str) -> bool:
    """Recognize only short details attributable to an active desktop guest request."""
    text = _plain(normalized_text).rstrip(" .!?")
    return bool(_HOST_SHORT.fullmatch(text) or _HOST_WINDOWS.fullmatch(text)
                or _GUEST_SHORT.fullmatch(text) or _GUEST_COUNT.fullmatch(text))


def desktop_guest_question(normalized_text: str) -> str | None:
    """Clarify host and guests for local VM execution, without recommending an OS license."""
    text = _plain(normalized_text)
    if (SKU_REFERENCE.search(text) or _GUEST_WINDOWS_PRODUCT.search(text)
            or set(_GUEST_WORD.findall(text)) - _GUEST_PLATFORM_WORDS
            or _stated(_BACKUP, text) or _stated(_GUEST_EXCLUDED, text)
            or not all(_stated(pattern, text) for pattern in (_GUEST_PC, _GUEST_ACTION, _GUEST_MENTION))):
        return None
    hosts = list(_HOST_WINDOWS.finditer(text))
    if not hosts or any(_HOST_ALTERNATIVE.match(text, host.end()) for host in hosts):
        return None
    host = hosts[-1]["host"]
    for clause in _GUEST_CLAUSE.split(text):
        if _HOST_SHORT.fullmatch(clause.strip()):
            host = clause.strip()
    guest_systems = tuple(dict.fromkeys(
        match.group() for names in _GUEST_NAMED_OS.finditer(text)
        for match in re.finditer(_GUEST_PLATFORM, names["after"] or names["before"])
    ))

    questions = []
    if not re.search(_HOST_EDITION, host):
        if re.search(r"\b(?:10|11)\b", host):
            questions.append("Какая редакция Windows установлена на основном ПК — например, Home или Pro?")
        else:
            questions.append("Какая версия и редакция Windows установлена на основном ПК?")
    elif not re.search(r"\b(?:10|11)\b", host):
        questions.append("Какая версия Windows установлена на основном ПК?")

    if not guest_systems:
        questions.append("Какие гостевые ОС и их версии нужно запускать?")
    elif missing_versions := [name for name in guest_systems if not re.search(r"\d", name)]:
        names = ", ".join(_GUEST_DISPLAY.get(name, name.title()) for name in missing_versions if name != "linux")
        if names:
            questions.append(f"Какие версии {names} нужно запускать как гостевые ОС?")
        if "linux" in missing_versions:
            questions.append("Какой дистрибутив и версию Linux нужно запускать как гостевую ОС?")
    return " ".join(questions) or (
        "По указанным условиям подходящий гипервизор пока не подтверждён. "
        "Если знаете название или артикул гипервизора, укажите его для проверки."
    )
