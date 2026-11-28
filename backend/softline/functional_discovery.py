"""Resolve a stated software function only when product role, device and OS are independently supported."""
from dataclasses import dataclass
import re

from .license_facts import license_lifecycle


SOFTWARE_REQUEST = re.compile(r"\b(?:программ\w*|приложени\w*|утилит\w*|редактор\w*|инструмент\w*|софт\w*|подбер\w*|подбир\w*)\b")
SEEK = re.compile(r"\b(?:нуж\w*|ищ\w*|подбер\w*|подбир\w*|подобр\w*|посовет\w*|подскаж\w*|выбрать|выбира\w*|"
                  r"хочу\s+(?:купить|подобрать)|требуется|подыскив\w*)\b")
VIDEO = re.compile(r"\b(?:видео\w*|ролик\w*|клип\w*|фильм\w*)\b")
EDIT = re.compile(r"\b(?:[с]?монтир\w*|монтаж\w*|смонти\w*|скле\w*|нареза\w*|обрез\w*|соедин\w*|собра\w*|редактир\w*)\b")
RESTORE = re.compile(r"\b(?:восстанов\w*|верну\w*|извле\w*)\b")
FILE = re.compile(r"\b(?:файл\w*|сним\w*|фотограф\w*|фото|данн\w*|удален\w*)\b")
LOSS = re.compile(r"\b(?:удал\w*|стер\w*|потер\w*|пропа\w*|утраче\w*)\b")
DEVICES = {"ios": re.compile(r"\b(?:ios|iphone|ipad|айфон\w*|айпад\w*)\b"),
           "android": re.compile(r"\b(?:android|андроид\w*)\b")}
HOSTS = {"Windows": re.compile(r"\b(?:windows|виндовс)\b"), "macOS": re.compile(r"\b(?:macos|mac os|os x)\b"),
         "Linux": re.compile(r"\blinux\b")}
HOST_REPLY = re.compile(r"(?:(?:рабоч\w* |мой |наш )?(?:компьютер|пк|ноутбук|ос|система)\s+)?"
                        r"(?:(?:работает |работаем |работаю )?(?:на |под ))?(?:windows|виндовс|linux|mac\s?os|os x)[.!?]?")
NON_SOFTWARE = re.compile(r"\b(?:подрядчик\w*|исполнител\w*|монтаж[её]р\w*|персонал\w*|аксессуар\w*|оборудован\w*|"
                          r"мастер\w*|ремонт\w*|плагин\w*|эффект\w*|переход\w*|курс\w*|обучени\w*|sdk|кодек\w*)\b"
                          r"|\bа\s+не\b|\bне\s+(?:под|для|на|хочу|хотим|нуж\w*|ищ\w*|планир\w*|треб\w*)\b")
OTHER_CONSTRAINTS = re.compile(r"\d|[₽$€]|\b(?:бюджет\w*|бесплат\w*|рубл\w*|бессроч\w*|продлени\w*|"
                               r"пользовател\w*|устройств\w*|офлайн|облак\w*|реестр\w*|сервер\w*|корпоратив\w*|"
                               r"обязательн\w*|формат\w*|шифрован\w*|интеграц\w*|без|кроме|только|отдельн\w*\s+требован\w*)\b")
ANCILLARY = re.compile(r"\b(?:модул\w*|обуч\w*|плагин\w*|курс(?:ы|ов)?|дополн\w*|продлени\w*|техподдерж\w*|"
                       r"обновлени\w*|расширени\w*|аксессуар\w*|набор\s+эффектов|training|upgrade|renewal|"
                       r"maintenance|support|add[ -]?on|plug[ -]?ins?|toolkit|sdk|effects?|transitions?)\b")
VIDEO_TITLE = re.compile(r"\b(?:видеоредакт\w*|видеомонтаж\w*|video[ -]?edit\w*|movie[ -]?(?:edit\w*|maker))\b")
RECOVERY_TITLE = re.compile(r"\b(?:data[ -]+recovery|file[ -]+recovery|undelete|восстановлен\w*\s+(?:файл\w*|данн\w*))\b")


@dataclass
class Selection:
    requirements: str
    answer: str
    status: str
    rows: list


def discovery(catalog, message, state):
    text = message.casefold().replace("ё", "е").strip()
    if state.get("path") == "B" and state.get("clarification") == "scope" and HOST_REPLY.fullmatch(text):
        text = (state["requirements"] + ". " + text).strip()
    if (not SEEK.search(text) or not SOFTWARE_REQUEST.search(text)
            or NON_SOFTWARE.search(text) or OTHER_CONSTRAINTS.search(text)):
        return None
    editing = bool(VIDEO.search(text) and EDIT.search(text))
    recovery = bool(FILE.search(text) and RESTORE.search(text) and LOSS.search(text))
    if editing == recovery:
        return None
    targets = [name for name, pattern in DEVICES.items() if pattern.search(text)]
    if (editing and targets) or (recovery and len(targets) != 1):
        return None
    if recovery and not re.search(r"\b(?:с|со|из)\s+(?:(?:моего|своего|памяти|телефона|устройства|планшета)\s+){0,2}"
                                  + DEVICES[targets[0]].pattern, text):
        return None
    hosts = [name for name, pattern in HOSTS.items() if pattern.search(text)]
    if not hosts:
        return Selection(text, "На компьютере с какой операционной системой будете запускать программу?", "clarify", [])
    if len(hosts) != 1:
        return None
    host = hosts[0]
    if editing:
        category, title = "видеоредакторы", VIDEO_TITLE
        queries = ("video editor", "видеоредактор", "movie edit", "видеомонтаж")
    else:
        category, title = "программное обеспечение для восстановления данных", RECOVERY_TITLE
        queries = (f"{targets[0]} data recovery", f"{targets[0]} file recovery", f"{targets[0]} восстановление данных")

    def fits(row):
        name = str(row.get("name") or "").casefold()
        attrs = row.get("attrs") or {}
        os_field = str(attrs.get("Операционная система") or "").casefold()
        os_values = re.split(r"[,;/|]", os_field)
        if (row.get("available") is not True or str(row.get("category") or "").casefold() != category
                or not title.search(name) or not any(HOSTS[host].fullmatch(part.strip()) for part in os_values)
                or re.search(r"\b(?:не|без|кроме|except|unsupported|not)\b", os_field)
                or not str(row.get("url") or "").startswith("https://store.softline.ru/") or not row.get("source_revision")
                or license_lifecycle(row).kind != "new" or ANCILLARY.search(name + " " + str(attrs.get("Тип лицензии") or "").casefold())):
            return False
        return editing or DEVICES[targets[0]].search(name) is not None

    rows = {}
    for phrase in queries:
        for row in catalog.search(phrase, limit=3, diversify=True, accepts=fits):
            rows[row["offer_id"]] = row
        if len(rows) >= 3:
            break
    if not rows:
        return Selection(text, f"В каталоге не нашёл самостоятельную программу с подтверждённой поддержкой {host} для этой задачи.",
                         "unknown", [])
    use = "для видеомонтажа" if editing else f"для восстановления данных с {targets[0]}-устройств"
    answer = f"В каталоге есть самостоятельные программы {use}. В карточках указана поддержка {host}."
    if recovery:
        answer += " Возможность вернуть конкретные файлы зависит от состояния устройства и резервных копий."
    return Selection(text, answer, "results", list(rows.values())[:3])
