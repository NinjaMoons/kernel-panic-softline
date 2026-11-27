"""Explicit local backup needs require evidence of local storage and scope."""

import re
from collections.abc import Mapping


_LOCAL_ONLY = re.compile(
    r"\b(?:без\s+(?:(?:использовани\w*|доступ\w*)\s+(?:к\s+)?)?"
    r"(?:облак\w*|облачн\w*|saas|cloud)|не\s+(?:в\s+облак\w*|облачн\w*)|no\s+cloud|"
    r"никак\w*\s+обла(?:к|ч)\w*|только\s+локальн\w*|локальн\w*\s+(?:установ\w*|развертывани\w*)|"
    r"on[ -]?prem(?:ises)?|self[ -]?hosted)\b"
)
_FREE = re.compile(
    r"\b(?:только\s+бесплатн\w*|бесплатн\w*\s+(?:по|программ\w*|лицензи\w*|решени\w*)"
    r"|без\s+оплат\w*(?!\s+(?:доставк\w*|обновлени\w*|поддержк\w*))|only\s+free(?:ware)?)\b"
)
_TIME_SCOPE = re.compile(r"\b(?:\d+\s*(?:мес\w*|год\w*|лет)|на\s+год|бессрочн\w*)\b")
_FILE_WORKLOAD = re.compile(r"\b(?:файл\w*|папк\w*)\b")
_FOLDER_COPIES = re.compile(r"\b(?:копи[ийю]|копировани\w*)\s+папок\b")
_MAIL_OR_NAMED_BACKUP = re.compile(
    r"\b(?:почт\w*|писем|письм\w*|outlook|pst|imap|mailbox|exchange|"
    r"handy\s+backup|acronis|veeam|киберб[эе]кап|с\s+помощью|в\s+программе|через)\b"
)
_DISK_FAILURE = re.compile(
    r"\b(?:(?:сбо[йяе]|отказ\w*|поломк\w*)\s+(?:(?:жестк\w*|системн\w*)\s+)?(?:диск\w*|ssd)"
    r"|выход\w*\s+(?:(?:жестк\w*|системн\w*)\s+)?(?:диск\w*|ssd)\s+из\s+строя)\b"
)
_COPY_DENIED = re.compile(
    r"\bне\s+(?:(?:надо|нужн\w*|хочу|планирую)\s+)?(?:делать|создавать|создать|копировать|копи[ийю])\b"
    r"|\bбез\s+(?:резервн\w*\s+)?копий\b"
)
_CLOUD_REQUEST = re.compile(
    r"\b(?:облачн\w*\s+(?:резервн\w*\s+копирован\w*|б[эе]кап\w*)|в\s+облак\w*)\b"
)
_CLOUD_PURCHASE = re.compile(
    r"^(?:теперь\s+)?(?:подбер(?:ите|и)|подобрать|нужн(?:о|а))\s+"
    r"облачн\w*\s+(?:резервн\w*\s+копирован\w*|б[эе]кап\w*)\b"
)
_WORKSTATION = re.compile(r"\b(?:1|один|одного|одном)\s+(?:пк|компьютер\w*|рабоч\w*\s+мест\w*)\b")
_OTHER_SCOPE = re.compile(
    r"\b(?:сервер\w*|vm|вм|виртуальн\w*|nas|linux|macos|без\s+интернет\w*|офлайн|offline"
    r"|клонир\w*|(?:образ\w*|копир\w*)\s+систем\w*|баз\w*\s+данн\w*"
    r"|(?:[2-9]|[1-9]\d+)\s+(?:пк|компьютер\w*|сотрудник\w*|пользовател\w*|рабоч\w*\s+мест\w*))\b"
)
_NON_COMMERCIAL = re.compile(
    r"\b(?:дома|домашн\w*|частн\w*\s+лиц\w*|личн\w*\s+пользовани\w*|физлиц\w*"
    r"|некоммерческ\w*|образовательн\w*|госучрежден\w*)\b"
)
LOCAL_STORAGE_SOURCE = {
    "title": "Handy Backup Standard — локальное хранение и внешние диски",
    "url": "https://www.handybackup.net/handybackup-standard.shtml",
}


def excludes_cloud(text: str) -> bool:
    return _LOCAL_ONLY.search(text) is not None


def requires_free(text: str) -> bool:
    return _FREE.search(text) is not None


def mentions_duration(text: str) -> bool:
    return _TIME_SCOPE.search(text) is not None


def confirmed_free(row: Mapping) -> bool:
    attrs = row.get("attrs") or {}
    kind = str(attrs.get("Тип лицензии") or "").strip().casefold()
    return (row.get("available") is True and kind in {"бесплатная лицензия", "free license"}
            and re.fullmatch(r"0(?:[.,]0+)?", str(row.get("price"))) is not None)


def cloud_requested(text: str) -> bool:
    return _CLOUD_REQUEST.search(text) is not None and not excludes_cloud(text)


def starts_cloud_backup(text: str) -> bool:
    return _CLOUD_PURCHASE.match(text) is not None and not excludes_cloud(text)


def _folder_copies(text: str) -> bool:
    return bool(_FOLDER_COPIES.search(text) and not _MAIL_OR_NAMED_BACKUP.search(text))


def file_workload(text: str) -> bool:
    return bool(_FILE_WORKLOAD.search(text) or _folder_copies(text))


def folder_recovery_request(text: str) -> bool:
    return _folder_copies(text) and bool(_DISK_FAILURE.search(text) and not _COPY_DENIED.search(text))


def single_file_workstation(text: str) -> bool:
    return (
        _WORKSTATION.search(text) is not None
        and _OTHER_SCOPE.search(text) is None
        and _NON_COMMERCIAL.search(text) is None
    )
