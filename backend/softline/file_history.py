"""Evidence and routing for file version recovery and future backup."""

import re
from collections.abc import Mapping


_FILE = re.compile(r"\b(?:файл\w*|папк\w*)\b")
_HISTORY = re.compile(
    r"\b(?:(?:предыдущ\w*|прошл\w*|стар\w*|вчераш\w*|прежн\w*|ранн\w*)\s+верс\w*"
    r"|истори\w*\s+верси\w*|версион\w*)\b"
)
_OPERATION = re.compile(r"\b(?:восстанов\w*|верн\w*|возвращ\w*|откат\w*|хран\w*|сохран\w*|копи\w*)\b")
_DELETION = re.compile(r"\b(?:удаленн\w*|удалил\w*|пропа(?:л[аои]?|ж\w*))\b")
_FUTURE = re.compile(r"\b(?:на\s+будущее|в\s+будущем|заранее)\b")
_PREVENTION = re.compile(r"\b(?:на\s+будущее|заранее|настро\w*|регулярн\w*|хран\w*)\b")
_INCIDENT = re.compile(r"\b(?:удалил\w*|пропал\w*|перезаписал\w*|после\s+сбоя|уже\s+потер\w*)\b")
_NO_COPY = re.compile(
    r"\b(?:без\s+(?:резервн\w+\s+)?копи\w*|нет\s+(?:готов\w+\s+|резервн\w+\s+)?копи\w*"
    r"|(?:готов\w+\s+|резервн\w+\s+)?копи\w*\s+нет|не\s+делал\w*\s+(?:резервн\w+\s+)?копи\w*)\b"
)
_HANDY_COPY = re.compile(
    r"(?:(?:да,?\s+)?(?:резервная\s+)?копия\s+(?:есть|сохранена|хранится)"
    r"|(?:резервную\s+)?копию\s+(?:делал[аи]?|сделал[аи]?|сохранил[аи]?))"
    r"\s+(?:в|через)\s+handy\s+backup"
)
_ONE_DEVICE = re.compile(r"\b(?:1|один|одного|одном)\s+(?:пк|компьютер\w*|рабоч\w+\s+мест\w*)\b")
_EXTRA_SCOPE = re.compile(
    r"\b(?:macos|linux|astra|ubuntu|windows\s+server|сервер\w*|нас|nas|облак\w*|onedrive|s3"
    r"|(?:[2-9]|[1-9]\d+)\s+(?:пк|компьютер\w*|рабоч\w+\s+мест\w*|сотрудник\w*|пользовател\w*))\b"
)
_MAIL_PROTECTION = re.compile(
    r"\b(?:защит\w*|безопасност\w*|антиспам\w*)\s+(?:\w+\s+){0,4}почт\w*\b"
    r"|\bпочт\w*\s+(?:\w+\s+){0,3}(?:защит\w*|антиспам\w*)\b"
)
_FILE_BACKUP = re.compile(r"\b(?:резервн\w+\s+копи\w*|б[эе]кап\w*|backup)\b")
_SEPARATE_GOALS = re.compile(r"\b(?:две\s+задачи|параллельно|отдельно|одновременно|и)\b")

FILE_HISTORY_SOURCES = (
    {
        "title": "Handy Backup Standard — назначение и системные требования",
        "url": "https://www.handybackup.net/handybackup-standard.shtml",
    },
    {
        "title": "Handy Backup — хранение нескольких версий резервной копии",
        "url": "https://www.handybackup.net/how-to/restore-data-with-version-backup.shtml",
    },
)
FILE_HISTORY_CONDITION = (
    "Handy Backup восстанавливает файл на выбранную дату, если до изменения была создана "
    "резервная копия и в настройках сохранялись предыдущие версии."
)
HANDY_RESTORE_STEPS = (
    "При создании задачи восстановления в Handy Backup проверьте список доступных версий. "
    "Выберите копию за нужную дату, если она есть в списке. Если прошлые версии не сохранялись, "
    "восстановление на эту дату не подтверждено."
)


def requested(text: str) -> bool:
    return bool(_FILE.search(text) and _OPERATION.search(text) and (_HISTORY.search(text) or _DELETION.search(text)))


def separate_goals(text: str) -> bool:
    return bool(_MAIL_PROTECTION.search(text) and _FILE_BACKUP.search(text) and _FILE.search(text) and _SEPARATE_GOALS.search(text))


def mentions_handy_copy(text: str) -> bool:
    return _HANDY_COPY.fullmatch(text.rstrip(" .!?")) is not None


def guidance(text: str, has_platform: bool, headcount: bool) -> tuple[str, str] | None:
    if _NO_COPY.search(text):
        return (
            "Без сохранённой копии восстановление нужной версии не подтверждено. "
            "Проверьте историю версий в исходном хранилище или корзину, если файл удалён. "
            "В каком приложении или хранилище находился файл?",
            "unknown",
        )
    if not _FUTURE.search(text) and (_INCIDENT.search(text) or not _PREVENTION.search(text)):
        return (
            "Если сбой уже произошёл, сначала проверьте, есть ли копия или история версий на нужную дату. "
            "Какой программой или хранилищем вы пользовались? Если настраиваете резервирование на будущее, "
            "уточните систему и число компьютеров.",
            "clarify",
        )
    if not has_platform or (not headcount and not _ONE_DEVICE.search(text) and not _EXTRA_SCOPE.search(text)):
        return ("На какой ОС и скольких компьютерах нужно хранить предыдущие версии файлов?", "clarify")
    if _EXTRA_SCOPE.search(text) or not _ONE_DEVICE.search(text) or headcount:
        return (
            "Для этой среды и числа компьютеров пока не подтверждена подходящая редакция "
            "с хранением нескольких версий копий. Уточните, где находятся файлы и сколько компьютеров нужно резервировать.",
            "unknown",
        )
    return None


def matches_standard(row: Mapping) -> bool:
    attrs = row.get("attrs")
    if not isinstance(attrs, Mapping) or row.get("available") is not True:
        return False
    return (
        row.get("vendor") == "Новософт"
        and row.get("vendor_code") == "HBS"
        and "handy backup" in str(row.get("name", "")).casefold()
        and re.fullmatch(r"https://store\.softline\.ru/novosoft/hbs-\d+/", str(row.get("url") or "")) is not None
        and attrs.get("Тип лицензии") == "Полная версия"
    )

