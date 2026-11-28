"""Bounded catalog consultation. User state contains IDs and requirements, never product facts."""

from __future__ import annotations

import html
import re
from collections.abc import Callable, Iterable, Mapping
from decimal import Decimal, InvalidOperation
from typing import Any, Protocol
from urllib.parse import urlsplit

from . import backup_scope, discovery_goals, family_choice, file_history, functional_discovery
from . import license_devices, mail_scope, pdf_scope, photo_editing, platform_amendment
from .accounting_family import AccountingRequest, accounting_request, matches_primary
from .budget import BUDGET, budget_amount, unresolved_price_cap
from .commercial import after_sale_decision, card_attribute, commercial_policy
from .cal_scope import catalog_cal_scope, requested_cal_scope
from .candidate_reference import ordinal_reference
from .catalog_comparison import (
    ComparisonChoice, ComparisonRequest, PairStep, check_purchase_pair, compare_catalog_facts,
    comparison_choice, comparison_positions, pair_followup, purchase_actions,
    resolve_license_choice, resolve_new_license_seats, retain_compared_offers,
)
from .knowledge import personal_subscription_case, store_policy
from .license_facts import license_lifecycle, lifecycle_intent, purchase_term, purchase_term_reply, renewal_expiry
from .mail_scope import MAIL_SERVER
from .office_family import office_family_detail, office_family_question, office_home_edition, office_home_windows_request
from .purpose import desktop_guest_detail, desktop_guest_question, discover_purpose, purpose_conflict
from .quote import catalog_display_price
from .recovery import title_has_name
from .name_keyboard import confirmable_search
from .references import PLATFORM, SKU_CORRECTION, SKU_REFERENCE
from .scientific import (
    SCIENTIFIC_PRODUCT_NAME, SCIENTIFIC_SOURCES, confirms_license_duration,
    discover_scientific_purpose, requested_license_duration,
)
from .windows_family import (
    WindowsDesktopRequest, desktop_windows_conflicts, merge_windows_desktop, windows_desktop_matches, windows_desktop_reply,
    windows_desktop_request, windows_family, windows_server_release_reply, windows_use_case,
)


Offer = dict[str, Any]


class SearchCatalog(Protocol):
    def search(
        self, text: str, *, limit: int = 8, diversify: bool = False,
        accepts: Callable[[Offer], bool] | None = None,
    ) -> list[Offer]: ...

    def get(self, offer_id: str) -> Offer | None: ...


WORD = re.compile(r"[a-zа-яё0-9]+", re.I)
COUNT = re.compile(r"\b(\d{1,6})\s*(?:сотрудник\w*|пользовател\w*|рабоч\w*\s+мест\w*)\b")
NEGATED_COUNT = re.compile(r"\b(?:не|без)\s+(?:на\s+)?" + COUNT.pattern)
COUNT_QUESTION = "Уточните, на сколько пользователей или рабочих мест нужна лицензия."
LICENSE_QUESTION = "Уточните, нужна первичная лицензия или продление действующей."
_MDAEMON = re.compile(r"\bmdaemon(?:\s+messaging\s+server)?\b")
_MDAEMON_OTHER = re.compile(r"\b(?:activesync|outlook|connector|securitygateway|antivirus)\b")
_MAIL_ALLOW_LARGER = re.compile(r"\b(?:подойдет|готов\w*\s+рассмотреть|можно)\s+(?:ближайш\w*\s+)?больш\w+\s+пакет\w*\b")
_MAIL_DENY_LARGER = re.compile(r"\b(?:не\s+подойдет|не\s+нуж\w*|без)\s+(?:ближайш\w*\s+)?больш\w+\s+пакет\w*\b")
_MAIL_TERM = re.compile(r"\b(?:срок\w*|на\s+(?:год|полгода|\d+\s+(?:год\w*|мес\w*|лет)))\b")
_MAIL_SHORT_NEW = re.compile(r"(?:(?:нужн\w*|хотим|хочу|давайте)\s+)?(?:новая|первичная)")
_MAIL_SCOPE_WORDS = re.compile(
    r"\b(?:а|тогда|давайте|хочу|хотим|нужн\w*|надо|еще|уже|пока|она|он|"
    r"новая|первичная|действующ\w*|существующ\w*|текущ\w*|просрочен\w*|"
    r"истек\w*|действу\w*|законч\w*|лицензи\w*|подписк\w*|срок\w*|"
    r"не|и|на|для|под)\b"
)
_MAIL_BUY = re.compile(r"\b(?:купит\w*|приобрест\w*|покупк\w*)\b")
_OWNED_SUPPORT = re.compile(r"\b(?:техподдержк\w*|техническ\w*\s+поддержк\w*)\b")
_ALREADY_OWNED = re.compile(r"\b(?:у\s+(?:нас|меня)\s+(?:уже\s+)?есть|уже\s+(?:куплен\w*|купил\w*|приобретен\w*|установлен\w*))\b")
LICENSE_LABELS = {"new": "первичная лицензия", "renewal": "продление лицензии"}
LICENSE_SEARCH_HINTS = {"new": "полная версия", "renewal": "продление"}
EXISTING_LICENSE_CONTEXT = re.compile(
    r"\bу (?:меня|нас)\s+(?:уже\s+)?есть\s+"
    r"(?:(?:действующ\w*|существующ\w*)\s+)?лицензи\w*(?:\s+на этот продукт)?\b"
)
LICENSE_REQUESTS = {
    "new": re.compile(
        r"\b(?:(?:нов\w*|первичн\w*|перв(?:ая|ую|ой))\s+(?:базов\w*\s+)?лицензи\w*"
        r"|первичн\w*\s+(?:покупк\w*|приобретен\w*)|впервые|в первый раз)\b"
    ),
    "renewal": re.compile(
        r"\b(?:продлени\w*|продлит(?:ь|е)|продлева\w*)"
        r"(?:\s+(?:(?:действующ\w*|текущ\w*|существующ\w*)\s+)?(?:лицензи\w*|подписк\w*))?\b"
    ),
}
PLATFORM_REQUIREMENT = re.compile(
    r"\b(?:для|под|на|только|совместим\w*\s+с|поддержк\w*|поддержива\w*(?:\s+ли)?)"
    r"\s+(?:ос\s+)?(" + PLATFORM.pattern + ")"
)
_PACKAGE_BUDGET = re.compile(
    r"\b(?:на|за|для)\s+(?:(?:весь|целый)\s+(?:пакет|комплект)|всю\s+лицензию)\b"
)
_PER_DEVICE_BUDGET = re.compile(r"\b(?:на|за)\s+(?:один\s+пк|одно\s+устройство)\b")
DISCOVERY = re.compile(
    r"\b(?:подбер\w*|подобр\w*|ищ\w*|посовет\w*|порекоменду\w*|аналог\w*|не знаю)\b"
)
DOMESTIC = re.compile(r"российск\w*|отечественн\w*|реестр\w*\s+(?:по|программ)")
NOISE = re.compile(
    r"\b(?:а|и|у|есть|ли|для|на|по|из|в|к|он|она|его|него|это|этого|этот|мне|мы|нам|"
    r"что[- ]нибудь|кое[- ]что|что|теперь|про|об|о|когда|подробнее|пожалуйста|подскаж\w*|"
    r"покаж\w*|посмотр\w*|расскаж\w*|найд\w*|ищ\w*|посовет\w*|подбер\w*|подобр\w*|"
    r"интересу\w*|хоч\w*|нуж\w*|сколько|стоит|куп\w*|покуп\w*|какие|какая|какой|"
    r"каково|какова|какое|узна\w*|работает|работают|указан\w*|рассчитан\w*|рабоч\w*\s+мест\w*|"
    r"цен[аыуе]|стоимост\w*|налич\w*|продукт\w*|решени\w*|программ\w*|"
    r"лицензи\w*|верси\w*|редакци\w*|артикул\w*|тип|вариант\w*|"
    r"позиц(?:ия|ии|ию|ий)|каталог\w*|именно|"
    r"поддержива\w*|поддержк\w*|совместим\w*|такая|такой|характеристик\w*|"
    r"достав\w*|постав\w*|получу|срок\w*|действу\w*|пользовател\w*|доступ[енна]+)\b"
)

ANTIVIRUS = re.compile(r"\b(?:антивирус\w*|antivirus|anti-virus)\b")
PROTECTION = re.compile(r"\b(?:защит\w*|безопасност\w*|security)\b")
DOCUMENTS = re.compile(r"\b(?:документооборот\w*|сэд|эдо)\b")
BACKUP = re.compile(r"\b(?:резервн\w*\s+копирован\w*|(?:кибер)?б[эе]кап\w*|backup)\b")
TOPICS = (
    (re.compile(r"\b(?:почт\w*|email|e-mail|mail)\b"), ("почтовый сервер", "почта", "mail")),
    (re.compile(r"\b(?:файл\w*|file\w*)\b"), ("файл", "file")),
    (ANTIVIRUS, ("антивирус", "antivirus")),
    (PROTECTION, ("защита", "security")),
    (DOCUMENTS, ("документооборот", "ЭДО", "СЭД")),
    (BACKUP, ("резервное копирование", "backup")),
    (re.compile(r"\b(?:график\w*|дизайн\w*|изображен\w*|graphics)\b"), ("графика", "редактор изображений")),
    (re.compile(r"\b(?:виртуализаци\w*|virtualization)\b"), ("виртуализация", "virtualization")),
)
FACTS = (
    ("domestic", DOMESTIC, re.compile(r"реестр|страна происхождения|российск")),
    ("delivery", re.compile(r"достав|постав|получу"), re.compile(r"доставк|срок поставк")),
    ("price", re.compile(r"цен[аыуе]|сколько.*стоит|стоимост|прайс"), re.compile(r"$^")),
    ("availability", re.compile(r"наличи|доступ[енна]|доступност|в продаже"), re.compile(r"$^")),
    (
        "platform",
        re.compile(r"совместим|поддержива|поддержк|системн\w* требовани|работает.*(?:windows|linux|macos)"),
        re.compile(r"совместим|системн\w* требовани|платформ|(?:^|\s)ос(?:$|\s)|операционн"),
    ),
    (
        "license",
        re.compile(r"лиценз|подписк|пользовател|развертыван|разв[её]ртыван|рабоч\w* мест|срок\w* действ"),
        re.compile(r"лиценз|подписк|пользовател|развертыван|рабоч\w* мест|срок"),
    ),
    ("version", re.compile(r"версии?|версия|редакци|издани"), re.compile(r"верси|редакци|издани")),
)
FACT_QUESTION = re.compile(r"\?|\b(?:сколько|каков\w*|какие|какая|какой|есть ли|уточните|подскаж\w*)\b")
LICENSE_SEATS = re.compile(r"пользовател|рабоч\w* мест")
SEAT_RANGE = re.compile(r"от\s+([1-9]\d{0,5})\s+до\s+([1-9]\d{0,5})")
SEAT_CAPACITY_KEY = re.compile(
    r"(?:^|\b(?:количество|кол-во|к-во|число|лимит)\s+(?:одновременных\s+)?)"
    r"(?:пользовател\w*|рабоч\w*\s+мест\w*)(?:\s+до)?$"
)
LICENSE_TERM = re.compile(r"срок|период\w* подписк")
ASK_LICENSE_TERM = re.compile(r"срок\w*\s+(?:действ|лицензи|подписк)|на какой срок|действует|на (?:год|месяц)")
LICENSE_KIND_FIELD = re.compile(r"(?:тип|вид|модель)\s+(?:лицензи|подписк)")
VERSION_PLACEHOLDER = {"лицензия", "продление", "подписка", "полная версия"}
MAX_CANDIDATES = 6
MISSING_VALUES = {
    "-", "–", "—", "нет данных", "н/д", "n/a", "null",
    "не указано", "не определено", "другое или отсутствует",
}
EDITION = re.compile(r"\b(?:standard|std|professional|pro|enterprise|business|edition|редакция)\b")
NO_CAL = re.compile(r"\bбез\s+cal\b")
_WINDOWS_CAL_YEAR = re.compile(r"\bwindows\s+server\s+(20[0-9]{2})\b")
_WINDOWS_CAL_MARKER = re.compile(r"\bcal\b")
_REMOTE_DESKTOP_CAL = re.compile(r"\b(?:rds|remote\s+desktop|удаленн\w*\s+рабоч\w*\s+стол\w*)\b")
BASE_LICENSE = re.compile(r"\bбазов\w*\s+лицензи\w*(?:\s+сервер[ау])?\b")
SEPARATE_CAL = re.compile(r"\bотдельн\w*\s+лицензи\w*\s+(?=cal\b)")
CLIENT_LICENSE = re.compile(r"\bcal\b|клиентск\w+\s+лицензи")
ADD_ON = re.compile(r"\bactivesync\b|модул\w*\s+расширени")
EXACT_ITEM = re.compile(r"\b(?:артикул\w*|sku|код товара|код позиции|именно\s+(?:товар|позици\w*|продукт|модел\w*|редакци\w*))\b")
PROPERTY_ASK = re.compile(
    r"\b(?:как(?:ая|ой|ое|ую|ие|их|им|ими|ов\w*)|сколько|как долго|на какой срок|"
    r"подскаж\w*|уточните|назовите|скажите)\b"
)
PROPERTY_DIRECTIVE = re.compile(
    r"\b(?:отправьте|пришлите|сообщите|напишите|покажите|укажите|посмотрите|прочитайте)"
    r"(?:,?\s+пожалуйста,?)?\s+$"
)
PROPERTY_INFO_NEED = re.compile(
    r"\b(?:нуж(?:ен|на|но|ны)|требуется)\s+(?:перечень|список|значение|сведения\s+о)\s+$"
)
PROPERTY_SUPPORTED_OS_LIST = re.compile(
    r"\b(перечень|список)(?:\s*:\s*|\s+)(?:официально\s+)?поддерживаем(?:ые|ых)\s+$"
)
PROPERTY_TERM_NEED = re.compile(r"\bнуж(?:ен|на)\s+$")
PROPERTY_GREETING = re.compile(
    r"^(?:здравствуйте|приветствую|добр(?:ый\s+(?:день|вечер)|ое\s+утро))"
    r"(?:\s*[,!.]+\s*|[ \t]*\n\s*)"
)
PROPERTY_FIELD_LOOKUP = re.compile(
    r"\bчто(?:\s+в (?:карточке|каталоге|записи))?\s+(?:указано|записано|написано)"
    r"(?:\s+в (?:карточке|каталоге|записи))?\s+в\s+(?:поле|атрибуте|графе)\s*[«\"“]?\s*$"
)
REFERENCED_EDITION = re.compile(
    r"\b(?:эт(?:а|ой|у)|(?:данн|указанн|выбранн|текущ)(?:ая|ой|ую))\s+"
    r"(?:верси(?:я|и|ю|ей)|редакци(?:я|и|ю|ей))\b"
    r"(?=\s*(?:,?\s*(?:по|с)\s*)?[.!?]?$"
    r"|\s+(?:работа(?:ет|ют)|поддержива\w*|совместим\w*|подход\w*|запуска\w*)\b)"
)
OTHER_PROPERTY_SCOPE = re.compile(
    r"\b(?:и|или|либо|но|не|без|ключ\w*|активаци\w*|активир\w*|перенос\w*|перенест\w*|"
    r"возврат\w*|вернуть|цен\w*|стоимост\w*|стоит|бюджет\w*|достав\w*|оплат\w*|скача\w*|"
    r"куп\w*|покуп\w*|пользовател\w*|устройств\w*|сервер\w*|редакци\w*|верси\w*|"
    r"гостев\w*|хост\w*|системн\w*\s+требован\w*)\b"
    r"|\b(?:на (?:электронную )?почту|по (?:электронной )?почте|(?:на|по) e-?mail"
    r"|в (?:telegram|телеграм\w*|whats\s*app|ватсап\w*|мессенджер\w*))\b"
    r"|\b[\w.+-]+@[\w.-]+\.[a-z]{2,}\b"
    r"|[.!?]\s+\S|;"
)
DURATION_NOUN = r"(?:срок\w*|период\w*|длительност\w*|продолжительност\w*)"
EXACT_CATALOG_FIELDS = (
    ("Операционная система", re.compile(r"\b(?:ос|операционн\w*\s+систем\w*)\b")),
    ("Срок действия", re.compile(
        r"\b(?:" + DURATION_NOUN + r"\s+(?:(?:самой|этой|данной|указанной)\s+)?"
        r"(?:действ\w*|лицензи\w*|подписк\w*)|"
        r"(?:как долго|на (?:какой срок|сколько)|сколько\s+(?:времен\w*|длит\w*|действ\w*))"
        r"\b[^.!?;]*\b(?:лицензи\w*|подписк\w*))\b"
    )),
)
_SELECTED_CARD_REFERENCE = re.compile(
    r"\b(?:эт(?:а|ой|у|от|ого|ом)|(?:данн|выбранн|текущ|указанн)(?:ая|ой|ую|ый|ого|ом))\s+"
    r"(?:верси\w*|редакци\w*|позици\w*|карточк\w*|товар\w*|продукт\w*)\b"
)
_SELECTED_CATALOG_WORDS = re.compile(
    r"\b(?:а|и|или|либо|не|без|только|лишь|с|со|в|у|по|от|до|под|для|на|из|ли|ее|она|оно|он|"
    r"эт(?:а|ой|у|от|ого|ом)|(?:данн|выбранн|текущ|указанн)(?:ая|ой|ую|ый|ого|ом)|"
    r"как\w*|что|сколько|когда|времен\w*|долго|пожалуйста|будет|именно|"
    r"подскаж\w*|уточните|скажите|назовите|сообщите|покажите|укажите|"
    r"есть|записан\w*|указан\w*|написан\w*|значени\w*|поле|атрибут\w*|содерж\w*|"
    r"поддерж\w*|совместим\w*|работа\w*|запуска\w*|подойд\w*|подход\w*|"
    r"перечень|список|ос|операционн\w*|систем\w*|"
    r"срок\w*|период\w*|длительност\w*|продолжительност\w*|действ\w*|"
    r"рассчитан\w*|лицензи\w*|подписк\w*|верси\w*|редакци\w*|"
    r"цен\w*|стоит\w*|стоимост\w*|гаранти\w*|техническ\w*|акци\w*|скидк\w*|"
    r"моей|нашей|активированн\w*|дат\w*|окончани\w*|истеч\w*|истека\w*|остаток|остал\w*)\b"
)
_SELECTED_SCOPE_AMBIGUITY = re.compile(r"\b(?:не|без|только|лишь|или|либо)\b")
_SELECTED_PLATFORM_QUESTION = re.compile(r"\b(?:совместим\w*|работа\w*|поддерж\w*|подойд\w*|подход\w*|запуска\w*)\b")
_SELECTED_PLATFORM_SHORTHAND = re.compile(PLATFORM.pattern + r"\s+(?:и|или|либо)\s+\d{1,2}(?:\.\d{1,2}){0,2}\b")
_SELECTED_DURATION = re.compile(r"\b" + DURATION_NOUN + r"\b")
_CATALOG_PLATFORM_TARGET = re.compile(r"\bwindows\s+\d{3,4}\b|" + PLATFORM.pattern)
_CATALOG_PLATFORM_ALTERNATIVES = re.compile(
    PLATFORM.pattern + r"\s*(?:(?:или|либо|до|(?:и\s+)?(?:новее|выше))\b|[-–—]\s*\d)"
    r"|\b(?:от|начиная\s+с)\s+" + PLATFORM.pattern
)
_CATALOG_PLATFORM_NEGATION = re.compile(
    r"\b(?:не|без)\s+(?:(?:работа\w*|поддерж\w*|совместим\w*|только|ниже|выше|раньше)\s+)?"
    r"(?:(?:на|для|под|в|с)\s+)?" + PLATFORM.pattern
)
_TRANSFER_LICENSE = re.compile(r"\b(?:перенос\w*|перенес\w*|перенест\w*|перепривяз\w*|перепривяж\w*)\b")
_LICENSE_ENTITLEMENT = re.compile(r"\b(?:лицензи\w*|подписк\w*|активаци\w*|ключ\w*)\b")
_INCLUDED_ENTITLEMENT = re.compile(
    r"\b(?:включ\w*|вход\w*|предусмотр\w*|предоставл\w*|бесплат\w*)\b"
)
_TECH_SUPPORT = re.compile(r"\b(?:техподдерж\w*|техническ\w+\s+поддерж\w*)\b")
_UPDATES = re.compile(r"\bобновл\w*\b")
_SELECTED_EDITION_FIELDS = (
    ("Версия", re.compile(r"\bверси\w*\b")),
    ("Редакция", re.compile(r"\bредакци\w*\b")),
)
PROMOTION_DURATION = re.compile(
    r"\b(?:" + DURATION_NOUN + r"\s+(?:действ\w*\s+)?|действу\w*\s+)"
    r"(?:акци\w*|скид\w*|промо\w*|купон\w*)\b"
)
SUPPORT_DURATION = re.compile(
    r"\b" + DURATION_NOUN + r"\s+(?:действ\w*\s+)?(?:гаранти\w*|(?:техническ\w*\s+)?поддержк\w*)\b"
)
PERSONAL_LICENSE_DURATION = re.compile(
    r"\b" + DURATION_NOUN + r"\s+(?:действ\w*\s+)?(?:моей|нашей|активированн\w*)\s+(?:лицензи\w*|подписк\w*)\b"
)
EXPIRATION_QUESTION = re.compile(
    r"\b(?:дат\w*\s+окончани\w*|когда\s+(?:законч\w*|заканчива\w*|истеч\w*|истека\w*)"
    r"|до (?:какой дат\w*|какого числ\w*)|остаток\s+срок\w*|сколько\b[^.!?;]{0,45}\bостал\w*)\b"
)
LICENSE_DURATION_SUBJECT = re.compile(r"\b(?:лицензи\w*|подписк\w*|срок\w*\s+действ\w*)\b")
REJECT_ITEM_BEFORE = re.compile(
    r"\b(?:без|исключи\w*|не\s+(?:нуж\w*|хоч\w*|берите|предлага\w*))"
    r"(?:\s+(?:этот|этого|именно|товар|позици\w*)){0,3}\s*$"
)
REJECT_ITEM_AFTER = re.compile(r"^\s*,?\s*не\s+(?:нуж\w*|подход\w*|предлага\w*|бер\w*)\b")
NAMED_SPAN = re.compile(
    r"(?<![\w@./-])[a-z][a-z0-9]*(?:[ \t]+(?:[a-z][a-z0-9]*|\d{1,4}(?:\.\d{1,2}){0,2})){1,8}\b"
)
PLATFORM_CONTEXT = re.compile(r"\b(?:для|под|на|совместим\w*\s+с)\s+(?:ос\s+)?$")
VM_HOST_CONTEXT = re.compile(r"\b(?:хост\w*|гостев\w+)\b")
GUEST_PLATFORM = re.compile(r"\bгостев\w*\s+(?:систем\w*|ос)\s+" + PLATFORM.pattern)
HOSTED_BACKUP = re.compile(r"\b(?:облачн\w*|cloud)\b")
ALTERNATIVE = r"(?:аналог\w*|альтернатив\w*|замен\w*)"
ASK_ALTERNATIVE = re.compile(
    r"\b(?:подойдет|подойдут|рассмотрю|рассмотрим|предложите|подберите|есть ли|можно)\s+"
    r"(?:также\s+)?" + ALTERNATIVE + r"\b"
)
DECLINE_ALTERNATIVE = re.compile(
    r"\b(?:без|никаких|не(?:\s+\w+)?)\s+" + ALTERNATIVE + r"\b|\b" + ALTERNATIVE + r"\b[^.!?]{0,30}\bне\b"
)
SOFTWARE_ONLY = re.compile(r"\b(?:программ[ауы]|программное обеспечение|софт)\b")
MAIL_PACKAGE_COUNT = re.compile(
    r"(?:^|[,;(])\s*(?:(?:лицензи\w*\s+)?(?:на|для|до|не более)\s+|"
    r"(?:от\s+)?[1-9]\d{0,5}\s*(?:до|[-–—])\s*)?"
    + COUNT.pattern + r"(?=\s*(?:[,;)]|$))"
)
GENERIC_NEED = re.compile(r"\b(?:сервер\w*|клиент\w*|электронн\w*|систем\w*|"
                          r"редактор\w*|обработк\w*|по|служб\w*|копировани\w*)\b")
TURN_CHANGE = re.compile(r"^(?:а\s+)?(?:теперь|вместо этого|другая задача)\b[\s,:.]+")
_DISCOVERY_USER_CLAUSE = re.compile(r"(?:\b(?:не|без)\s+)?(?:\b(?:для|на)\s+)?" + COUNT.pattern)
DISCOVERY_CONSTRAINTS = (
    (COUNT, _DISCOVERY_USER_CLAUSE),
    (BUDGET, BUDGET),
    (PLATFORM, re.compile(r"(?:\b(?:для|под|на|только|и|или|ос)\s+)*" + PLATFORM.pattern)),
)
_DISCOVERY_DEVICE_CLAUSE = re.compile(r"(?:\b(?:для|на)\s+)?" + license_devices.DEVICE_COUNT.pattern)
_GENERIC_ANTIVIRUS_NEED = re.compile(
    r"^(?:(?:мне|нам)\s+)?(?:нуж\w*|подбер\w*|подобр\w*|посовет\w*|ищ\w*)\s+"
    r"антивирус\w*\s+(?:для|на|под)\b"
)
_DESKTOP_DEVICE_SCOPE = re.compile(r"\b(?:пк|компьютер\w*|pcs?|computers?)\b")
_NON_DESKTOP_DEVICE_SCOPE = re.compile(
    r"\b(?:сервер\w*|server\w*|android|ios|андроид\w*|мобильн\w*|смартфон\w*|планшет\w*)\b"
)
_SHARED_PLATFORM_REPLY = re.compile(
    r"(?:у\s+нас\s+|используем\s+|работаем\s+на\s+|(?:для|под|на)\s+)?"
    r"(" + PLATFORM.pattern + r")[.!?]?"
)
_PLATFORM_CORRECTION_PREFIX = re.compile(r"^(?:а\s+)?(?:точнее|уточню)\b[\s,:]+")
CONSTRAINT_CONNECTORS = re.compile(r"\b(?:а|на|для|под|только|ос|и|или|не|без)\b")


def _clean(value: str) -> str:
    return value.casefold().replace("ё", "е")


def _words(value: str) -> str:
    return " ".join(WORD.findall(_clean(value)))


def _short(value: object, length: int = 320) -> str:
    return value.strip()[:length] if isinstance(value, str) else ""


def _source_url(value: object) -> str | None:
    url = _short(value, 2500)
    if any(char.isspace() or ord(char) < 32 for char in url):
        return None
    try:
        parsed = urlsplit(url)
        if parsed.scheme in {"http", "https"} and parsed.hostname and parsed.username is None:
            return url
    except ValueError:
        return None
    return None


def _plain(value: object, length: int = 1200) -> str:
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", _short(value, length))).split())


def _fact(value: object, length: int) -> str:
    text = _plain(value, length)
    return "" if _clean(text) in MISSING_VALUES else text


def _reversed_seat_range(value: str) -> bool:
    limits = SEAT_RANGE.fullmatch(_clean(value))
    return bool(limits and int(limits[1]) > int(limits[2]))


def _attrs(offer: Mapping[str, Any], *, filter_invalid_capacity: bool = False) -> dict[str, str]:
    raw = offer.get("attrs")
    if not isinstance(raw, Mapping):
        return {}
    values = {}
    for key, value in raw.items():
        label = _plain(key, 120)
        capacity = filter_invalid_capacity and SEAT_CAPACITY_KEY.search(_clean(label))
        if isinstance(value, (tuple, list)):
            value = ", ".join(dict.fromkeys(
                text for item in value if (text := _fact(item, 160))
                and not (capacity and _reversed_seat_range(text))
            ))
        if isinstance(value, (int, float)):
            value = str(value)
        text = _fact(value, 500)
        if label and text and not (capacity and _reversed_seat_range(text)):
            values[label] = text
        if len(values) == 32:
            break
    return values


def _view(offer: Mapping[str, Any]) -> Offer:
    price = offer.get("price")
    available = offer.get("available")
    license_type = license_lifecycle(offer)
    if isinstance(available, str) and available in {"true", "false"}:
        available = available == "true"
    return {
        "offer_id": _short(offer.get("offer_id"), 128),
        "name": _plain(offer.get("name"), 320),
        "url": _source_url(offer.get("url")),
        "vendor": _plain(offer.get("vendor"), 120) or None,
        "category": _plain(offer.get("category"), 160) or None,
        "description": _plain(offer.get("description"), 750) or None,
        "attrs": _attrs(offer, filter_invalid_capacity=True),
        "family": _plain(offer.get("family"), 120) or None,
        "version": _fact(offer.get("version"), 120) or None,
        "price": _short(str(price), 40) if price is not None else None,
        "currency": _short(offer.get("currency"), 12) or None,
        "display_price": catalog_display_price(offer),
        "available": available if isinstance(available, bool) else None,
        "license_evidence": (
            {"kind": license_type.kind, "locator": license_type.locator, "value": _fact(license_type.value, 250)}
            if license_type.kind in LICENSE_LABELS else None
        ),
    }


def _state(raw: Mapping[str, Any] | None) -> dict[str, Any]:
    raw = raw if isinstance(raw, Mapping) else {}
    ids = raw.get("candidate_ids")
    ids = ids if isinstance(ids, list) else []
    result = {
        "path": raw.get("path") if raw.get("path") in ("A", "B", "C") else "A",
        "query": _short(raw.get("query"), 320),
        "requirements": _short(raw.get("requirements"), 700),
        "clarification": _short(raw.get("clarification"), 24),
        "license_kind": raw.get("license_kind") if raw.get("license_kind") in ("new", "renewal") else None,
        "mail_seats": raw["mail_seats"] if type(raw.get("mail_seats")) is int and 1 <= raw["mail_seats"] <= 999999 else None,
        "device_personal": raw.get("device_personal") is True,
        "device_count": raw["device_count"] if type(raw.get("device_count")) is int and 1 <= raw["device_count"] <= 999999 else None,
        "candidate_ids": [value for i in ids[:MAX_CANDIDATES] if (value := _short(i, 128))],
        "selected_offer_id": None,
    }
    selected = _short(raw.get("selected_offer_id"), 128)
    if selected and selected in result["candidate_ids"]:
        result["selected_offer_id"] = selected
    compared = raw.get("compared_offers")
    if result["clarification"] == "catalog_compare" and isinstance(compared, Mapping):
        if kept := retain_compared_offers(compared, result["candidate_ids"]):
            result["compared_offers"] = kept
    if pending := discovery_goals.retained(raw.get("deferred_goals")):
        result["deferred_goals"] = pending
    if result["clarification"] == "family_choice" and (choice := family_choice.retained(raw.get("family_choice"))):
        result["family_choice"] = choice
    if raw.get("mail_expiry") in ("active", "expired"):
        result["mail_expiry"] = raw["mail_expiry"]
    if type(raw.get("cal_year")) is int and 2000 <= raw["cal_year"] <= 2099:
        result["cal_year"] = raw["cal_year"]
    return result


def _result(
    answer: str, state: dict[str, Any], path: str, status: str, offers: Iterable[Offer] = (),
    *, documentation: Iterable[Mapping[str, str]] = (),
) -> dict[str, Any]:
    rows = [(_view(row), row.get("source_revision") or row.get("revision")) for row in offers]
    sources = [
        {"offer_id": view["offer_id"], "url": view["url"], "revision": revision}
        for view, revision in rows
    ]
    result = {
        "answer": answer,
        "state": state,
        "offers": [view for view, _ in rows],
        "sources": sources,
        "status": status,
        "path": path,
    }
    if links := list(documentation):
        result["documentation"] = links
    return result


def _comparison_pair(catalog: SearchCatalog, offer_ids: list[str]) -> tuple[list[Offer], list[dict]] | None:
    if offer_ids[0] == offer_ids[1]:
        return None
    rows = []
    sources = []
    for offer_id in offer_ids:
        row = catalog.get(offer_id)
        if row is None or row.get("offer_id") != offer_id:
            return None
        url = _source_url(row.get("url"))
        revision = row.get("source_revision") or row.get("revision")
        if not url or not _plain(row.get("name"), 320) or not isinstance(revision, str) or not revision.strip():
            return None
        rows.append(row)
        sources.append({"offer_id": offer_id, "url": url, "revision": revision})
    return (rows, sources) if sources[0]["revision"] == sources[1]["revision"] else None


def _compare_candidates(catalog: SearchCatalog, state: dict[str, Any], request: ComparisonRequest) -> dict[str, Any]:
    state.update(clarification="catalog_compare", selected_offer_id=None)
    state.pop("compared_offers", None)
    if request.price_requested:
        return _result("Для сравнения цен уточните срок и единицу лицензирования. Цену можно посмотреть в карточке каждой позиции.",
                       state, "C", "clarify")
    if request.positions is None:
        return _result("Укажите номера двух разных позиций из текущей подборки. Можно сравнить тип лицензии, редакцию, версию, срок, ОС и наличие.",
                       state, "C", "clarify")
    offer_ids = [state["candidate_ids"][position - 1] for position in request.positions]
    pair = _comparison_pair(catalog, offer_ids) if all(state["candidate_ids"].count(ref) == 1 for ref in offer_ids) else None
    if pair is None:
        return _result("Не удалось подтвердить обе позиции в одной версии каталога. Обновите подборку и повторите сравнение.",
                       state, "C", "unknown")
    rows, sources = pair
    facts = compare_catalog_facts(*(_view(row) for row in rows), labels=request.labels)
    fields = [
        {"label": fact.label, "left": fact.left, "right": fact.right}
        for fact in facts if request.labels or fact.left is not None or fact.right is not None
    ]
    options = [{"position": position, "name": _plain(row["name"], 320)} for position, row in zip(request.positions, rows)]
    has_facts = any(field["left"] is not None or field["right"] is not None for field in fields)
    title = "Сравнение по данным каталога." if has_facts else "Для этих позиций запрошенные сведения в каталоге не подтверждены."
    lines = [title, *(f"{option['position']}. {option['name']}" for option in options)]
    lines.extend(f"{field['label']}: {field['left'] or 'не подтверждено'} / {field['right'] or 'не подтверждено'}."
                 for field in fields)
    result = _result("\n".join(lines), state, "C", "answered" if has_facts else "unknown")
    state["compared_offers"] = {"offer_ids": offer_ids, "revision": sources[0]["revision"]}
    result.update(sources=sources, comparison={"options": options, "fields": fields})
    if not request.labels and (actions := purchase_actions(rows)):
        result["actions"] = actions
    return result


def _answer_comparison_choice(catalog: SearchCatalog, state: dict[str, Any], choice: ComparisonChoice) -> dict[str, Any]:
    state.update(clarification="catalog_compare", selected_offer_id=None)
    compared = state.get("compared_offers")
    if not compared:
        return _result("Сначала сравните две позиции из текущей подборки.", state, "C", "clarify")
    # Changing the requested condition invalidates the preceding offer to open a card.
    compared.pop("pending_choice", None)
    compared.pop("seat_count", None)
    if choice.criterion == "pair_ambiguous":
        return _result("Уточните оба условия вместе: новая лицензия и число пользователей. "
                       "Вариант с «или» или с отрицанием не доказывает оба условия, поэтому карточка не открывается.",
                       state, "C", "clarify")
    if choice.criterion in {"ambiguous", "unsupported"}:
        return _result("Какое условие проверить для этих двух вариантов? Укажите конкретную ОС, "
                       "тип покупки, число пользователей или устройств.", state, "C", "clarify")
    pair = _comparison_pair(catalog, compared["offer_ids"])
    if pair is None or pair[1][0]["revision"] != compared["revision"]:
        state.pop("compared_offers", None)
        state["candidate_ids"] = []
        return _result("Подборка относится к прежней версии каталога. Обновите её перед проверкой условий.",
                       state, "C", "unknown")
    rows, sources = pair
    positions = [state["candidate_ids"].index(row["offer_id"]) + 1 for row in rows]
    if choice.criterion == "new_seats" and type(choice.target) is int:
        outcome = resolve_new_license_seats(
            catalog, choice.target, compared["offer_ids"], compared["revision"], positions, rows,
        )
        return _publish_pair(state, outcome, sources)
    if choice.criterion == "license_kind" and choice.target in ("new", "renewal"):
        outcome = resolve_license_choice(catalog, choice.target, compared["offer_ids"], compared["revision"],
                                         positions, rows)
        return _publish_pair(state, outcome, sources)
    if choice.criterion in {"seats", "devices"}:
        checked = check_purchase_pair(catalog, choice, compared["offer_ids"], compared["revision"], positions)
        if checked is None:
            state.pop("compared_offers", None)
            state["candidate_ids"] = []
            return _result("Каталог изменился во время проверки. Обновите подборку.", state, "C", "unknown")
        answer, status, field_sources, actions = checked
        result = _result(answer, state, "C", status)
        result["sources"] = [*sources, *field_sources]
        if actions:
            result["actions"] = actions
        return result
    if choice.criterion == "platform" and choice.target:
        label = f"ОС {choice.target}"
        matches = [_documented_catalog_platform(row, choice.target) for row in rows]
    else:
        label = "продление просроченной подписки"
        matches = [renewal_expiry(row).kind == "expired" for row in rows]
    confirmed = [position for position, matches_condition in zip(positions, matches) if matches_condition]
    if len(confirmed) == 2:
        answer = f"В каталоге условие «{label}» подтверждено для вариантов {positions[0]} и {positions[1]}."
    elif confirmed:
        other = positions[1] if matches[0] else positions[0]
        answer = f"В каталоге условие «{label}» подтверждено у варианта {confirmed[0]}. Для варианта {other} условие не подтверждено."
    else:
        answer = f"В каталоге недостаточно сведений об условии «{label}» для обеих позиций."
    result = _result(answer, state, "C", "answered" if confirmed else "unknown")
    result["sources"] = sources
    return result


def _publish_pair(state: dict[str, Any], outcome, card_sources) -> dict[str, Any]:
    if outcome.reset_catalog:
        state.pop("compared_offers", None)
        state["candidate_ids"] = []
        state["selected_offer_id"] = None
        return _result(outcome.answer, state, "C", outcome.status)
    compared = {
        "offer_ids": list(state["compared_offers"]["offer_ids"]),
        "revision": state["compared_offers"]["revision"],
    }
    if type(outcome.seats) is int:
        compared["seat_count"] = outcome.seats
    if outcome.pending is not None and not outcome.clear_pending:
        compared["pending_choice"] = dict(outcome.pending)
    state["compared_offers"] = compared
    selected = outcome.selected_offer_id
    state["selected_offer_id"] = selected if isinstance(selected, str) and selected in state["candidate_ids"] else None
    offers = [outcome.offer] if outcome.offer is not None else ()
    result = _result(outcome.answer, state, "C", outcome.status, offers)
    visible = list(card_sources)
    if outcome.focus_offer_id:
        visible = [source for source in visible if source.get("offer_id") == outcome.focus_offer_id]
    result["sources"] = [*result["sources"], *outcome.field_sources] if offers else [*visible, *outcome.field_sources]
    if outcome.actions:
        result["actions"] = [dict(action) for action in outcome.actions]
    return result


def _answer_saved_pair(catalog: SearchCatalog, state: dict[str, Any], step) -> dict[str, Any]:
    state.update(clarification="catalog_compare", selected_offer_id=None)
    compared = state.get("compared_offers")
    if not compared:
        return _result("Сначала сравните две позиции из текущей подборки.", state, "C", "clarify")
    pair = _comparison_pair(catalog, compared["offer_ids"])
    if pair is None or pair[1][0]["revision"] != compared["revision"]:
        state.pop("compared_offers", None)
        state["candidate_ids"] = []
        return _result("Подборка относится к прежней версии каталога. Обновите её перед проверкой условий.",
                       state, "C", "unknown")
    rows, sources = pair
    positions = [state["candidate_ids"].index(row["offer_id"]) + 1 for row in rows]
    pending = compared.get("pending_choice") or {}
    if pending.get("kind") in ("new", "renewal"):
        outcome = resolve_license_choice(catalog, pending["kind"], compared["offer_ids"], compared["revision"],
                                         positions, rows, step=step, pending=pending)
        return _publish_pair(state, outcome, sources)
    outcome = resolve_new_license_seats(
        catalog, compared.get("seat_count"), compared["offer_ids"], compared["revision"], positions, rows,
        step=step, pending=compared.get("pending_choice"),
    )
    return _publish_pair(state, outcome, sources)


def _query(text: str, *, named_product: bool = False) -> str:
    text = _clean(text)
    platform_words = PLATFORM_REQUIREMENT if named_product else PLATFORM
    for pattern in (COUNT, license_devices.DEVICE_COUNT, BUDGET, DOMESTIC, platform_words):
        text = pattern.sub(" ", text)
    if named_product and NO_CAL.search(text):
        text = BASE_LICENSE.sub(" ", text)
    if named_product:
        text = SEPARATE_CAL.sub(" ", text)
    text = re.sub(r"\bне знаю\b", " ", text)
    return _words(NOISE.sub(" ", text))[:250]


def _catalog_text(row: Mapping[str, Any], *, with_description: bool = False) -> str:
    keys = ["name", "vendor", "model", "category", "family", "offer_id", "vendor_code"]
    if with_description:
        keys.append("description")
    return _clean(" ".join(_plain(row.get(key)) for key in keys) + " " + " ".join(_attrs(row).values()))


def requires_exact_item(text: str) -> bool:
    return bool(
        (EXACT_ITEM.search(text) or SKU_REFERENCE.search(text))
        and (not ASK_ALTERNATIVE.search(text) or DECLINE_ALTERNATIVE.search(text))
    )


def _outside_catalog_duration(text: str) -> str | None:
    if PROMOTION_DURATION.search(text):
        return "срок акции или скидки"
    if SUPPORT_DURATION.search(text):
        return "срок гарантии или поддержки"
    if PERSONAL_LICENSE_DURATION.search(text):
        return "срок конкретной лицензии"
    if EXPIRATION_QUESTION.search(text) and LICENSE_DURATION_SUBJECT.search(text):
        return "дата окончания или оставшийся срок лицензии"
    return None


def _exact_catalog_field(text: str) -> str | None:
    text = PROPERTY_GREETING.sub("", text, count=1)
    references = list(SKU_REFERENCE.finditer(text))
    if len(references) != 1 or not requires_exact_item(text):
        return None
    reference = references[0]
    # A deictic edition points at the explicitly identified card, even if the
    # message does not name its version. Check the prefix too, as the reference
    # can appear between the edition and the rest of the question.
    prefix = REFERENCED_EDITION.sub(" ", text[:reference.start()])
    wording = prefix + " " + text[reference.end():]
    wording = REFERENCED_EDITION.sub(" ", wording)
    if (
        OTHER_PROPERTY_SCOPE.search(wording) or PLATFORM.search(wording) or _outside_catalog_duration(wording)
    ):
        return None
    fields = [(label, match) for label, pattern in EXACT_CATALOG_FIELDS if (match := pattern.search(wording))]
    if len(fields) != 1:
        return None
    label, match = fields[0]
    prefix = wording[:match.start()]
    info_prefix = PROPERTY_SUPPORTED_OS_LIST.sub(r"\1 ", prefix) if label == "Операционная система" else prefix
    if (
        PROPERTY_ASK.search(wording) or PROPERTY_DIRECTIVE.search(prefix)
        or PROPERTY_FIELD_LOOKUP.search(prefix) or PROPERTY_INFO_NEED.search(info_prefix)
        or (label == "Срок действия" and PROPERTY_TERM_NEED.search(prefix))
    ):
        return label
    return None


def _selected_catalog_fact(text: str) -> tuple[str, str | tuple[str, ...]] | None:
    if requires_exact_item(text):
        return None
    text = PROPERTY_GREETING.sub("", text, count=1)
    if re.search(r"[.!?]\s+\S|;", text) or not (
        FACT_QUESTION.search(text) or PROPERTY_ASK.search(text)
    ):
        return None
    wording = _SELECTED_CARD_REFERENCE.sub(" ", text)
    scope = _SELECTED_PLATFORM_SHORTHAND.sub(" ", wording)
    if _words(_SELECTED_CATALOG_WORDS.sub(" ", PLATFORM.sub(" ", scope))):
        return None
    if outside := _outside_catalog_duration(text):
        return "outside", outside
    platforms = tuple(dict.fromkeys(PLATFORM.findall(wording)))
    price_question = FACTS[2][1].search(wording)
    if scope != wording or len(platforms) > 1 or _SELECTED_SCOPE_AMBIGUITY.search(wording):
        return "clarify", ""
    if platforms and price_question:
        kind = "price_platform" if _SELECTED_PLATFORM_QUESTION.search(wording) else "different_platform"
        return kind, platforms[0]
    if platforms and not _SELECTED_PLATFORM_QUESTION.search(wording):
        return None
    fields = [label for label, pattern in (*EXACT_CATALOG_FIELDS, *_SELECTED_EDITION_FIELDS) if pattern.search(wording)]
    if "Срок действия" not in fields and _SELECTED_DURATION.search(wording) and LICENSE_DURATION_SUBJECT.search(wording):
        fields.append("Срок действия")
    # Asking whether one named OS is supported is narrower than listing every OS.
    if platforms and "Операционная система" in fields:
        fields.remove("Операционная система")
    if not fields and not platforms:
        return None
    if platforms and fields:
        return "clarify", ""
    if len(fields) > 1 or (fields and price_question):
        return "fields", (("Цена",) if price_question else ()) + tuple(fields)
    return ("platform", platforms[0]) if platforms else ("field", fields[0])


def _conflicting_windows_fact(offer: Offer, state: dict[str, Any]) -> dict[str, Any]:
    view = _view(offer)
    fields = [f'«{label}» — {view["attrs"][label]}' for label in ("Операционная система", "Версия", "Редакция")
              if view["attrs"].get(label)]
    details = ". ".join([f'Название — {view["name"]}', *fields])
    answer = "Сведения в записи Windows расходятся. " + details + ". Совместимость и редакцию нужно подтвердить."
    scope = {**state, "path": "C", "clarification": "selected_catalog_fact", "selected_offer_id": None, "candidate_ids": []}
    result = _result(answer, scope, "C", "unknown")
    revision = offer.get("source_revision") or offer.get("revision")
    if view["url"] and revision:
        result["sources"] = [{"offer_id": view["offer_id"], "url": view["url"], "revision": revision}]
    return result


def _answer_selected_catalog_fact(
    catalog: SearchCatalog, state: dict[str, Any], offer_id: str,
    question: tuple[str, str | tuple[str, ...]],
) -> dict[str, Any]:
    offer = catalog.get(offer_id)
    state["clarification"] = "selected_catalog_fact"
    if offer is None or _short(offer.get("offer_id"), 128) != offer_id:
        state.update(selected_offer_id=None, candidate_ids=[])
        return _result("Выбранная позиция больше не подтверждается в каталоге. Уточните артикул.", state, "C", "unknown")
    state["selected_offer_id"] = offer_id
    kind, target = question
    relevant_identity = kind in {"platform", "price_platform", "different_platform"} or any(
        label in {"Операционная система", "Версия", "Редакция"} for label in (target if isinstance(target, tuple) else (target,))
    )
    if relevant_identity and desktop_windows_conflicts(offer):
        return _conflicting_windows_fact(offer, state)
    if kind == "clarify":
        return _result("Вы спрашиваете о выбранной позиции или о другой версии? Уточните один параметр.", state, "C", "clarify")
    view = _view(offer)
    if kind == "outside":
        return _result(f'В записи каталога нет подтверждения для этого вопроса: {target}.', state, "C", "unknown")
    has_source = view["url"] and (offer.get("source_revision") or offer.get("revision"))
    if kind == "different_platform":
        return _result(f"Уточните артикул версии для {target}. Цена выбранной позиции к ней не привязана.",
                       state, "C", "clarify")
    if kind in {"platform", "price_platform"}:
        if _documented_catalog_platform(offer, target):
            answer = f'{view["name"]}. По записи каталога. Поддерживаемая ОС — {target}.'
            if kind == "price_platform":
                prices = _proven_fields(offer, "price", FACTS[2][2])
                if not prices:
                    return _result(answer + " Цена в фиде не подтверждена.", state, "C", "unknown", [offer])
                answer += f" Цена по каталогу — {prices[0]}."
            return _result(answer, state, "C", "answered", [offer])
        return _result(f'В записи каталога не подтверждена совместимость выбранной позиции с {target}.', state, "C", "unknown")
    labels = target if isinstance(target, tuple) else (target,)
    confirmed, missing = [], []
    version_anchor = None
    for label in labels:
        value = view["attrs"].get(label)
        if label == "Цена":
            prices = _proven_fields(offer, "price", FACTS[2][2])
            value = prices[0] if prices else None
        if label == "Версия" and value and view["version"] and _clean(view["version"]) != _clean(value):
            value = None
        elif (labels == ("Версия",) and not value and view["version"]
              and _clean(view["version"]) not in VERSION_PLACEHOLDER):
            from .enrichment_sources import build_anchor
            anchor = build_anchor(offer, "/version")
            manifest = getattr(catalog, "manifest", None)
            if (anchor and anchor.value == view["version"] and callable(manifest)
                    and anchor.evidence.revision == manifest().get("revision")):
                version_anchor = anchor
                value = anchor.value
        if value and has_source and (label not in {"Версия", "Редакция"} or _clean(value) not in VERSION_PLACEHOLDER):
            confirmed.append(f"{label} — {value.rstrip('.')}.")
        else:
            missing.append("срок действия лицензии" if label == "Срок действия" else f'поле «{label}»')
    answer = f'{view["name"]}. По записи каталога. ' + " ".join(confirmed) if confirmed else ""
    if missing:
        answer = (answer + " " if answer else "") + f"В записи каталога не подтверждено: {', '.join(missing)}."
    result = _result(answer, state, "C", "unknown" if missing else "answered", [offer] if has_source else ())
    if version_anchor is not None and result["sources"]:
        result["sources"][0].update(locator=version_anchor.evidence.locator, value=version_anchor.value,
                                    content_sha256=version_anchor.evidence.content_sha256)
    return result


def _unclear_item(text: str) -> bool:
    references = list(SKU_REFERENCE.finditer(text))
    return len({match[1].rstrip(".") for match in references}) > 1 or any(
        REJECT_ITEM_BEFORE.search(text[:match.start()])
        or REJECT_ITEM_AFTER.search(text[match.end():])
        for match in references
    )


def _named_spans(text: str) -> tuple[list[str], bool]:
    phrases = []
    rejected = False
    # Remove only recognized requirements so a seat count is not read as a title version.
    text = BUDGET.sub(" ", license_devices.DEVICE_COUNT.sub(" ", COUNT.sub(" ", text)))
    for match in NAMED_SPAN.finditer(text):
        candidate = _words(match[0])
        prefix, suffix = text[:match.start()], text[match.end():]
        if re.match(r"[ \t]+[a-z0-9]", suffix):
            continue
        if REJECT_ITEM_BEFORE.search(prefix) or REJECT_ITEM_AFTER.search(suffix):
            rejected = True
            continue
        if PLATFORM.search(candidate) and PLATFORM_CONTEXT.search(prefix):
            continue
        if candidate not in phrases:
            phrases.append(candidate)
        if len(phrases) == 3:
            break
    return phrases, rejected


def _exact_catalog_title(offer: Offer, name: str) -> bool:
    # Parenthesized license labels can separate an edition from its product name.
    title = re.sub(
        r"\(\s*(?:лицензия|license)\s+(standard|professional|pro|enterprise|business|ultimate)\s*\)",
        r" \1 ", _short(offer.get("name")), flags=re.I,
    )
    return title_has_name(offer, name.split()) or title_has_name({**offer, "name": title}, name.split())


def _agrees_with_reference(offer: Offer, text: str) -> bool:
    reference = SKU_REFERENCE.search(text)
    if reference and reference[1].rstrip(".") not in {
        _clean(_short(offer.get(key), 128)) for key in ("offer_id", "vendor_code")
    }:
        return False
    names, _ = _named_spans(SKU_REFERENCE.sub(" ", text))
    return all(_exact_catalog_title(offer, name) for name in names if not PLATFORM.fullmatch(name))


def _known(catalog: SearchCatalog, message: str, query: str, *, limit: int = MAX_CANDIDATES) -> tuple[list[Offer], bool]:
    direct = _short(message, 128)
    code = re.fullmatch(r"(?:артикул\s+)?([\w./+-]{1,128})", direct, re.I)
    exact = catalog.get(code[1]) if code else None
    if exact:
        return [exact], False
    normalized = _clean(message)
    if requires_exact_item(normalized) and (reference := SKU_REFERENCE.search(normalized)):
        sku = reference[1].rstrip(".")
        rows = catalog.search(sku, limit=limit)
        return [
            row for row in rows
            if sku in {_clean(_short(row.get(key), 128)) for key in ("offer_id", "vendor_code")}
        ], False
    if not query:
        return [], False
    found = catalog.search(query, limit=limit)
    named_os = PLATFORM.search(query)
    if named_os:
        return [row for row in found if _named_platform_product(row, query)], False
    if found:
        return found, False
    family_query = _words(EDITION.sub(" ", query))
    if family_query and family_query != query:
        return catalog.search(family_query, limit=MAX_CANDIDATES), True
    return [], False


def _named_platform_product(row: Offer, query: str) -> bool:
    name = _clean(row["name"])
    if PLATFORM_REQUIREMENT.search(name):
        return False
    return _matches_title(row, query)


def _matches_title(row: Offer, query: str) -> bool:
    titles = _words(" ".join(_short(row.get(field)) for field in ("name", "vendor"))).split()
    return all(
        any(word == term or (len(term) >= 3 and word.startswith(term)) for word in titles)
        for term in query.split()
    )


def _proven_fields(offer: Mapping[str, Any], field: str, keys: re.Pattern) -> list[str]:
    view = _view(offer)
    if field == "price":
        if view["display_price"] is None:
            return []
        return [f'{view["price"]} {view["currency"]}']
    if field == "availability":
        flag = view["available"]
        if flag is None:
            return []
        state = "доступна" if flag else "недоступна"
        return [f"в фиде позиция помечена как {state}. Актуальный остаток и срок уточняются по карточке"]
    matched = {name: value for name, value in view["attrs"].items() if keys.search(_clean(name))}
    if field == "version":
        matched = {name: value for name, value in matched.items() if _clean(value) not in VERSION_PLACEHOLDER}
        version = view["version"]
        if version and _clean(version) not in VERSION_PLACEHOLDER:
            explicit_versions = {_clean(value) for name, value in matched.items() if _clean(name) == "версия"}
            if explicit_versions and explicit_versions != {_clean(version)}:
                return []
            if not any(_clean(value) == _clean(version) for value in matched.values()):
                matched = {"Версия": version, **matched}
    values = [f"{name} — {value}" for name, value in matched.items()]
    return list(dict.fromkeys(values))[:4]


def _documented_catalog_platform(offer: Offer, platform: str) -> bool:
    if desktop_windows_conflicts(offer):
        return False
    attrs = _attrs(offer)
    label = "Операционная система"
    evidence = attrs.get(label)
    if not evidence or not _source_url(offer.get("url")) or not (offer.get("source_revision") or offer.get("revision")):
        return False
    if platform == "windows":
        evidence = re.sub(r"\bwindows\s+server(?:\s+20\d{2})?\b", " ", _clean(evidence))
    return _supports_platform({"attrs": {label: evidence}}, platform) and _supports_platform(offer, platform)


def _catalog_platform_wording(offer: Offer, text: str, query: str) -> str:
    wording = SKU_REFERENCE.sub(" ", text)
    # A platform name inside the verified product title identifies the product.
    if query and PLATFORM.search(query) and _exact_catalog_title(offer, query):
        wording = wording.replace(query, " ", 1)
    return wording


def _ambiguous_catalog_platform(wording: str) -> bool:
    return any(pattern.search(wording) for pattern in (
        _CATALOG_PLATFORM_ALTERNATIVES, _CATALOG_PLATFORM_NEGATION, _SELECTED_PLATFORM_SHORTHAND,
    ))


def _exact_sku_platform_ask(text: str) -> bool:
    if not requires_exact_item(text) or not SKU_REFERENCE.search(text):
        return False
    wording = SKU_REFERENCE.sub(" ", text)
    return bool(
        _CATALOG_PLATFORM_TARGET.search(wording)
        and (_SELECTED_PLATFORM_QUESTION.search(wording) or _ambiguous_catalog_platform(wording))
    )


def _catalog_price_scope(offer: Offer, text: str, query: str) -> tuple[str, ...]:
    """Return the OS constraints for which this price cannot be shown."""
    if not FACTS[2][1].search(text):
        return ()
    wording = _catalog_platform_wording(offer, text, query)
    platforms = tuple(dict.fromkeys(_CATALOG_PLATFORM_TARGET.findall(wording)))
    if _ambiguous_catalog_platform(wording):
        return platforms
    return tuple(platform for platform in platforms if not _documented_catalog_platform(offer, platform))


def _blocked_catalog_price(
    state: dict[str, Any], text: str, platforms: tuple[str, ...],
) -> dict[str, Any]:
    state["clarification"] = "selected_catalog_fact"
    fields = ["совместимость с " + ", ".join(platforms), "цена"]
    if FACTS[-1][1].search(text):
        fields.append("версия")
    return _result(
        "Для указанных условий в записи каталога не подтверждены: "
        + ", ".join(fields) + ". Уточните нужную ОС или артикул.",
        state, "C", "unknown",
    )


def _catalog_entitlement_questions(text: str) -> tuple[str, ...]:
    names = []
    if _TRANSFER_LICENSE.search(text) and _LICENSE_ENTITLEMENT.search(text):
        names.append("перенос лицензии или активации")
    if _INCLUDED_ENTITLEMENT.search(text):
        if _UPDATES.search(text):
            names.append("обновления в составе лицензии")
        if _TECH_SUPPORT.search(text):
            names.append("техническая поддержка в составе лицензии")
    return tuple(names)


def _unconfirmed_catalog_entitlements(state: dict[str, Any], entitlements: tuple[str, ...]) -> dict[str, Any]:
    state["clarification"] = "selected_catalog_fact"
    return _result(
        "В записи каталога по этой позиции не подтверждены: "
        + "; ".join(entitlements) + ". Условия уточните в Softline Store.",
        state, "C", "unknown",
    )


def _answer_question(
    message: str, state: dict[str, Any], offer: Offer, *, exact_field: str | None = None, catalog=None,
) -> dict[str, Any]:
    from .version_term import explain_rules_version

    result = _answer_card_fields(message, state, offer, exact_field=exact_field)
    if catalog is not None:
        explain_rules_version(catalog, message, result)
    return result


def _answer_card_fields(
    message: str, state: dict[str, Any], offer: Offer, *, exact_field: str | None = None,
) -> dict[str, Any]:
    text = _clean(message)
    if (exact_field == "Операционная система" or PLATFORM.search(text) or
            any(pattern.search(text) for key, pattern, _ in FACTS if key in {"platform", "version"})):
        if desktop_windows_conflicts(offer):
            return _conflicting_windows_fact(offer, state)
    if budget := BUDGET.search(text):
        devices, _ = license_devices.requested_devices(text)
        count = COUNT.search(text)
        if not _within_budget(offer, budget, str(devices) if devices else count[1] if count else None):
            follow_up = {**state, "clarification": "price_cap", "requirements": text,
                         "candidate_ids": [], "selected_offer_id": None}
            return _result("Цена для выбранной позиции и условий в указанном бюджете не подтверждена.",
                           follow_up, "C", "unknown")
    term = purchase_term(text)
    if term.ambiguous or (term.duration and not _confirmed_purchase_term(offer, term.duration)):
        follow_up = {**state, "clarification": "purchase_term", "requirements": text,
                     "candidate_ids": [], "selected_offer_id": None}
        return _result("В каталоге не подтверждена цена выбранной позиции для запрошенного срока лицензии. "
                       "Уточните срок или артикул.", follow_up, "C", "clarify" if term.ambiguous else "unknown")
    if entitlements := _catalog_entitlement_questions(text):
        return _unconfirmed_catalog_entitlements(state, entitlements)
    if exact_field is None:
        from .memory_layers import catalog_question_field
        locator = catalog_question_field(message, offer.get("offer_id"))
        if locator == "/attrs/К-во устройств":
            exact_field = "К-во устройств"
        elif locator == "/attrs/К-во пользователей" and "К-во пользователей" in _attrs(offer):
            # Cards may also use other seat-capacity labels supported by the license renderer below.
            exact_field = "К-во пользователей"
    if exact_field:
        view = _view(offer)
        if (value := view["attrs"].get(exact_field)) and view["url"] and (
            offer.get("source_revision") or offer.get("revision")
        ):
            answer = f'{view["name"]}. По записи каталога. {exact_field} — {value.rstrip(".")}.'
            follow_up = {**state, "selected_offer_id": None, "candidate_ids": [view["offer_id"]]}
            return _result(answer, follow_up, "C", "answered", [offer])
        return _result(
            f'{view["name"]}. В записи каталога не подтверждено поле «{exact_field}».',
            {**state, "selected_offer_id": None, "candidate_ids": []}, "C", "unknown",
        )
    if blocked := _catalog_price_scope(offer, text, state["query"]):
        return _blocked_catalog_price(state, text, blocked)
    facts = [(key, labels) for key, match, labels in FACTS if match.search(text)]
    platform_wording = _catalog_platform_wording(offer, text, state["query"]) if _exact_sku_platform_ask(text) else ""
    exact_platforms = tuple(dict.fromkeys(_CATALOG_PLATFORM_TARGET.findall(platform_wording)))
    uncertain_scope = bool(exact_platforms and _ambiguous_catalog_platform(platform_wording))
    if exact_platforms and not any(key == "platform" for key, _ in facts):
        facts.append(("platform", FACTS[4][2]))
    elif not facts and PLATFORM.search(text):
        facts = [("platform", FACTS[4][2])]
    pieces = []
    outside_duration = _outside_catalog_duration(text)
    missing = [outside_duration] if outside_duration else []
    blocked_platform = False
    headings = {
        "price": "цена", "availability": "наличие", "platform": "совместимость",
        "license": "параметры лицензии", "version": "версия",
        "delivery": "срок или способ доставки", "domestic": "происхождение или запись в реестре",
    }
    for key, labels in facts:
        if key == "license":
            requested = []
            if LICENSE_SEATS.search(text):
                requested.append(("число пользователей или рабочих мест", LICENSE_SEATS))
            if not outside_duration and ASK_LICENSE_TERM.search(text):
                requested.append(("срок действия лицензии", LICENSE_TERM))
            if LICENSE_KIND_FIELD.search(text):
                requested.append(("тип лицензии", LICENSE_KIND_FIELD))
            if requested:
                for heading, pattern in requested:
                    confirmed = _proven_fields(offer, key, pattern)
                    if confirmed:
                        pieces.extend(confirmed)
                    else:
                        missing.append(heading)
                continue
            if outside_duration:
                continue
        missing_label = headings[key]
        if key == "domestic" and "реестр" in text:
            labels = re.compile(r"реестр")
        if key == "delivery" and re.search(r"когда|срок", text):
            labels = re.compile(r"срок\w*\s+(?:достав|постав)")
        confirmed = _proven_fields(offer, key, labels)
        platform_text = text
        if state["query"] and state["query"] in text:
            platform_text = text.replace(state["query"], " ", 1)
        platforms = (exact_platforms or tuple(dict.fromkeys(PLATFORM.findall(platform_text)))) if key == "platform" else ()
        if platforms:
            for platform in platforms:
                supported = (
                    not uncertain_scope and _documented_catalog_platform(offer, platform)
                    if exact_platforms else _supports_platform(offer, platform)
                )
                if supported:
                    pieces.append(f"Поддерживаемая ОС — {platform}")
                else:
                    missing.append(f"совместимость с {platform}")
                    blocked_platform = True
        elif confirmed:
            pieces.extend(confirmed)
        else:
            missing.append(missing_label)
    if not facts and not outside_duration:
        view = _view(offer)
        if view["vendor"]:
            pieces.append(f'Производитель — {view["vendor"]}')
        if view["category"]:
            pieces.append(f'Категория — {view["category"]}')
        if view["description"]:
            pieces.append(view["description"])
    name = _view(offer)["name"]
    answer = f"{name}."
    if pieces:
        answer += " По записи каталога. " + ". ".join(piece.rstrip(".") for piece in pieces) + "."
    if missing:
        answer += " В записи каталога не подтверждены: " + ", ".join(missing) + "."
    if not pieces and not missing:
        answer += " В записи каталога нет дополнительных характеристик."
    if blocked_platform:
        state = {**state, "selected_offer_id": None, "candidate_ids": []}
        if exact_platforms and not pieces:
            return _result(answer, state, "C", "unknown")
    if outside_duration and not pieces:
        state = {**state, "selected_offer_id": None, "candidate_ids": []}
        return _result(answer, state, "C", "unknown")
    return _result(answer, state, "C", "answered" if pieces else "unknown", [offer])


def _desktop_antivirus(text: str) -> bool:
    return bool(
        ANTIVIRUS.search(text) and not _NON_DESKTOP_DEVICE_SCOPE.search(text)
        and (PLATFORM.search(text) or _DESKTOP_DEVICE_SCOPE.search(text))
        and not any(pattern.search(text) for pattern in (DOCUMENTS, BACKUP))
    )


def _discovery_update(text: str, previous: str, *, same_goal: bool = True) -> str | None:
    """Replace superseded fields only when the whole turn is a constraint update."""
    remaining, license_kind = _license_request(text)
    changed = license_kind in LICENSE_LABELS
    updated = _license_request(previous)[0] if changed else previous
    devices, ambiguous_devices = license_devices.requested_devices(text)
    if not same_goal and (devices or license_devices.DEVICE_COUNT.search(previous)):
        return None
    if (devices and not COUNT.search(text) and not COUNT.search(previous)
            and not _NON_DESKTOP_DEVICE_SCOPE.search(text) and _desktop_antivirus(previous)):
        remaining = license_devices.DEVICE_COUNT.sub(" ", remaining)
        updated = _DISCOVERY_DEVICE_CLAUSE.sub(" ", updated)
        changed = True
    elif devices or ambiguous_devices:
        return None
    for pattern, old_clause in DISCOVERY_CONSTRAINTS:
        if pattern.search(text):
            remaining = pattern.sub(" ", remaining)
            updated = old_clause.sub(" ", updated)
            changed = True
    if changed and not _words(CONSTRAINT_CONNECTORS.sub(" ", remaining)):
        return " ".join(updated.split()).rstrip(" ,;")
    return None


def _unclear_count(text: str) -> bool:
    return len(set(COUNT.findall(text))) > 1 or NEGATED_COUNT.search(text) is not None


def _license_request(text: str) -> tuple[str, str | None]:
    requested = set()
    excluded = set()
    for kind, pattern in LICENSE_REQUESTS.items():
        negated = re.compile(
            r"\b(?:не|без)\s+(?:(?:нужн\w*|хоч\w*|надо|рассматрива\w*)\s+)?" + pattern.pattern
            + "|" + pattern.pattern + r"\s+не\s+(?:нужн\w*|подход\w*)\b"
        )
        if negated.search(text):
            excluded.add(kind)
            text = negated.sub(" ", text)
        if pattern.search(text):
            requested.add(kind)
            text = re.sub(r"\b(?:(?:только|именно)\s+)?" + pattern.pattern, " ", text)
    if requested & excluded or len(requested) > 1 or (excluded and not requested):
        return text, "ambiguous"
    kind = next(iter(requested), None)
    return EXISTING_LICENSE_CONTEXT.sub(" ", text) if kind else text, kind


def _discover_file_history(catalog: SearchCatalog, text: str, state: dict[str, Any]) -> dict[str, Any]:
    platforms = PLATFORM.findall(text)
    count = COUNT.search(text)
    state["clarification"] = "file_history"
    if re.search(r"\b(?:не|без)\s+(?:для\s+)?" + PLATFORM.pattern, text):
        return _result("На какой операционной системе нужно хранить версии файлов?", state, "B", "clarify")
    headcount = count is not None and "мест" not in count[0]
    if guidance := file_history.guidance(text, bool(platforms), headcount):
        answer, status = guidance
        return _result(answer, state, "B", status)
    _, requested_license = _license_request(text)
    budget = BUDGET.search(text)
    rows = catalog.search(
        "hbs",
        limit=1,
        accepts=lambda row: (
            file_history.matches_standard(row)
            and all(_supports_platform(row, platform) for platform in platforms)
            and (not requested_license or license_lifecycle(row).kind == requested_license)
            and (not budget or _within_budget(row, budget, None))
        ),
    )
    if not rows:
        return _result(
            "Не удалось подтвердить подходящую редакцию для этой системы и условий. "
            "Уточните ОС или условия покупки.",
            state, "B", "unknown",
        )
    state.update(query="handy backup", clarification="", candidate_ids=[rows[0]["offer_id"]])
    return _result(
        file_history.FILE_HISTORY_CONDITION + " Для одного компьютера есть позиция Handy Backup Standard.",
        state, "B", "results", rows, documentation=file_history.FILE_HISTORY_SOURCES,
    )


def _discover_photo_editing(catalog: SearchCatalog, text: str, state: dict[str, Any]) -> dict[str, Any]:
    state["clarification"] = "photo_scope"
    platforms = set(PLATFORM.findall(text))
    if not platforms or re.search(r"\b(?:не|без)\s+(?:для\s+)?" + PLATFORM.pattern, text):
        return _result("На какой ОС вы будете ретушировать снимки и работать с цветом?", state, "B", "clarify")
    size, ambiguous_size = photo_editing.requested_size(text)
    if ambiguous_size:
        return _result("Уточните число рабочих мест для фоторедактора.", state, "B", "clarify")
    if platforms != {"windows"} or photo_editing.unsupported_scope(text):
        return _result(
            "Подходящую редакцию фоторедактора для этих условий пока не удалось подтвердить. "
            "Уточните ОС или требования к лицензированию.",
            state, "B", "unknown",
        )
    _, license_kind = _license_request(text)
    budget = BUDGET.search(text)
    perpetual = photo_editing.perpetual_only(text)

    def eligible(row: Offer) -> bool:
        family = photo_editing.family(row)
        if not family or (license_kind and license_lifecycle(row).kind != license_kind):
            return False
        if (perpetual or (size is not None and size > 1)) and family != "alivecolors":
            return False
        if family == "alivecolors" and not _fits_user_count(row, size or 1):
            return False
        return not budget or _within_budget(row, budget, str(size) if size and size > 1 else None)

    selected: dict[str, Offer] = {}
    for term in photo_editing.SEARCH_TERMS:
        for row in catalog.search(term, limit=4, accepts=eligible):
            family = photo_editing.family(row)
            if family and family not in selected:
                selected[family] = row
    if not selected:
        return _result(
            "Для этих условий не нашёл подтверждённой коммерческой лицензии на фоторедактор. "
            "Уточните число рабочих мест, тип лицензии или бюджет.",
            state, "B", "unknown",
        )
    state.update(clarification="", candidate_ids=[row["offer_id"] for row in selected.values()])
    answer = "Найдены коммерческие варианты для ретуши и коррекции цвета под Windows."
    if size and size > 1:
        answer += " Диапазон по числу пользователей подтверждён каталогом. Общее число лицензий и сумму нужно сверить."
    references = [source for family in selected for source in photo_editing.DOCUMENTATION[family]]
    return _result(answer, state, "B", "results", selected.values(), documentation=references)


def _confirmed_free_backup(row: Offer) -> bool:
    return bool(backup_scope.confirmed_free(row) and _source_url(row.get("url"))
                and (row.get("source_revision") or row.get("revision")))


def _discover_local_backup(catalog: SearchCatalog, text: str, state: dict[str, Any], platforms, license_kind, duration):
    state.update(query="резервное копирование", clarification="backup_local")
    if duration is None and backup_scope.mentions_duration(text):
        return _result("Указанный срок относится к покупке лицензии или к хранению резервных копий?",
                       state, "B", "clarify")
    free_only = backup_scope.requires_free(text)
    if set(platforms) == {"windows"} and backup_scope.single_file_workstation(text) and backup_scope.file_workload(text):
        budget = BUDGET.search(text)
        rows = catalog.search("HBS", limit=1, accepts=lambda row: (
            file_history.matches_standard(row)
            and _supports_platform(row, "windows")
            and (not duration or _confirmed_purchase_term(row, duration))
            and (not free_only or _confirmed_free_backup(row))
            and (not license_kind or license_lifecycle(row).kind == license_kind)
            and (not DOMESTIC.search(text) or _domestic(row))
            and (not budget or _within_budget(row, budget, None))
        ))
        if rows:
            state["candidate_ids"] = [rows[0]["offer_id"]]
            return _result(
                "Для файлов на одном ПК с Windows можно использовать Handy Backup Standard. "
                "По документации он сохраняет копии на локальный или подключённый внешний диск.",
                state, "B", "results", rows, documentation=[backup_scope.LOCAL_STORAGE_SOURCE],
            )
    return _result(
        ("Ищу резервное копирование без облака. " if backup_scope.excludes_cloud(text) else "")
        + "Для этих условий подходящая лицензия пока не подтверждена. "
        "Что нужно копировать, где хранить копии и сколько компьютеров или серверов участвует?",
        state, "B", "clarify",
    )


def _mdaemon_local_reference(
    catalog: SearchCatalog, text: str, state: dict[str, Any], seats: int, server_year: str | None,
) -> dict[str, Any] | None:
    request = mail_scope.without_deployment_refinement(text)
    rows = catalog.search("mdaemon messaging server", limit=2, accepts=lambda row: (
        _MDAEMON.search(_clean(row["name"])) and not _MDAEMON_OTHER.search(_clean(row["name"]))
        and mail_scope.new_server_candidate(row, request) and _mail_seat_tier(row) == seats
        and _documented_catalog_platform(row, "windows")
    ))
    if len(rows) != 1:
        return None
    docs = mail_scope.MDAEMON_LOCAL_DOCUMENTATION
    if server_year and server_year not in mail_scope.MDAEMON_WINDOWS_SERVER_YEARS:
        return _result(
            f"В общих системных требованиях MDaemon Email Server версия Windows Server {server_year} не указана. "
            "Совместимость каталожной лицензии с этой ОС пока не подтверждена.",
            state, "B", "unknown", documentation=docs[1:],
        )
    catalog_fact = f"В каталоге есть первичная лицензия MDaemon на {seats} пользователей."
    if server_year:
        answer = (
            f"Windows Server {server_year} указан в системных требованиях семейства MDaemon Email Server. "
            f"{catalog_fact} Для этого артикула конкретная сборка и её совместимость с вашей ОС не подтверждены."
        )
    else:
        answer = (
            f"Вендор подтверждает локальную установку MDaemon Email Server на Windows. {catalog_fact} "
            "Для артикула конкретная сборка не указана. Какая версия Windows Server установлена?"
        )
    result = _result(answer, state, "B", "unknown" if server_year else "clarify", rows, documentation=docs)
    result["offers"] = []
    return result


def _discover_mail_server(catalog: SearchCatalog, text: str, state: dict[str, Any]) -> dict[str, Any]:
    local = mail_scope.self_hosted_request(text)
    name = "почтовый сервер для установки на своём сервере" if local else "почтовый сервер"
    platforms = set(PLATFORM.findall(text))
    platform = next(iter(platforms)) if len(platforms) == 1 else None
    label = "macOS" if platform == "macos" else platform.title() if platform else ""
    _, kind = _license_request(text)
    state.update(query="почтовый сервер", clarification="mail_scope", license_kind=kind if kind in LICENSE_LABELS else None)
    if kind in {"renewal", "ambiguous"}:
        return _result("Уточните действующий почтовый сервер и тип лицензии для продления.", state, "B", "clarify")
    if mail_scope.windows_host_excluded(text):
        return _result("Какая допустимая ОС установлена на почтовом сервере?", state, "B", "clarify")
    devices, ambiguous_devices = license_devices.requested_devices(text)
    if devices or ambiguous_devices or _unclear_count(text):
        return _result("Для почтового сервера нужно отдельно уточнить число пользователей или почтовых ящиков.",
                       state, "B", "clarify")
    count = COUNT.search(text)
    if not platform or not count:
        detail = ("Сколько пользователей нужно обслуживать?"
                  if platform else "Какая ОС установлена на сервере?" if count
                  else "Какая ОС установлена на сервере и сколько пользователей нужно обслуживать?")
        system = f" под {label}" if label else ""
        return _result(f"Подбираю {name}{system}. {detail}", state, "B", "clarify")

    budget = BUDGET.search(text)
    duration = purchase_term(text).duration
    if duration is None and mail_scope.license_timing_mentioned(text):
        return _result("Срок действия нужно подтвердить для конкретного артикула. Какой срок требуется при покупке?",
                       state, "B", "clarify")
    rows = {}
    for term in ("почтовый сервер", "mail server"):
        for row in catalog.search(term, limit=3, accepts=lambda row: (
            mail_scope.new_server_candidate(row, text)
            and _supports_platform(row, platform)
            and _fits_user_count(row, int(count[1]))
            and (not DOMESTIC.search(text) or _domestic(row))
            and (duration is None or confirms_license_duration(row, duration))
            and (not budget or _within_budget(row, budget, count[1]))
        )):
            rows.setdefault(row["offer_id"], row)
    if not rows:
        server_year = mail_scope.windows_server_year(platform)
        if (local and (platform in {"windows", "windows server"} or server_year) and state["license_kind"] == "new"
                and not (budget or duration or DOMESTIC.search(text) or _MDAEMON.search(text)
                         or _named_spans(mail_scope.without_local_host_version(text))[0] or requires_exact_item(text))):
            if reference := _mdaemon_local_reference(catalog, text, state, int(count[1]), server_year):
                return reference
        return _result(
            f"В каталоге пока не подтверждён {name} под {label} на {count[1]} пользователей "
            "с указанными условиями. Можно уточнить требования или проверить конкретный артикул.",
            state, "B", "unknown",
        )
    selected = list(rows.values())[:3]
    state["candidate_ids"] = [row["offer_id"] for row in selected]
    return _result(f"Нашёл варианты для проверки. ОС — {label}, пользователей — {count[1]}.",
                   state, "B", "results", selected)


def _discover(catalog: SearchCatalog, message: str, state: dict[str, Any]) -> dict[str, Any]:
    previous = state["requirements"]
    requirements = (previous + " " + message).strip()[-700:]
    state.update(path="B", requirements=requirements, selected_offer_id=None, candidate_ids=[],
                 device_count=None, device_personal=False)
    normalized = _clean(requirements)
    if unresolved_price_cap(normalized):
        state["clarification"] = "price_cap"
        return _result("Укажите один предел цены с валютой.", state, "B", "clarify")
    term = purchase_term(normalized)
    if term.ambiguous:
        state["clarification"] = "purchase_term"
        return _result("Уточните один срок для покупки лицензии.", state, "B", "clarify")
    if file_history.separate_goals(normalized):
        state["clarification"] = "goal"
        return _result("Что подобрать сначала: защиту почты или резервное копирование файлов?", state, "B", "clarify")
    scientific = discover_scientific_purpose(normalized)
    existing_purpose = discover_purpose(normalized)
    history = file_history.requested(normalized)
    photo = photo_editing.requested(normalized)
    if purpose_conflict(normalized) or sum(bool(goal) for goal in (scientific, existing_purpose, history, photo)) > 1:
        state["clarification"] = "goal"
        return _result("Уточните, какую из задач нужно решить первой.", state, "B", "clarify")
    if history:
        return _discover_file_history(catalog, normalized, state)
    if photo:
        return _discover_photo_editing(catalog, normalized, state)
    purpose = scientific or existing_purpose
    server = MAIL_SERVER.search(normalized) is not None
    if not purpose and mail_scope.self_hosted_request(normalized):
        return _discover_mail_server(catalog, normalized, state)
    if not purpose and server and any(license_devices.requested_devices(normalized)):
        state["clarification"] = "mail_scope"
        return _result("Для почтового сервера нужно отдельно уточнить число пользователей или почтовых ящиков.",
                       state, "B", "clarify")
    count = COUNT.search(normalized)
    platforms = PLATFORM.findall(normalized)
    devices, ambiguous_devices = (
        license_devices.requested_devices(normalized) if ANTIVIRUS.search(normalized) else (None, False)
    )
    if ambiguous_devices or (devices and count):
        state["clarification"] = "device_scope"
        return _result("Уточните число устройств и единицу лицензирования.", state, "B", "clarify")
    if devices:
        state.update(device_count=devices, device_personal=bool(license_devices.DEVICE_PURPOSE.search(normalized)))
        if purpose or not _desktop_antivirus(normalized) or len(set(platforms)) != 1:
            state["clarification"] = "device_scope"
            return _result(
                "Уточните, для какой одной ОС на компьютерах нужен антивирус и сколько компьютеров нужно защитить.",
                state, "B", "clarify",
            )
    elif count and _desktop_antivirus(normalized):
        state["clarification"] = "device_unit"
        return _result(
            "Для антивируса важно число защищаемых устройств. Сколько компьютеров нужно защитить?",
            state, "B", "clarify",
        )
    if _unclear_count(normalized):
        state["clarification"] = "scope"
        return _result(COUNT_QUESTION, state, "B", "clarify")
    search_text, requested_license = _license_request(term.lookup_text)
    if state["device_personal"]:
        search_text = license_devices.DEVICE_PURPOSE.sub(" ", search_text)
    if requested_license == "ambiguous":
        state["clarification"] = "scope"
        return _result(LICENSE_QUESTION, state, "B", "clarify")
    state["license_kind"] = requested_license
    topics = [] if purpose else [(pattern, aliases) for pattern, aliases in TOPICS if pattern.search(normalized)]
    if ANTIVIRUS.search(normalized):
        topics = [(pattern, aliases) for pattern, aliases in topics if pattern is not PROTECTION]
    query = _query(search_text)
    if not purpose and not topics and len(query.split()) < 2:
        state["clarification"] = "goal"
        return _result("Какую задачу должно решить ПО? Например, защитить почту или организовать резервное копирование.", state, "B", "clarify")
    if purpose and purpose.key == "vm_backup":
        platforms = PLATFORM.findall(GUEST_PLATFORM.sub(" ", normalized))
    if re.search(r"\b(?:не|без)\s+(?:только\s+)?(?:для\s+)?" + PLATFORM.pattern, normalized):
        state["clarification"] = "scope"
        state["requirements"] = _words(PLATFORM.sub("", normalized))
        return _result("Уточните, какую операционную систему должна поддерживать программа.", state, "B", "clarify")
    backup = not scientific and BACKUP.search(normalized)
    cloud_backup = bool(backup and backup_scope.cloud_requested(normalized))
    if backup and (backup_scope.excludes_cloud(normalized) or (
        not purpose and not cloud_backup and backup_scope.file_workload(normalized)
    )):
        return _discover_local_backup(catalog, normalized, state, platforms, requested_license, term.duration)
    if scientific:
        state["clarification"] = "scope"
        if not platforms:
            return _result(
                f"Для численных расчётов можно проверить {SCIENTIFIC_PRODUCT_NAME}. На какой ОС будете работать?",
                state, "B", "clarify", documentation=SCIENTIFIC_SOURCES,
            )
        if len(set(platforms)) != 1 or platforms[0] != "windows":
            return _result(
                "По этой ОС или версии системы подходящая позиция для вычислений не подтверждена.",
                state, "B", "unknown", documentation=SCIENTIFIC_SOURCES,
            )
        if not scientific.supports_request(normalized):
            return _result(
                "Для заданного масштаба или дополнительных функций подходящая лицензия не подтверждена.",
                state, "B", "unknown", documentation=SCIENTIFIC_SOURCES,
            )
        if scientific.needs_buyer_question(normalized):
            return _result(
                f"Для Windows можно рассмотреть {SCIENTIFIC_PRODUCT_NAME}. "
                "Кто будет покупать лицензию: коммерческая организация, учебное заведение, госучреждение или частное лицо?",
                state, "B", "clarify", documentation=SCIENTIFIC_SOURCES,
            )
        if scientific.buyer_is_personal(normalized):
            return _result(
                "В каталоге пока не удалось подтвердить условия продажи SMath Studio частному лицу.",
                state, "B", "unknown", documentation=SCIENTIFIC_SOURCES,
            )
        if scientific.needs_duration_question(normalized):
            state["clarification"] = "science_duration"
            return _result(
                "На какой срок нужна лицензия SMath Studio? Например, на год или бессрочно.",
                state, "B", "clarify", documentation=SCIENTIFIC_SOURCES,
            )
    if state["clarification"] != "scope" and count is None and not platforms:
        state["clarification"] = "scope"
        return _result("Для какой среды или числа пользователей нужен продукт?", state, "B", "clarify")
    if purpose and purpose.needs_unit_question(normalized):
        state["clarification"] = "scope"
        return _result(
            "Уточните единицу лицензирования резервного копирования: физические хосты, виртуальные машины или процессоры.",
            state, "B", "clarify",
        )
    state.update(query=query, clarification="")
    canonical = purpose.query_terms if purpose else (["почтовый сервер"] if server else [])
    broad = tuple(dict.fromkeys([*canonical, query, *(alias for _, entries in topics for alias in entries)]))
    broad = broad[:3 if purpose else 7]
    domestic = DOMESTIC.search(normalized) is not None
    budget_text = _clean(_PER_DEVICE_BUDGET.sub(" ", _PACKAGE_BUDGET.sub(" ", normalized))) if devices else normalized
    budget = BUDGET.search(budget_text)
    package_budget = bool(devices and _PACKAGE_BUDGET.search(normalized))
    per_device_budget = bool(devices and _PER_DEVICE_BUDGET.search(normalized))
    needs_budget_evidence = False
    software_only = SOFTWARE_ONLY.search(normalized)
    direct_purposes = [pattern for pattern in (ANTIVIRUS, DOCUMENTS, BACKUP) if pattern.search(normalized)]
    free_backup = bool(backup and backup_scope.requires_free(normalized))

    def eligible(row: Offer) -> bool:
        nonlocal needs_budget_evidence
        if free_backup and (not _confirmed_free_backup(row) or (count and not _fits_user_count(row, int(count[1])))):
            return False
        if term.duration and not _confirmed_purchase_term(row, term.duration):
            return False
        if devices and (
            not ANTIVIRUS.search(_clean(row["name"]))
            or not license_devices.supports_devices(row, devices, private_buyer=state["device_personal"])
        ):
            return False
        if purpose and (
            not purpose.matches(row) or not purpose.confirms_capacity(row, normalized)
            or not purpose.confirms_platform_scope(row, normalized)
        ):
            return False
        if scientific and not (scientific.confirms_buyer(row, normalized) and scientific.confirms_duration(row, normalized)):
            return False
        if cloud_backup and (
            row.get("available") is not True or not HOSTED_BACKUP.search(_catalog_text(row))
        ):
            return False
        if (
            purpose and purpose.key == "vm_backup" and VM_HOST_CONTEXT.search(normalized)
            and HOSTED_BACKUP.search(_clean(row["name"])) and not HOSTED_BACKUP.search(normalized)
        ):
            return False
        if requested_license and license_lifecycle(row).kind != requested_license:
            return False
        if software_only:
            kind = _clean(str(_attrs(row).get("Тип продукта", "")))
            category = _clean(str(row.get("category_path") or row.get("category") or ""))
            remote_software = (
                purpose is not None and purpose.key == "remote_access"
                and "программы для удаленного доступа" in {part.strip() for part in category.split("/")}
            )
            software = (kind in {"софт", "по", "программное обеспечение", "software"}
                        if kind else "программное обеспечение" in category or remote_software or bool(scientific))
            if not software:
                return False
        title_or_category = _clean(" ".join((row["name"], row.get("category_path") or row.get("category") or "")))
        if not all(pattern.search(title_or_category) for pattern in direct_purposes):
            return False
        evidence_text = _catalog_text(row, with_description=True)
        if not all(regex.search(evidence_text) or regex.search(title_or_category) for regex, _ in topics):
            return False
        if server and (
            not MAIL_SERVER.search(_catalog_text(row)) or mail_scope.secondary_line(row)
            or (not requested_license and license_lifecycle(row).kind in {"renewal", "conflict"})
        ):
            return False
        if domestic and not _domestic(row):
            return False
        if platforms:
            supports = any if "или" in normalized else all
            if not supports(_supports_platform(row, platform) for platform in platforms):
                return False
        if count and _too_many_users(row, int(count[1]), include_mail_package=server):
            return False
        if devices and budget:
            fits = _package_within_budget(row, budget, devices) if package_budget and not per_device_budget else None
            if fits is None:
                needs_budget_evidence = True
            return fits is True
        return not budget or _within_budget(row, budget, count[1] if count else None)

    rows = {
        row["offer_id"]: row for term in broad if term
        for row in catalog.search(
            term, limit=8 if purpose else MAX_CANDIDATES, diversify=not scientific, accepts=eligible,
        )
    }
    selected = []
    seen_families = set()
    larger_packages: list[int] = []
    for row in rows.values():
        if devices and (size := license_devices.fixed_package_size(row)) and size > devices:
            larger_packages.append(size)
            continue
        family = (_clean(_attrs(row).get("Версия") or row["name"]) if scientific
                  else row.get("group_id") or _words(row["name"]))
        if family in seen_families:
            continue
        seen_families.add(family)
        selected.append(row)
        if len(selected) == 3:
            break
    if not selected:
        if free_backup:
            return _result("Для заданных условий не подтверждена бесплатная лицензия на резервное копирование. "
                           "Проверить конкретный артикул?", state, "B", "unknown")
        if larger_packages:
            alternative = min(larger_packages)
            state["clarification"] = "device_scope"
            return _result(
                f"Лицензия на {devices} ПК не подтверждена. Ближайший найденный пакет — на {alternative} ПК. "
                f"Если он подходит, ответьте «На {alternative} ПК».",
                state, "B", "clarify",
            )
        if devices:
            if budget and needs_budget_evidence:
                if not package_budget and not per_device_budget:
                    state["clarification"] = "device_budget"
                    return _result("Этот бюджет на весь пакет лицензий или на одно устройство?",
                                   state, "B", "clarify")
                unit = "одного устройства" if per_device_budget else "всего пакета"
                return _result(
                    f"В каталоге не подтверждена стоимость {unit} для подходящих лицензий. "
                    "Чтобы проверить бюджет, уточните единицу цены по артикулу у менеджера.",
                    state, "B", "unknown",
                )
            if budget:
                return _result("Подтверждённого пакета для заданной ОС, числа устройств и бюджета не нашёл.",
                               state, "B", "unknown")
            return _result(
                f"В каталоге не нашёл антивируса с подтверждённой лицензией на {devices} устройств "
                "для указанной ОС и остальных условий. Можно уточнить требования или проверить конкретный артикул.",
                state, "B", "unknown",
            )
        if scientific:
            state["clarification"] = "scope"
            return _result(
                "Для указанных условий подходящая лицензия пока не подтверждена. Уточните тип покупателя или срок.",
                state, "B", "unknown", documentation=SCIENTIFIC_SOURCES,
            )
        if server and not platforms:
            state["clarification"] = "mail_scope"
            return _result("На какой ОС будет работать почтовый сервер? В каталоге пока не подтверждена подходящая позиция.",
                           state, "B", "clarify")
        return _result(
            "По этим требованиям я не нашёл вариантов с достаточными подтверждениями в каталоге. "
            "Какое из ограничений можно уточнить или изменить?", state, "B", "unknown",
        )
    state["candidate_ids"] = [row["offer_id"] for row in selected]
    answer = f"Нашёл варианты для проверки ({len(selected)}). Откройте карточки и выберите вариант для уточнения."
    if count:
        answer += " Число лицензий и применимость к вашему масштабу нужно сверить по условиям выбранной позиции."
    if devices:
        answer += f" Для этих позиций в каталоге подтверждена возможность защитить {devices} устройств."
    if requested_license:
        answer += f" Тип по каталогу — {LICENSE_LABELS[requested_license]}."
    if scientific:
        answer = f"{SCIENTIFIC_PRODUCT_NAME} поддерживает численные вычисления и поиск корней уравнений. " + answer
    return _result(
        answer, state, "B", "results", selected, documentation=SCIENTIFIC_SOURCES if scientific else (),
    )


def _domestic(row: Offer) -> bool:
    for key, value in _attrs(row).items():
        value = _clean(value)
        if "реестр" in _clean(key) and re.fullmatch(r"(?:да|true|включен|включено|\d{1,12})", value):
            return True
    return False


def _supports_platform(row: Offer, requested: str) -> bool:
    confirmed = False
    for key, value in _attrs(row).items():
        if FACTS[4][2].search(_clean(key)):
            for part in re.split(r"[,;/\n]", _clean(value)):
                platforms = PLATFORM.findall(part)
                if requested in platforms or (
                    requested == "windows" and any(platform.startswith("windows ") for platform in platforms)
                ):
                    if re.search(r"\b(?:не|без|unsupported|not supported)\b", part):
                        return False
                    confirmed = True
    return confirmed


def _user_limits(row: Offer) -> tuple[set[int], set[int], set[int]]:
    caps, exact, minima = set(), set(), set()
    for key, value in _attrs(row).items():
        key = _clean(key)
        if "пользовател" not in key:
            continue
        if interval := SEAT_RANGE.fullmatch(_clean(value)):
            lower, upper = map(int, interval.groups())
            if lower <= upper:
                minima.add(lower)
                caps.add(upper)
            continue
        number = re.fullmatch(
            r"(до\s+)?([1-9]\d{0,5})(?:\s*(?:чел\.?|пользовател\w*))?", _clean(value),
        )
        if number:
            target = caps if number[1] or ("до" in key.split()) or "максим" in key else exact
            target.add(int(number[2]))
    return caps, exact, minima


def _too_many_users(row: Offer, requested: int, *, include_mail_package: bool = False) -> bool:
    caps, exact, _ = _user_limits(row)
    if include_mail_package:
        caps.update(int(limit) for limit in MAIL_PACKAGE_COUNT.findall(_clean(row["name"])))
    return bool((caps and requested > min(caps)) or (exact and requested > min(exact)))


def _fits_user_count(row: Offer, requested: int) -> bool:
    caps, exact, minima = _user_limits(row)
    exact.update(int(value) for value in COUNT.findall(_clean(row["name"])))
    if (minima and (len(minima) != 1 or requested < max(minima))) or (
        caps and (len(caps) != 1 or requested > min(caps))
    ):
        return False
    return exact == {requested} if exact else bool(caps)


def _currency(code: str) -> str:
    if code.startswith("руб") or code in {"₽", "р", "р.", "rur", "rub"}:
        return "rub"
    if code.startswith("доллар") or code in {"usd", "$"}:
        return "usd"
    if code in {"eur", "€", "евро"}:
        return "eur"
    return ""


def _within_budget(row: Offer, budget: re.Match, count: str | None) -> bool:
    currency = _currency(budget[2])
    if count or not currency or _currency(_clean(str(row.get("currency", "")))) != currency:
        return False
    try:
        offer_price = Decimal(str(row.get("price")))
        ceiling = budget_amount(budget[1])
        return offer_price.is_finite() and 0 < offer_price <= ceiling
    except InvalidOperation:
        return False


def _confirmed_purchase_term(row: Offer, duration: int | str) -> bool:
    return bool(_source_url(row.get("url")) and (row.get("source_revision") or row.get("revision"))
                and confirms_license_duration(row, duration))


def _package_within_budget(row: Offer, budget: re.Match, devices: int) -> bool | None:
    if not license_devices.confirms_fixed_purchase_unit(row, devices):
        return None
    from .quote import _line
    if _line(row, 1)["amount"] is None:
        return None
    return _within_budget(row, budget, None)


def _mail_seat_tier(row: Offer) -> int | None:
    caps, exact, minima = _user_limits(row)
    if len(caps) == 1 and caps == minima and (not exact or exact == caps):
        return min(caps)
    return None


def _mail_scope_only(text: str) -> bool:
    remaining = _MAIL_TERM.sub(" ", _MAIL_ALLOW_LARGER.sub(" ", text))
    for _, clause in DISCOVERY_CONSTRAINTS:
        remaining = clause.sub(" ", remaining)
    return not _words(_MAIL_SCOPE_WORDS.sub(" ", remaining))


def _select_mdaemon(
    catalog: SearchCatalog, text: str, seats: int, state: dict[str, Any],
    requested_license: str | None, *, continue_topic: bool,
) -> dict[str, Any]:
    previous = state["requirements"] if continue_topic else ""
    requirements = (previous + " " + text).strip()[-700:]
    intent = lifecycle_intent(text)
    expiry = intent.expiry or (state.get("mail_expiry") if continue_topic else None)
    requested_license = requested_license or (state["license_kind"] if continue_topic else None)
    if intent.denied_renewal:
        requested_license = "new" if not intent.denied_new and (
            requested_license == "new" or _MAIL_BUY.search(text)
        ) else "ambiguous"
    elif expiry in {"active", "expired"} and requested_license not in LICENSE_LABELS:
        requested_license = "renewal"
    updated = _state({"query": "mdaemon messaging server", "mail_seats": seats,
                      "requirements": requirements, "license_kind": requested_license,
                      "mail_expiry": expiry})
    if intent.comparison:
        updated.update(license_kind=None, clarification="mail_license")
        return _result(
            "Первичная лицензия MDaemon предназначена для новой установки. Продление добавляет срок "
            "обновлений к имеющейся лицензии, а подходящий вариант зависит от того, истекла ли подписка. "
            "Вы покупаете MDaemon впервые или продлеваете подписку?",
            updated, "A", "clarify",
        )
    if expiry == "conflict" and requested_license != "new":
        updated["clarification"] = "mail_license"
        return _result("Уточните, действует подписка MDaemon или уже истекла.", updated, "A", "clarify")
    if requested_license not in LICENSE_LABELS:
        updated["clarification"] = "mail_license"
        return _result(LICENSE_QUESTION, updated, "A", "clarify")
    if not seats or _unclear_count(text):
        return _result(COUNT_QUESTION, updated, "A", "clarify")

    platforms = PLATFORM_REQUIREMENT.findall(text) or PLATFORM_REQUIREMENT.findall(previous)
    term_text = text if _MAIL_TERM.search(text) else previous
    duration = requested_license_duration(term_text)
    if _MAIL_TERM.search(term_text) and duration is None:
        return _result("Уточните срок лицензии MDaemon.", updated, "A", "clarify")
    if BUDGET.search(requirements):
        return _result("Уточните бюджет для всей лицензии MDaemon. Сумму по числу пользователей нужно сверить.",
                       updated, "A", "clarify")
    if re.search(r"\b(?:не|без)\s+(?:для|под|на)\s+" + PLATFORM.pattern, requirements):
        return _result("Уточните операционную систему.", updated, "A", "clarify")
    allow_larger = bool(_MAIL_ALLOW_LARGER.search(requirements) and not _MAIL_DENY_LARGER.search(requirements)
                        and not DECLINE_ALTERNATIVE.search(requirements))

    def eligible(row: Offer) -> bool:
        tier = _mail_seat_tier(row)
        return (
            row.get("available") is True and "mdaemon messaging server" in _clean(row["name"])
            and not _MDAEMON_OTHER.search(_clean(row["name"]))
            and tier is not None and (tier == seats or (allow_larger and tier > seats))
            and license_lifecycle(row).kind == requested_license
            and (requested_license != "renewal" or expiry is None or renewal_expiry(row).kind == expiry)
            and all(_supports_platform(row, platform) for platform in platforms)
            and (duration is None or confirms_license_duration(row, duration))
        )

    candidates = catalog.search("mdaemon messaging server", limit=32, accepts=eligible)
    if not candidates:
        updated["clarification"] = "mail_tier"
        if requested_license == "renewal" and expiry:
            return _result(
                f"Не нашёл подтверждённого продления MDaemon на {seats} пользователей для "
                f"{'просроченной' if expiry == 'expired' else 'действующей'} подписки. "
                "Уточните артикул или условия у менеджера.",
                updated, "A", "unknown",
            )
        text = (
            f"Пакет MDaemon на {seats} пользователей с выбранными условиями не подтверждён. "
            "Подойдёт ближайший больший пакет или нужен точный артикул?"
        )
        return _result(text, updated, "A", "clarify")
    tier = min(_mail_seat_tier(row) for row in candidates)
    rows = [row for row in candidates if _mail_seat_tier(row) == tier][:MAX_CANDIDATES]
    if tier > seats:
        return _result(
            f"Ближайший подтверждённый пакет MDaemon — на {tier} пользователей. "
            f"Вы запрашивали {seats}. Подтвердите, что нужен пакет на {tier} пользователей.",
            updated, "A", "clarify", rows,
        )
    updated["candidate_ids"] = [row["offer_id"] for row in rows]
    return _result(
        f"В каталоге есть MDaemon на {tier} пользователей. Тип лицензии — {LICENSE_LABELS[requested_license]}. "
        "Выберите нужную позицию.",
        updated, "A", "results", rows,
    )


def _goal_priority(state: dict[str, Any], pending: Mapping[str, str]) -> dict[str, Any]:
    state.update(path="B", clarification="goal_priority", deferred_goals=pending)
    return {
        **_result(discovery_goals.question(pending), state, "B", "clarify"),
        "actions": discovery_goals.actions(pending, first=True),
    }


def _windows_cal_year(text: str) -> int | None:
    match = _WINDOWS_CAL_YEAR.search(text)
    if match and _WINDOWS_CAL_MARKER.search(text) and not (NO_CAL.search(text) or _REMOTE_DESKTOP_CAL.search(text)):
        return int(match[1])
    return None


def _select_windows_cal(catalog: SearchCatalog, text: str, year: int, scope: str):
    query = f"windows server {year} cal"
    state = _state({"path": "A", "query": query, "requirements": text,
                    "clarification": "cal_scope", "cal_year": year})
    term = purchase_term(text)
    if term.ambiguous:
        return _result("Уточните один срок лицензии Windows Server CAL.", state, "A", "clarify")
    if scope == "ambiguous":
        return _result("Уточните один тип Windows Server CAL: на пользователя или на устройство.",
                       state, "A", "clarify")
    label = "Device CAL на устройство" if scope == "device" else "User CAL на пользователя"
    budget = BUDGET.search(text)
    if COUNT.search(text) or license_devices.DEVICE_COUNT.search(text):
        return _result(f"Для {label} нужно отдельно подтвердить количество лицензий и цену за весь заказ.",
                       state, "A", "clarify")
    platforms = PLATFORM_REQUIREMENT.findall(text)
    rows = catalog.search(query, limit=MAX_CANDIDATES, accepts=lambda row: (
        _windows_cal_year(_clean(row["name"])) == year and catalog_cal_scope(row) == scope
        and all(_supports_platform(row, platform) for platform in platforms)
        and (not DOMESTIC.search(text) or _domestic(row))
        and (not budget or _within_budget(row, budget, None))
        and (not term.duration or _confirmed_purchase_term(row, term.duration))
    ))
    available = [row for row in rows if row.get("available") is True]
    if available:
        state.update(candidate_ids=[row["offer_id"] for row in available], clarification="")
        return _result(f"В каталоге подтверждён тип {label} для Windows Server {year}.",
                       state, "A", "results", available)
    answer = (f"В каталоге подтверждён тип {label} для Windows Server {year}, наличие не подтверждено."
              if rows else f"Подтверждённой позиции {label} для Windows Server {year} не нашёл.")
    return _result(answer, state, "A", "unknown", rows)


def _discover_pdf(catalog: SearchCatalog, request: pdf_scope.PdfRequest, requirements: str) -> dict[str, Any]:
    scope = _state({"path": "B", "requirements": requirements, "clarification": "pdf_scope"})
    if not (request.domestic or request.signing or request.other_constraints):
        if request.platforms == ("windows",):
            return _result("Какая версия Windows установлена на рабочих местах?", scope, "B", "clarify")
        if not request.platforms:
            return _result("На какой операционной системе нужно работать с PDF?", scope, "B", "clarify")
    assessment = pdf_scope.assess_pdf(catalog, request)
    if assessment.matches:
        scope["candidate_ids"] = [row["offer_id"] for row in assessment.matches]
        task = "редактирования текста" if request.purpose == "edit" else "просмотра"
        return _result(f"В каталоге есть коммерческая лицензия для {task} PDF. "
                       "В карточке указаны условия лицензии, описание возможностей есть у производителя.",
                       scope, "B", "results", assessment.matches, documentation=pdf_scope.DOCUMENTATION)
    answer = "По доступным источникам пока не удалось подтвердить " + ", ".join(assessment.missing) + "."
    if reference := pdf_scope.commander_reference(catalog, request):
        evidence = [
            "В каталоге есть справочная лицензия PDF Commander Бизнес для юридических лиц на Windows.",
        ]
        if request.domestic:
            evidence.append("Производитель указывает запись № 12240 в реестре российского ПО. Запись требует сверки с реестром.")
        if request.signing:
            evidence.append("Производитель описывает ЭП по ГОСТ на Windows и совместимость с Рутокен. Для вашего сертификата нужна проверка.")
        if request.offline:
            evidence.append("Производитель описывает локальную обработку файлов. Активацию в закрытом контуре нужно согласовать.")
        if request.platforms in (("windows 10",), ("windows 11",)):
            evidence.append("Версия Windows есть в требованиях линейки. В карточке этой лицензии указано только Windows.")
        consent = request.offline and not (request.domestic or request.signing) and bool(assessment.partial)
        if consent:
            evidence.append("Допустим ли доступ в интернет для работы и активации?")
        result = _result(" ".join(evidence), scope, "B", "clarify" if consent else "unknown",
                         documentation=pdf_scope.COMMANDER_DOCUMENTATION)
        result["sources"] = [{"offer_id": reference["offer_id"], "url": reference["url"],
                              "revision": reference["source_revision"]}]
        return result
    if request.domestic or request.other_constraints or request.purpose == "sign" or not assessment.partial:
        return _result(answer, scope, "B", "unknown")
    row = assessment.partial[0]
    body = _result(answer + " Добавил справочную позицию для работы с PDF. "
                   + ("Допустим ли доступ в интернет для работы и активации?" if request.offline and not request.signing
                      else "Уточните тип подписи или сертификат."),
                   scope, "B", "clarify", documentation=pdf_scope.DOCUMENTATION)
    body["sources"] = [{"offer_id": row["offer_id"], "url": row["url"], "revision": row["source_revision"]}]
    return body


def _select_accounting_primary(
    catalog: SearchCatalog, request: AccountingRequest, requirements: str,
) -> dict[str, Any]:
    scope = _state({"query": request.query, "requirements": requirements, "clarification": "accounting_family"})
    if request.generic:
        return _result("Нужна «1С:Бухгалтерия» для учёта или лицензия платформы «1С:Предприятие»? "
                       "Если знаете редакцию, добавьте её к названию.", scope, "A", "clarify")
    rows = catalog.search(request.query, limit=6, accepts=lambda row: matches_primary(row, request))
    if not rows:
        return _result("В текущем каталоге не подтверждена доступная основная лицензия 1С для этих условий. "
                       "Можно проверить точный артикул.", scope, "A", "unknown")
    scope["candidate_ids"] = [row["offer_id"] for row in rows]
    return _result("Нашёл основные лицензии 1С по запросу. В карточках указаны редакции и условия поставки.",
                   scope, "A", "results", rows)


def _select_windows_desktop(catalog: SearchCatalog, request: WindowsDesktopRequest) -> dict[str, Any]:
    scope = _state({"query": request.canonical.casefold(), "requirements": request.canonical,
                    "clarification": "windows_desktop"})
    if not request.version:
        return _result("Уточните выпуск Windows для ПК. Можно выбрать Windows 10 или Windows 11.",
                       scope, "A", "clarify")
    if not request.edition:
        return _result(f"Уточните редакцию Windows {request.version}. Можно выбрать Home или Pro.",
                       scope, "A", "clarify")
    rows = catalog.search(f"windows {request.version} {request.edition}", limit=6, accepts=lambda row: (
        windows_desktop_matches(row, request) and _source_url(row.get("url"))
        and (row.get("source_revision") or row.get("revision"))
    ))
    if not rows:
        return _result(f"В текущем каталоге не подтверждена доступная базовая лицензия {request.canonical}.",
                       scope, "A", "unknown")
    scope["candidate_ids"] = [row["offer_id"] for row in rows]
    return _result(f"Нашёл подтверждённые позиции для {request.canonical}.", scope, "A", "results", rows)


_CARD_EXTRA = re.compile(
    r"\b(?:цен\w*|срок\w*|пользовател\w*|сколько|операционн\w*|редакц\w*|верси\w*)\b"
)


def _card_offer(catalog, sku: str):
    if offer := catalog.get(sku):
        return offer
    rows = catalog.search(sku, limit=8)
    matched = [
        row for row in rows
        if sku in {_clean(_short(row.get(key), 128)) for key in ("offer_id", "vendor_code")}
    ]
    return matched[0] if len(matched) == 1 else None


def _high_confidence_card(catalog, text: str, state: dict[str, Any]):
    """Use one catalog field from the named card when both knowledge bases are silent."""
    label = card_attribute(text)
    if label is None:
        return None
    folded = _clean(text)
    asks_license = "лиценз" in folded
    asks_system = "системн" in folded and "требован" in folded
    if (asks_license and asks_system) or _CARD_EXTRA.search(folded):
        return None
    references = list(SKU_REFERENCE.finditer(text))
    if len(references) != 1:
        result = _result(
            "Для правил лицензии или системных требований нужен один артикул. Иначе подключаю менеджера.",
            state, "C", "unknown",
        )
        result["escalate"] = True
        return result
    offer = _card_offer(catalog, references[0][1].rstrip("."))
    attrs = (offer or {}).get("attrs") or {}
    if label == "Тип лицензии":
        values = [
            attrs[key].strip() for key in ("Тип лицензии", "Модель лицензирования")
            if isinstance(attrs.get(key), str) and attrs[key].strip()
        ]
        value = values[0] if len(values) == 1 else None
    else:
        raw = attrs.get(label)
        value = raw.strip() if isinstance(raw, str) else None
    if offer is None or not value:
        result = _result(
            "В карточке нет одного подтверждённого значения. Подключаю менеджера.",
            state, "C", "unknown",
        )
        result["escalate"] = True
        return result
    return _result(f"{label} — {value}.", state, "C", "answered", [offer])


def _explicit_fact_reference(catalog, message):
    """Resolve a bare code only for a single, unqualified catalog-field question."""
    from .memory_layers import catalog_question_field

    if (not isinstance(message, str) or len(message) > 400 or SKU_REFERENCE.search(message)
            or not hasattr(catalog, "exact_identifier")):
        return None
    for token in re.finditer(r"(?<![\w.-])[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}(?![\w-])", message):
        code = token[0].rstrip(".:")
        # An ordinary unmarked word can be a name. Keep it on the existing product-search path.
        if code.isalpha() or not catalog_question_field(message, code):
            continue
        _, matches = catalog.exact_identifier(code)
        if len(matches) == 1 and matches[0]["offer_id"].casefold() == code.casefold():
            return message[:token.start()] + "артикул " + message[token.start():]
    return None


def keyboard_confirmation(state, *, message=None, typed=None):
    canonical = state["query"]
    return confirmable_search(
        state["requirements"] if message is None else message, typed or canonical, canonical,
        (COUNT, license_devices.DEVICE_COUNT, BUDGET, PLATFORM_REQUIREMENT, *LICENSE_REQUESTS.values()),
    )


def consult(
    catalog: SearchCatalog, message: str, state: Mapping[str, Any] | None = None,
    *, selected_offer_id: str | None = None, product_hint: str | None = None,
    discovery_hint: str | None = None,
) -> dict[str, Any]:
    """Keep independent product needs queued while resolving the active one."""
    current = _state(state)
    pending = current.get("deferred_goals", {})
    text = _clean(_short(message, 2400))
    confirmed_name = None
    if current["clarification"] == "keyboard_name":
        # A button sends the visibly corrected full request as a new message. Never
        # silently execute old filters or a commercial action from client-supplied state.
        confirmation = keyboard_confirmation(current)
        if (confirmation and (text in {"да", "подтверждаю"} or (text == current["query"] and confirmation[1]))
                and text != _clean(confirmation[0]) and catalog.search(
                    current["query"], limit=1, accepts=lambda row: title_has_name(row, current["query"].split())
                )):
            return _result(f"Для поиска с прежними условиями отправьте «{confirmation[0]}».", current, "A", "clarify")
        if confirmation and text in {_clean(confirmation[0]), current["query"]}:
            confirmed_name = current["query"]
        current = _state(None)
        pending = {}
    awaiting = current["clarification"] == "goal_priority" and len(pending) == 2
    if not selected_offer_id and not product_hint and not discovery_hint and not requires_exact_item(text):
        if pair := discovery_goals.pair(text):
            return _goal_priority(_state({"requirements": text}), pair)
        if choice := discovery_goals.selected(text, pending, awaiting_priority=awaiting):
            goal, detail = choice
            request = pending[goal]
            if detail:
                updated = _discovery_update(detail, request)
                request = f"{request if updated is None else updated} {detail}"
            result = _consult_single(catalog, "Подберите " + request)
            pending = {kind: request for kind, request in pending.items() if kind != goal}
            if pending:
                result["state"]["deferred_goals"] = pending
                result["actions"] = discovery_goals.actions(pending, first=False)
            return result
        if awaiting:
            if platform := _SHARED_PLATFORM_REPLY.fullmatch(text):
                pending = {
                    kind: requirement if PLATFORM.search(requirement) else f"{requirement} под {platform[1]}"
                    for kind, requirement in pending.items()
                }
                return _goal_priority(current, pending)
            if re.match(r"^(?:оба|обе|вместе|одновременно)\b", text):
                return _goal_priority(current, pending)
    result = _consult_single(catalog, message, current, selected_offer_id=selected_offer_id,
                             product_hint=product_hint, discovery_hint=discovery_hint, confirmed_name=confirmed_name)
    if (result["path"] == "B" and result["status"] in {"unknown", "clarify"} and not result["offers"]
            and not (selected_offer_id or product_hint or discovery_hint or pending or result.get("documentation")
                     or requires_exact_item(text))):
        if choice := functional_discovery.discovery(catalog, text, current):
            next_state = _state({"path": "B", "requirements": choice.requirements,
                                 "clarification": "scope" if choice.status == "clarify" else "",
                                 "candidate_ids": [row["offer_id"] for row in choice.rows]})
            result = _result(choice.answer, next_state, "B", choice.status, choice.rows)
    if ((result["path"], result["status"]) == ("A", "clarify") and not result["offers"]
            and not (selected_offer_id or product_hint or discovery_hint)
            and (explicit := _explicit_fact_reference(catalog, message))):
        result = _consult_single(catalog, explicit, current)
    if result["path"] == "A" and result["status"] == "results" and (year := _windows_cal_year(text)):
        rows = result["offers"]
        if rows and all(_windows_cal_year(_clean(row["name"])) == year for row in rows) and any(
            catalog_cal_scope(row) for row in rows
        ):
            result["state"]["cal_year"] = year
    if len(pending) == 1:
        result["state"]["deferred_goals"] = pending
        result["actions"] = discovery_goals.actions(pending, first=False)
    return result


def _consult_single(
    catalog: SearchCatalog, message: str, state: Mapping[str, Any] | None = None,
    *, selected_offer_id: str | None = None, product_hint: str | None = None,
    discovery_hint: str | None = None, confirmed_name: str | None = None,
) -> dict[str, Any]:
    """Answer one user turn using server-resolved offer IDs and published catalog fields."""
    current = _state(state)
    text = _clean(_short(message, 2400))
    if not text:
        return _result("Введите название, артикул или задачу.", current, "A", "clarify")
    if not selected_offer_id and (support := personal_subscription_case(text)):
        return {**support, "state": current}
    if sale := after_sale_decision(text):
        result = _result(sale.answer, current, "C", sale.status)
        result["sources"] = [{
            "offer_id": "softline-after-sale", "url": sale.source_url, "revision": "help",
        }]
        if sale.escalate:
            result["escalate"] = True
        return result
    policy = commercial_policy(text)
    if policy.deferral or policy.reason:
        result = _result(policy.answer, current, "C", "unknown")
        result["escalate"] = True
        return result
    if policy.percent is not None:
        return _result(policy.answer, current, "C", "answered")
    if card := _high_confidence_card(catalog, text, current):
        return card
    if correction := SKU_CORRECTION.fullmatch(text):
        old, new = correction["old"].rstrip("."), correction["new"].rstrip(".")
        marked = bool(correction["old_marker"] or correction["new_marker"])
        explicit = bool(correction["old_marker"] and correction["new_marker"])
        active_id = selected_offer_id if selected_offer_id in current["candidate_ids"] else current["selected_offer_id"]
        active = catalog.get(active_id) if active_id and not explicit else None
        replaces_selection = bool(active and old in {
            _clean(_short(active.get(key), 128)) for key in ("offer_id", "vendor_code")
        })
        if marked or replaces_selection:
            question = correction["question"] or ""
            if not new or old == new or (not explicit and not replaces_selection) or SKU_REFERENCE.search(question):
                return _result("Уточните один новый артикул.", _state(None), "A", "unknown")
            text = message = f"артикул {new}. {question}" if question else f"артикул {new}"
            current = _state(None)
            selected_offer_id = None
    if not product_hint and not discovery_hint:
        if not (selected_offer_id or current["selected_offer_id"] or current.get("deferred_goals")):
            if family := family_choice.turn(catalog, text, current, named_spans=_named_spans, render=_result,
                                            limit=MAX_CANDIDATES):
                return family
        if comparison := comparison_positions(text, len(current["candidate_ids"])):
            return _compare_candidates(catalog, current, comparison)
        if choice := comparison_choice(text):
            return _answer_comparison_choice(catalog, current, choice)
        if compared := current.get("compared_offers"):
            step = pair_followup(text)
            if not step and (compared.get("pending_choice") or {}).get("kind") in ("new", "renewal"):
                # Older open buttons used the literal SKU. Keep direct searches for unrelated SKUs intact.
                for sku in compared["offer_ids"]:
                    if text.casefold() == f"артикул {sku}".casefold():
                        step = PairStep("open", current["candidate_ids"].index(sku) + 1)
                        break
            if step:
                return _answer_saved_pair(catalog, current, step)
        current.pop("compared_offers", None)
    if _unclear_item(text):
        return _result("Уточните один нужный артикул. Пока не выбираю позицию.", _state(None), "A", "unknown")
    if unresolved_price_cap(text):
        return _result("Укажите один предел цены с валютой.", _state({"clarification": "price_cap"}),
                       "C" if selected_offer_id else "A", "unknown")
    if not selected_offer_id and (policy := store_policy(text)):
        return {**policy, "state": current}
    if not selected_offer_id and _OWNED_SUPPORT.search(text) and _ALREADY_OWNED.search(text):
        state = _state({"requirements": text, "clarification": "entitlement"})
        return _result(
            "Для уже купленного продукта нужна отдельная проверка договора техподдержки. "
            "В каталоге подходящая услуга пока не подтверждена. Уточните продукт и желаемый уровень поддержки.",
            state, "A", "unknown",
        )
    if not (product_hint or discovery_hint):
        from .manufacturer_code import fit_choice_turn

        if picked := fit_choice_turn(catalog, message, current, selected_offer_id=selected_offer_id):
            return picked
    if not (selected_offer_id or product_hint or discovery_hint):
        from .agent_evidence import exact_fit_answer

        if fit := exact_fit_answer(catalog, text):
            sku = (fit["assessment"]["ref"].removeprefix("catalog:")
                   if (fit.get("assessment") or {}).get("verdict") == "supported" else None)
            fit["state"] = _state({"requirements": text, "candidate_ids": [sku] if sku else [], "selected_offer_id": sku})
            return {**fit, "path": "A"}
        from .manufacturer_code import lookup as manufacturer_lookup

        if card := manufacturer_lookup(catalog, message, current):
            return card
    if not (product_hint or discovery_hint or selected_offer_id or requires_exact_item(text)):
        if current["clarification"] == "pdf_scope":
            if refined := pdf_scope.pdf_refinement(text, current["requirements"]):
                return _discover_pdf(catalog, *refined)
        if pdf := pdf_scope.pdf_request(text):
            return _discover_pdf(catalog, pdf, text)
        attachment_scope = current["clarification"] == "mail_attachment"
        if attachment_scope and mail_scope.mail_attachment_desktop_detail(text):
            targets = tuple(dict.fromkeys(PLATFORM.findall(current["requirements"])))
            platform = f" для {targets[0]}" if len(targets) == 1 else ""
            return _discover(catalog, "Нужен антивирус для проверки скачанных файлов" + platform, _state(None))
        attachment_followup = attachment_scope and mail_scope.mail_attachment_detail(text)
        attachment_request = f"{current['requirements'].rstrip(' .!?')}. {text}" if attachment_followup else text
        if attachment := mail_scope.mail_attachment_reply(attachment_request):
            state = _state({"path": "B", "clarification": "mail_attachment", "requirements": attachment_request})
            result = _result(attachment.answer, state, "B", attachment.status)
            if actions := attachment.actions:
                result["actions"] = actions
            return result
        guest_followup = current["clarification"] == "desktop_guest" and desktop_guest_detail(text)
        guest_request = f"{current['requirements'].rstrip(' .!?')}. {text}" if guest_followup else text
        if (question := desktop_guest_question(guest_request)) or guest_followup:
            state = _state({"path": "B", "clarification": "desktop_guest", "requirements": guest_request})
            return _result(question or "Уточните основную и гостевую ОС одной репликой.", state, "B", "clarify")
        if current["clarification"] == "backup_local" and backup_scope.starts_cloud_backup(text):
            return _discover(catalog, text, _state(None))
        if backup_scope.folder_recovery_request(text):
            same_backup = current["path"] == "B" and BACKUP.search(current["requirements"])
            return _discover(catalog, "резервное копирование. " + text, current if same_backup else _state(None))
    if (mail_scope.self_hosted_request(text)
            and not (selected_offer_id or requires_exact_item(text)
                     or _named_spans(mail_scope.without_local_host_version(text))[0])):
        return _discover(catalog, text, _state(None))
    term_scope = current["clarification"] == "purchase_term" or (current["path"] == "A" and current["candidate_ids"])
    if term_scope and current["requirements"] and not (selected_offer_id or product_hint or discovery_hint):
        if (clause := purchase_term_reply(text)) and (previous := purchase_term(current["requirements"])).duration:
            if current["selected_offer_id"]:
                current["clarification"] = "purchase_term"
                return _result("Укажите артикул выбранной позиции и нужный срок лицензии.", current, "A", "clarify")
            correction = purchase_term("Нужна лицензия " + clause)
            if correction.ambiguous:
                current.update(clarification="purchase_term", candidate_ids=[])
                return _result("Уточните один срок для покупки лицензии.", current, "A", "clarify")
            if correction.duration:
                return _consult_single(catalog, previous.lookup_text.rstrip(" .!?") + " " + clause)
    if current["path"] == "B" and not selected_offer_id:
        change = TURN_CHANGE.match(text)
        follow_up = text[change.end():] if change else text
        if current["clarification"] == "software_scope" and not change:
            if re.fullmatch(r"да[.!]?", follow_up):
                return _discover(catalog, "", current)
            if re.fullmatch(r"нет(?:[, ]+(?:(?:мне|нам) )?(?:нужна услуга|нужен (?:мастер|специалист)))?[.!]?", follow_up):
                return _result("Понял. Я помогаю подбирать программное обеспечение.",
                               _state({"path": "B"}), "B", "unknown")
        if not change and current["clarification"] == "mail_scope" and current["requirements"]:
            correction = _PLATFORM_CORRECTION_PREFIX.sub("", follow_up, count=1)
            if refined := mail_scope.refine_windows_server(correction, current["requirements"]):
                current["requirements"] = ""
                return _discover(catalog, refined, current)
            scope_only = mail_scope.without_deployment_refinement(follow_up)
            if scope_only != follow_up.strip(" .,;!?"):
                previous = current["requirements"]
                updated = _discovery_update(scope_only, previous) if scope_only else previous
                if updated is not None:
                    current["requirements"] = updated
                    return _discover(catalog, follow_up, current)
        if not change and current["clarification"] == "device_budget" and (
            _PACKAGE_BUDGET.fullmatch(follow_up.rstrip(" .!?")) or _PER_DEVICE_BUDGET.fullmatch(follow_up.rstrip(" .!?"))
        ):
            return _discover(catalog, follow_up, current)
        if science := discover_scientific_purpose(current["requirements"]):
            if revised := science.replace_duration(current["requirements"], follow_up):
                return _discover(catalog, revised, _state(None))
        if photo_editing.requested(current["requirements"]):
            if change and "теперь" not in change[0]:
                current = _state(None)
            elif (
                not requires_exact_item(follow_up)
                and not any(pattern.search(follow_up) for pattern, _ in TOPICS)
                and (revised := photo_editing.replace_constraints(current["requirements"], follow_up))
            ):
                return _discover(catalog, revised, _state(None))
        if current["clarification"] == "goal" and file_history.separate_goals(current["requirements"]):
            priority = re.match(r"^(?:давайте\s+)?(?:сначала|только)\s+", follow_up)
            if priority and not file_history.separate_goals(follow_up):
                return _discover(catalog, follow_up[priority.end():], _state(None))
        if current["clarification"] == "file_history" and not change and not requires_exact_item(follow_up):
            if file_history.mentions_handy_copy(follow_up):
                current.update(candidate_ids=[], selected_offer_id=None)
                answer, status = file_history.HANDY_RESTORE_STEPS, "answered"
                if follow_up.endswith("?"):
                    answer, status = "Наличие копии по переписке не подтверждено. " + answer, "unknown"
                return _result(answer, current, "B", status,
                               documentation=file_history.FILE_HISTORY_SOURCES[1:])
            if re.match(r"^(?:на будущее\b|(?:хочу|нужно) настроить\b)", follow_up):
                return _discover(catalog, "хранить прошлые версии файлов. " + follow_up, _state(None))
            if not _named_spans(follow_up)[0] or re.fullmatch(PLATFORM.pattern + r"[.!?]?", follow_up):
                return _discover(catalog, follow_up, current)
        same_goal = not change or "теперь" in change[0]
        previous = current["requirements"]
        if (same_goal and previous and not current["selected_offer_id"]
                and current["clarification"] not in {"goal", "goal_priority"}
                and not VM_HOST_CONTEXT.search(previous)):
            correction = _PLATFORM_CORRECTION_PREFIX.sub("", follow_up, count=1)
            if amendment := platform_amendment.parse(correction):
                scoped = f"для {amendment.target}{amendment.trailing_constraints}"
                if amendment.previous and amendment.has_alternative():
                    current.update(clarification="scope", candidate_ids=[])
                    return _result("Какую из новых ОС использовать для подбора с прежними условиями?",
                                   current, "B", "clarify")
                if not PLATFORM.search(amendment.trailing_constraints):
                    updated = _discovery_update(scoped, previous)
                    if updated is not None:
                        if amendment.previous and set(PLATFORM.findall(_clean(previous))) != {amendment.previous}:
                            current.update(clarification="scope", candidate_ids=[])
                            return _result("Уточните, для какой ОС продолжить подбор с прежними условиями.",
                                           current, "B", "clarify")
                        current["requirements"] = updated
                        return _discover(catalog, scoped, current)
        explicit_scope = (
            re.match(r"^(?:для|под|на|только|не|без)\b", follow_up)
            or COUNT.search(follow_up) or license_devices.DEVICE_COUNT.search(follow_up) or BUDGET.search(follow_up)
            or _license_request(follow_up)[1] in LICENSE_LABELS
        )
        if (change and explicit_scope) or (not change and not current["selected_offer_id"] and (
            explicit_scope or current["clarification"]
        )):
            if current["clarification"] == "device_unit" and license_devices.requested_devices(follow_up)[0]:
                previous = _DISCOVERY_USER_CLAUSE.sub(" ", previous)
            updated = _discovery_update(follow_up, previous, same_goal=same_goal)
            if updated is not None and current["requirements"]:
                current["requirements"] = updated
                return _discover(catalog, follow_up, current)
        if change:
            current = _state(None)
            text = message = follow_up
        elif current["clarification"] == "scope" and VM_HOST_CONTEXT.search(text) and not requires_exact_item(text):
            previous_purpose = discover_purpose(current["requirements"])
            if previous_purpose and previous_purpose.key == "vm_backup":
                return _discover(catalog, text, current)
    if discovery_hint:
        discovery_state = current if current["path"] == "B" else _state(None)
        return _discover(catalog, discovery_hint + ". " + text, discovery_state)
    if not (selected_offer_id or product_hint or requires_exact_item(text)):
        if accounting := accounting_request(text):
            return _select_accounting_primary(catalog, accounting, text)
        if current["clarification"] == "accounting_family":
            previous_accounting = accounting_request(current["requirements"])
            if previous_accounting and previous_accounting.generic:
                accounting_detail = f"{previous_accounting.query} {text}"
                if accounting := accounting_request(accounting_detail):
                    return _select_accounting_primary(catalog, accounting, accounting_detail)
        if request := windows_desktop_request(text):
            return _select_windows_desktop(catalog, request)
        if current["clarification"] == "windows_desktop" and (reply := windows_desktop_reply(text)):
            previous_text = current["requirements"].casefold().removeprefix("windows ")
            previous = windows_desktop_reply(previous_text) or WindowsDesktopRequest()
            return _select_windows_desktop(catalog, merge_windows_desktop(previous, reply))
    if not (selected_offer_id or current["selected_offer_id"] or product_hint):
        office_followup = (office_family_detail(text, current["requirements"])
                          if current["clarification"] == "office_family" else None)
        family = None if office_followup else windows_family(text)
        if current["clarification"] == "windows_family":
            if current["query"] == "windows server":
                if release := windows_server_release_reply(text.removeprefix("windows server ")):
                    no_cal = " без CAL" if NO_CAL.search(current["requirements"]) else ""
                    return _consult_single(catalog, f"Windows Server {release}{no_cal}")
            elif current["query"] == "windows" and (use_case := windows_use_case(text)):
                if use_case == "desktop":
                    return _select_windows_desktop(catalog, WindowsDesktopRequest())
                family = "windows server"
        if family:
            scope = _state({"query": family, "requirements": text, "clarification": "windows_family"})
            if family == "windows server":
                prefix = "Подбираю серверную лицензию без CAL. " if NO_CAL.search(text) else ""
                question = prefix + "Уточните версию и редакцию Windows Server или назначение сервера."
            else:
                question = "Windows нужна для рабочих ПК или для сервера?"
            return _result(question, scope, "A", "clarify")
        office_request = text
        if office_followup:
            office_request = current["requirements"].rstrip(" .!?") + ", " + office_followup
        if question := office_family_question(office_request):
            scope = _state({"query": "microsoft office", "requirements": office_request, "clarification": "office_family"})
            if office_home_windows_request(office_request):
                rows = catalog.search("microsoft office для дома", limit=3, accepts=lambda row: (
                    row.get("available") is True and office_home_edition(row["name"])
                    and license_lifecycle(row).kind == "new" and license_devices.fixed_package_size(row) == 1
                    and license_devices.supports_devices(row, 1) and _documented_catalog_platform(row, "windows")
                ))
                if rows:
                    scope.update(clarification="", candidate_ids=[row["offer_id"] for row in rows])
                    return _result("Нашёл домашнюю лицензию Microsoft Office для Windows на один ПК.",
                                   scope, "A", "results", rows)
            return _result(question, scope, "A", "clarify")
    exact_selection = _short(selected_offer_id, 128)
    if exact_selection and exact_selection not in current["candidate_ids"]:
        return _result("Выберите один из вариантов текущей подборки.", current, "C", "clarify")
    if not product_hint and not requires_exact_item(text) and FACT_QUESTION.search(text):
        if ordinal := ordinal_reference(text):
            current["clarification"] = "selected_catalog_fact"
            if ordinal.ambiguous or ordinal.position is None or ordinal.position > len(current["candidate_ids"]):
                return _result("Уточните номер одной позиции из текущей подборки.", current, "C", "clarify")
            referenced = current["candidate_ids"][ordinal.position - 1]
            if (exact_selection and exact_selection != referenced) or _named_spans(text)[0] or PLATFORM.search(text):
                return _result(
                    "Уточните, о какой позиции из текущей подборки вы спрашиваете.",
                    current, "C", "clarify",
                )
            offer = catalog.get(referenced)
            if offer is None or _short(offer.get("offer_id"), 128) != referenced:
                return _result("Позиция больше не подтверждается в каталоге. Уточните артикул.",
                               current, "C", "unknown")
            current["selected_offer_id"] = referenced
            return _answer_question(text, current, offer, catalog=catalog)
    if not product_hint and (selected := exact_selection or current["selected_offer_id"]):
        if question := _selected_catalog_fact(text):
            return _answer_selected_catalog_fact(catalog, current, selected, question)
    if not (selected_offer_id or product_hint or requires_exact_item(text) or FACT_QUESTION.search(text)):
        year = _windows_cal_year(text)
        if year and (scope := requested_cal_scope(text)):
            return _select_windows_cal(catalog, text, year, scope)
        if current.get("cal_year") and (scope := requested_cal_scope(text, follow_up=True)):
            return _select_windows_cal(catalog, text, current["cal_year"], scope)
    term = purchase_term(text)
    if term.ambiguous:
        current.update(clarification="purchase_term", candidate_ids=[], selected_offer_id=None)
        return _result("Уточните один срок для покупки лицензии.", current,
                       "C" if exact_selection else "A", "clarify")
    search_text, requested_license = _license_request(term.lookup_text)
    query = _query(search_text, named_product=True)
    if product_hint and _clean(product_hint) in text:
        query = _clean(product_hint)
    count = COUNT.search(text)
    devices, ambiguous_devices = license_devices.requested_devices(text)
    private_device_buyer = bool(devices and license_devices.DEVICE_PURPOSE.search(text))
    if private_device_buyer and not product_hint:
        query = _query(license_devices.DEVICE_PURPOSE.sub(" ", search_text), named_product=True)
    budget = BUDGET.search(text)
    required_platforms = PLATFORM_REQUIREMENT.findall(text)
    mail_name = _MDAEMON.search(text)
    request_mail = bool(mail_name and not _MDAEMON_OTHER.search(text))
    mail_expiry = lifecycle_intent(text).expiry if current["mail_seats"] else None
    if current["mail_seats"] and _MAIL_SHORT_NEW.fullmatch(text.rstrip(" .!?")):
        requested_license = "new"
    if request_mail and (
        REJECT_ITEM_BEFORE.search(re.sub(r"\bлицензи\w*\s*$", "", text[:mail_name.start()]))
        or REJECT_ITEM_AFTER.search(text[mail_name.end():])
    ):
        return _result("Уточните, какой продукт нужен вместо MDaemon.", _state(None), "A", "unknown")
    follow_mail = bool(current["mail_seats"] and (
        request_mail or (
            (requested_license or count or budget or _MAIL_ALLOW_LARGER.search(text)
             or required_platforms or mail_expiry or term.duration)
            and _mail_scope_only(search_text)
        )
    ))
    if (
        not selected_offer_id and not requires_exact_item(text) and not devices and not ambiguous_devices
        and ((request_mail and count) or follow_mail)
    ):
        seats = int(count[1]) if count else current["mail_seats"]
        return _select_mdaemon(catalog, text, seats, current, requested_license, continue_topic=follow_mail)
    device_platform_update = required_platforms and current["device_count"] and not FACT_QUESTION.search(text)
    if (count or devices or budget or device_platform_update or requested_license) and not query and current["path"] == "A":
        query = current["query"]
        requested_license = requested_license or current["license_kind"]
    if not count and not devices and not ambiguous_devices and query in {"", current["query"]}:
        devices = current["device_count"]
    if devices and query in {"", current["query"]}:
        private_device_buyer = private_device_buyer or current["device_personal"]
    if ambiguous_devices or (devices and count):
        if not selected_offer_id and not requires_exact_item(text) and _GENERIC_ANTIVIRUS_NEED.search(text):
            return _discover(catalog, text, _state(None))
        if (current["path"] == "B" and _desktop_antivirus(current["requirements"])
                and not (selected_offer_id or _named_spans(text)[0] or requires_exact_item(text))):
            current.update(selected_offer_id=None, candidate_ids=[], clarification="device_scope")
            return _result("Уточните число устройств и единицу лицензирования.", current, "B", "clarify")
        return _result("Уточните число устройств и единицу лицензирования.", _state({"query": query}), "A", "clarify")
    exclude_cal = bool(NO_CAL.search(text) or NO_CAL.search(query))
    if exclude_cal:
        query = _words(NO_CAL.sub(" ", query))
    remembered_query = query + " без cal" if exclude_cal else query
    entitlements = _catalog_entitlement_questions(text)
    facts = any(match.search(text) for _, match, _ in FACTS) or PLATFORM.search(text) or _outside_catalog_duration(text) or entitlements
    domestic_analogue = DOMESTIC.search(text) and "аналог" in text
    exact_field = _exact_catalog_field(text)
    other_fact_question = bool(facts and FACT_QUESTION.search(text) and not domestic_analogue)
    fact_question = bool(exact_field or other_fact_question)
    compatibility_question = fact_question and (FACTS[4][1].search(text) or _exact_sku_platform_ask(text))
    previous_id = exact_selection or current["selected_offer_id"]
    referenced_wording = _SELECTED_CARD_REFERENCE.sub(" ", text)
    referenced_fact = (
        referenced_wording != text and FACT_QUESTION.search(text) and not requires_exact_item(text)
        and not _named_spans(referenced_wording)[0]
    )
    context_question = referenced_fact or ((facts or "подробнее" in text) and not query and not requested_license)
    change_subject = re.search(r"\b(?:теперь|другой продукт)\b", text) and query
    if previous_id and (exact_selection or context_question) and not domestic_analogue and not change_subject:
        selected = catalog.get(previous_id)
        if selected is not None:
            if exact_selection and fact_question and not _agrees_with_reference(selected, text):
                return _result(
                    "Название или артикул в вопросе расходятся с выбранной карточкой. Уточните нужную позицию.",
                    _state(None), "C", "unknown",
                )
            if requested_license == "ambiguous" or (
                requested_license and license_lifecycle(selected).kind != requested_license
            ):
                return _result(LICENSE_QUESTION, _state({"query": current["query"]}), "C", "unknown")
            if _unclear_count(text) or (
                count and _too_many_users(
                    selected, int(count[1]),
                    include_mail_package=bool(MAIL_SERVER.search(_catalog_text(selected))),
                )
            ) or (
                devices and not license_devices.supports_devices(selected, devices, private_buyer=private_device_buyer)
            ) or (
                count and license_devices.requires_device_evidence(selected) and not _fits_user_count(selected, int(count[1]))
            ) or (
                budget and not _within_budget(selected, budget, count[1] if count else str(devices) if devices else None)
            ):
                result = _result(
                    "Выбранная позиция не подтверждает ограничения запроса.",
                    _state({"query": current["query"]}), "C", "unknown",
                )
                result["evaluated_offer_id"] = selected["offer_id"]
                return result
            current["selected_offer_id"] = previous_id
            return _answer_question(referenced_wording if referenced_fact else text, current, selected, exact_field=exact_field, catalog=catalog)
    if referenced_fact:
        if previous_id:
            current.update(selected_offer_id=None, candidate_ids=[])
        current["clarification"] = "selected_catalog_fact"
        return _result("Выберите карточку или укажите название либо артикул нужной позиции.", current, "C", "clarify")
    if context_question and current["candidate_ids"] and not domestic_analogue:
        rows = [row for offer_id in current["candidate_ids"] if (row := catalog.get(offer_id))]
        return _result("Выберите позицию, чтобы уточнить её характеристики.", current, "C", "clarify", rows)
    topics = any(pattern.search(text) for pattern, _ in TOPICS)
    strict_item = requires_exact_item(text)
    anchored_rows = []
    name = None
    rejected_name = False
    strict_name = strict_item and "именно" in text and not SKU_REFERENCE.search(text)
    if not strict_item or strict_name:
        names, rejected_name = _named_spans(search_text)
        if len(names) > 1 or (rejected_name and not names):
            return _result("Уточните одно нужное название и редакцию.", _state(None), "A", "unknown")
        if len(names) == 1:
            name = names[0]
        if confirmed_name:
            name = confirmed_name
        if name and (strict_name or confirmed_name or name != query):
            anchored_rows = catalog.search(name, limit=32 if requested_license or exclude_cal or term.duration else MAX_CANDIDATES,
                                           accepts=lambda row: _exact_catalog_title(row, name) if strict_name else title_has_name(row, name.split()))
            if anchored_rows:
                query = name
                remembered_query = query + " без cal" if exclude_cal else query
            elif confirmed_name:
                return _result("Каталог больше не подтверждает это название. Уточните артикул.", _state(None), "A", "unknown")
    if not strict_item and not anchored_rows and not rejected_name:
        if (
            file_history.requested(text) or file_history.separate_goals(text)
            or photo_editing.requested(text) or discover_scientific_purpose(text)
            or (BACKUP.search(text) and backup_scope.excludes_cloud(text))
        ):
            return _discover(catalog, text, _state(None))
    if not strict_item and not anchored_rows and not rejected_name and not fact_question:
        if discover_purpose(text) or purpose_conflict(text):
            return _discover(catalog, text, _state(None))
        if not requested_license or not query:
            if current["path"] == "B" and (current["clarification"] or domestic_analogue):
                return _discover(catalog, text, current)
            if DISCOVERY.search(text) and (topics or not query):
                return _discover(catalog, text, _state(None))
        generic_query = GENERIC_NEED.sub(" ", query)
        for pattern, _ in TOPICS:
            generic_query = pattern.sub(" ", generic_query)
        if topics and not _words(generic_query):
            return _discover(catalog, text, _state(None))
    if _unclear_count(text):
        return _result(COUNT_QUESTION, _state({"path": "A", "query": remembered_query}), "A", "clarify")
    if requested_license == "ambiguous":
        return _result(LICENSE_QUESTION, _state({"path": "A", "query": remembered_query}), "A", "clarify")
    lookup_limit = 32 if exclude_cal or requested_license or term.duration else MAX_CANDIDATES
    if devices and query and not strict_item and not rejected_name:
        rows = catalog.search(
            query, limit=lookup_limit,
            accepts=lambda row: _matches_title(row, query)
            and license_devices.supports_devices(row, devices, private_buyer=private_device_buyer),
        )
        relaxed = False
    elif anchored_rows or rejected_name or (strict_name and name):
        rows, relaxed = anchored_rows, False
    else:
        rows, relaxed = _known(catalog, message, query, limit=lookup_limit)
    if relaxed and strict_item:
        rows = []
    if strict_item and SKU_REFERENCE.search(text) and rows:
        rows = [row for row in rows if _agrees_with_reference(row, text)]
        if not rows:
            return _result(
                "Название и артикул указывают на разные позиции. Уточните нужную редакцию или артикул.",
                _state(None), "C" if other_fact_question else "A", "unknown",
            )
        if exact_field and len(rows) > 1:
            return _result("Код относится к нескольким позициям. Уточните артикул.", _state(None), "C", "unknown")
    if requested_license and query and not strict_item and not relaxed and not any(
        license_lifecycle(row).kind == requested_license for row in rows
    ):
        # Exact-name FTS can stop at a base SKU and omit named sibling variants.
        # The one targeted query still requires the same product identity.
        focused = catalog.search(f"{query} {LICENSE_SEARCH_HINTS[requested_license]}", limit=lookup_limit)
        rows = [row for row in focused if _matches_title(row, query)
                and license_lifecycle(row).kind == requested_license] or rows
    corrected = None
    keyboard_correction = False
    recovery_query = name or query
    if not rows and recovery_query and not strict_item and hasattr(catalog, "recover"):
        if recovery := catalog.recover(recovery_query, limit=lookup_limit, explicit_sku=bool(SKU_REFERENCE.search(text))):
            corrected = recovery.query
            keyboard_correction = recovery.requires_name_confirmation
            query = corrected
            rows = recovery.offers
    if not rows:
        if devices:
            return _result(
                f"Не нашёл подтверждённой позиции на {devices} устройств. Уточните редакцию или число устройств.",
                _state({"query": remembered_query, "device_count": devices,
                        "device_personal": private_device_buyer, "license_kind": requested_license}), "A", "unknown",
            )
        if fact_question and (SKU_REFERENCE.search(text) or name):
            return _result("Не удалось подтвердить позицию по этому названию или артикулу.", _state(None), "C", "unknown")
        if not strict_item and not requested_license and not rejected_name and (DISCOVERY.search(text) or topics):
            return _discover(catalog, text, _state(None))
        if not (strict_item or name or product_hint or rejected_name or requested_license):
            scope = discovery_goals.activity_scope(text)
            if scope == "software" or (scope and required_platforms):
                return _discover(catalog, text, _state(None))
            if scope:
                state = _state({"path": "B", "requirements": text, "clarification": "software_scope"})
                return _result("Вы подбираете программу для этой задачи? Если да, укажите операционную систему "
                               "или число пользователей.", state, "B", "clarify")
        return _result(
            "Точного варианта в каталоге не найдено. Уточните название, артикул или задачу.",
            _state({"path": "A", "query": remembered_query, "license_kind": requested_license}), "A", "clarify",
        )
    count_confirmed = False
    if required_platforms and re.search(r"\b(?:не|без)\s+(?:для|под|на)\s+" + PLATFORM.pattern, text):
        return _result(
            "Уточните операционную систему, которую должна поддерживать выбранная позиция.",
            _state({"path": "A", "query": query}), "A", "clarify",
        )
    if count and query and not relaxed:
        focused = [] if strict_item else catalog.search(f"{query} {count[1]}", limit=lookup_limit)
        combined = {row["offer_id"]: row for row in (*focused, *rows)}
        fitted = [row for row in combined.values() if _fits_user_count(row, int(count[1]))]
        if fitted:
            count_confirmed = True
            rows = fitted[:lookup_limit]
    if count:
        rows = [row for row in rows if not _too_many_users(row, int(count[1]))
                and (not license_devices.requires_device_evidence(row) or _fits_user_count(row, int(count[1])))]
    if devices:
        rows = [row for row in rows if license_devices.supports_devices(row, devices, private_buyer=private_device_buyer)]
    if confirmed_name:
        rows = [row for row in rows if title_has_name(row, confirmed_name.split())]
    if required_platforms and not compatibility_question:
        compatible = any if "или" in text else all
        rows = [row for row in rows if compatible(_supports_platform(row, os) for os in required_platforms)]
    if budget:
        had_candidates = bool(rows)
        quantity_for_budget = count[1] if count else str(devices) if devices else None
        rows = [row for row in rows if _within_budget(row, budget, quantity_for_budget)]
        if had_candidates and not rows:
            capped = _state({"query": remembered_query, "requirements": text, "clarification": "price_cap"})
            return _result("Подтверждённой позиции в указанном бюджете не нашёл. "
                           "Могу проверить другой артикул или новый предел цены.",
                           capped, "C" if fact_question else "A", "unknown")
    if term.duration:
        rows = [row for row in rows if _confirmed_purchase_term(row, term.duration)]
        if not rows:
            unresolved = _state({"query": remembered_query, "requirements": text, "clarification": "purchase_term"})
            return _result("Подходящая запись каталога с запрошенным сроком лицензии не подтверждена. "
                           "Уточните артикул или допустимый срок.", unresolved, "C" if fact_question else "A", "unknown")
    if exclude_cal:
        rows = [row for row in rows if not CLIENT_LICENSE.search(_clean(row["name"]))]
    if not strict_item and (cal_year := _windows_cal_year(text)):
        rows = [row for row in rows if _windows_cal_year(_clean(row["name"])) == cal_year]
    if requested_license and rows:
        rows = [row for row in rows if license_lifecycle(row).kind == requested_license]
        if not rows:
            unresolved = _result(
                f"Для запроса не нашёл подтверждённый тип «{LICENSE_LABELS[requested_license]}». "
                "Уточните артикул или редакцию.",
                _state({"path": "A", "query": remembered_query, "license_kind": requested_license}), "A", "unknown",
            )
            unresolved["reason_code"] = "license_type_unconfirmed"
            return unresolved
    if not ADD_ON.search(query):
        primary = [row for row in rows if not ADD_ON.search(_clean(row["name"]))]
        if primary:
            rows = primary
    returns_candidates = len(rows) > 1 or relaxed or corrected or (count and not count_confirmed)
    if fact_question and rows and entitlements and returns_candidates:
        return _unconfirmed_catalog_entitlements(_state({"query": remembered_query}), entitlements)
    if fact_question and rows and FACTS[2][1].search(text) and returns_candidates:
        scopes = [_catalog_price_scope(row, text, remembered_query) for row in rows]
        rows = [row for row, scope in zip(rows, scopes, strict=True) if not scope]
        if not rows:
            blocked = tuple(dict.fromkeys(platform for scope in scopes for platform in scope))
            return _blocked_catalog_price(_state({"query": remembered_query}), text, blocked)
    rows = rows[:MAX_CANDIDATES]
    if not rows:
        if devices:
            return _result(
                f"Для {devices} устройств подходящая позиция с указанными условиями не подтверждена. "
                "Уточните артикул, платформу или допустимую редакцию.",
                _state({"query": remembered_query, "device_count": devices,
                        "device_personal": private_device_buyer, "license_kind": requested_license}), "A", "unknown",
            )
        return _result(
            ("Для указанного числа пользователей подходящее лицензирование не подтверждено. " if count else
             "В каталоге не удалось подтвердить ни одной позиции с указанными ограничениями. ") +
            "Уточните версию ОС, валюту или порядок расчёта лицензии.",
            _state({"path": "A", "query": remembered_query}), "A", "unknown",
        )
    current = _state({"path": "A", "query": remembered_query, "license_kind": requested_license,
                      "device_count": devices, "device_personal": private_device_buyer,
                      "candidate_ids": [row["offer_id"] for row in rows]})
    if corrected:
        current["candidate_ids"] = []
        if keyboard_correction:
            current["query"] = corrected
            confirmation = keyboard_confirmation(current, message=message, typed=recovery_query)
            if confirmation:
                current.update(clarification="keyboard_name", requirements=confirmation[0])
                return _result(f"Похоже, вы имели в виду «{corrected}». Подтвердите запрос «{confirmation[0]}».",
                               current, "A", "clarify", rows)
            return _result(f"Похоже, вы имели в виду «{corrected}». Введите это название вместе с нужными условиями.",
                           current, "A", "clarify", rows)
        return _result(
            f"Возможно, вы имели в виду «{corrected}». Подтвердите название и нужные параметры.",
            current, "A", "clarify", rows,
        )
    if relaxed:
        return _result(
            "Запрошенную редакцию подтвердить не удалось. Показываю позиции из найденного семейства. "
            "Подойдёт другая редакция или у вас есть точный артикул?", current, "A", "clarify", rows,
        )
    if count and not count_confirmed:
        return _result(
            f"Подтверждённый вариант на {count[1]} пользователей не нашёл. "
            "Показываю найденные позиции, чтобы сверить единицу лицензирования или точный артикул.",
            current, "A", "clarify", rows,
        )
    if term.duration:
        current["requirements"] = _short(text, 700)
    if len(rows) == 1:
        if not devices:
            current["selected_offer_id"] = rows[0]["offer_id"]
        if fact_question:
            return _answer_question(text, current, rows[0], exact_field=exact_field, catalog=catalog)
    elif fact_question:
        return _result("В каталоге есть несколько позиций. Выберите артикул для точного ответа.", current, "C", "clarify", rows)
    answer = f"Найдено позиций в каталоге — {len(rows)}."
    if devices:
        answer += f" Эти позиции подтверждают лицензирование для {devices} устройств."
    if count:
        answer += f" Эти варианты подтверждают лицензию на {count[1]} пользователей либо больший лимит."
    if requested_license:
        answer += f" Тип по каталогу — {LICENSE_LABELS[requested_license]}."
    answer += " Выберите позицию, если нужно уточнить редакцию и условия лицензии."
    return _result(answer, current, "A", "results", rows)
