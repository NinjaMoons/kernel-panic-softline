"""Explicit local backup needs require evidence of local storage and scope."""

import re


_LOCAL_ONLY = re.compile(
    r"\b(?:без\s+(?:(?:использовани\w*|доступ\w*)\s+(?:к\s+)?)?"
    r"(?:облак\w*|облачн\w*|saas|cloud)|не\s+(?:в\s+облак\w*|облачн\w*)|no\s+cloud)\b"
)
_FILE_WORKLOAD = re.compile(r"\b(?:файл\w*|папк\w*)\b")
_CLOUD_REQUEST = re.compile(
    r"\b(?:облачн\w*\s+(?:резервн\w*\s+копирован\w*|б[эе]кап\w*)|в\s+облак\w*)\b"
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


def cloud_requested(text: str) -> bool:
    return _CLOUD_REQUEST.search(text) is not None and not excludes_cloud(text)


def file_workload(text: str) -> bool:
    return _FILE_WORKLOAD.search(text) is not None


def single_file_workstation(text: str) -> bool:
    return (
        _WORKSTATION.search(text) is not None
        and _OTHER_SCOPE.search(text) is None
        and _NON_COMMERCIAL.search(text) is None
    )
