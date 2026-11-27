"""Catalogue-backed discovery for corporate PDF software."""

from dataclasses import dataclass
import re

from .references import PLATFORM, SKU_REFERENCE


DOCUMENTATION = ({"title": "Master PDF Editor — просмотр и редактирование текста PDF",
                  "url": "https://code-industry.net/masterpdfeditor/"},)
COMMANDER_DOCUMENTATION = (
    {"title": "PDF Commander Бизнес — настройка, подпись и лицензирование",
     "url": "https://pdf-editor.su/b2b.php"},
    {"title": "PDF Commander — системные требования линейки", "url": "https://pdf-editor.su/"},
)
_PDF = re.compile(r"\b(?:pdf|пдф)\b")
_ACROBAT = re.compile(r"\b(?:adobe\s+)?acrobat(?:\s+pro)?\b")
_REPLACEMENT = re.compile(r"\b(?:замен\w*|альтернатив\w*|аналог\w*|вместо)\b")
_EDIT = re.compile(r"\b(?:редактор\w*|редактир\w*|править|изменять|менять)\b")
_VIEW = re.compile(r"\b(?:просмотр\w*|просматрив\w*|чтени\w*|читать|читалк\w*)\b")
_NO_EDIT = re.compile(r"без\s+редактирован\w*|не\s+(?:будем\s+)?редактиров\w*|редактировать(?:\s+документы)?\s+не\s+будем")
_SIGN = re.compile(r"\b(?:подписывать|подписать|подпис\w*\s+документ\w*|электронн\w*\s+подпис\w*|кэп|укэп|эцп)\b")
_OFFLINE = re.compile(r"\b(?:оф[ф]?лайн\w*|offline|без\s+(?:(?:доступа|подключения)\s+к\s+)?интернет\w*|автономн\w*)\b")
_ORIGIN = re.compile(r"\b(?:российск\w*|отечественн\w*|реестр\w*)\b")
_DISCOVERY = re.compile(r"\b(?:нуж\w*|ищ\w*|подбер\w*|подобрать|посовет\w*|требуется|хотим|порекоменду\w*)\b")
_REFERENCE = re.compile(r"\b(?:артикул\w*|sku|выбранн\w*|указанн\w*|перв(?:ый|ого)|втор(?:ой|ого)|вариант\s+\d+)\b")
_EXACT_FACT = re.compile(r"\b(?:сколько\s+стоит|какая\s+цена|какая\s+версия|есть\s+ли\s+в\s+наличии)\b")
_PLATFORM_RANGE = re.compile(PLATFORM.pattern + r"\s*[-–—]\s*(?:\d|" + PLATFORM.pattern + ")")
_ALLOW_INTERNET = re.compile(r"(?:доступ\s+в\s+интернет|интернет)\s+допустим[.!]?")
_DESKTOP_WINDOWS = {"windows", "windows 10", "windows 11"}
_WINDOWS_REFINEMENT = re.compile(r"(?:нет,\s*)?(?:(?:у нас|у меня)\s+)?(windows (?:10|11))")
_OFFLINE_REFINEMENT = re.compile(r"(?:только\s+)?(?:оф[ф]?лайн|offline|без интернета|без доступа к интернету)")
_SIGNING_REFINEMENT = re.compile(r"(?:(?:требуется|нужна)\s+)?(у?кэп)")
# Remaining words are requirements we have no positive evidence for.
_CONTEXT = re.compile(
    r"\b(?:нам|мне|я|мы|для|на|в|и|с|к|под|по|из|а|но|как|без|не|будем|чтобы|только|"
    r"нов\w*|программ\w*|приложени\w*|решени\w*|инструмент\w*|пакет\w*|по|"
    r"компани\w*|корпоративн\w*|бизнес\w*|офис\w*|бухгалтер\w*|сотрудник\w*|"
    r"рабоч\w*|мест\w*|пк|компьютер\w*|ос|систем\w*|договор\w*|текст\w*|документ\w*|файл\w*|"
    r"есть|ли|пожалуйста|доступ\w*|интернет\w*|покупк\w*)\b"
)


@dataclass(frozen=True)
class PdfRequest:
    purpose: str
    platforms: tuple[str, ...]
    offline: bool
    domestic: bool
    signing: bool
    other_constraints: bool


@dataclass
class PdfAssessment:
    matches: list[dict]
    partial: list[dict]
    missing: tuple[str, ...]


def pdf_request(text: str) -> PdfRequest | None:
    text = " ".join(text.casefold().replace("ё", "е").split())
    alternative = bool(_ACROBAT.search(text) and _REPLACEMENT.search(text))
    if (not (_PDF.search(text) or alternative) or not _DISCOVERY.search(text)
            or SKU_REFERENCE.search(text) or _REFERENCE.search(text) or _EXACT_FACT.search(text)):
        return None
    scope = _ACROBAT.sub(" ", text) if alternative else text
    # Preserve direct product queries (e.g. PDF Commander, ABBYY or Foxit).
    generic = PLATFORM.sub(" ", _OFFLINE.sub(" ", _PDF.sub(" ", scope)))
    if re.search(r"[a-z]", generic) or re.search(r"\b(?:коммандер|сетер[еэ]|фоксит|акробат)\b", generic):
        return None
    positive = _NO_EDIT.sub(" ", scope)
    edit, view, sign = bool(_EDIT.search(positive)), bool(_VIEW.search(positive)), bool(_SIGN.search(positive))
    if not (edit or view or sign):
        return None
    platforms = tuple(dict.fromkeys(PLATFORM.findall(scope)))
    residue = positive
    for pattern in (PLATFORM, _EDIT, _VIEW, _SIGN, _OFFLINE, _ORIGIN, _REPLACEMENT, _DISCOVERY, _PDF, _CONTEXT):
        residue = pattern.sub(" ", residue)
    # An omitted condition can be clarified; changing its polarity can select the wrong OS or product.
    unsupported = (re.search(r"\b(?:не|кроме|исключая)\b", positive)
                   or _PLATFORM_RANGE.search(positive)
                   or re.search(r"\bбез\b", _OFFLINE.sub(" ", positive))
                   or re.search(r"\bтолько\s+(?:для\s+)?(?:чтения|просмотра)\b", positive)
                   or re.search(r"\w", residue))
    return PdfRequest("edit" if edit else "view" if view else "sign", platforms, bool(_OFFLINE.search(scope)),
                      bool(_ORIGIN.search(scope)), sign, bool(unsupported))


def pdf_refinement(text: str, requirements: str) -> tuple[PdfRequest, str] | None:
    previous = pdf_request(requirements)
    if previous is None:
        return None
    wording = " ".join(text.casefold().split()).rstrip(" .!?")
    scope = " ".join(requirements.casefold().replace("ё", "е").split()).rstrip(" .!?")
    windows = _WINDOWS_REFINEMENT.fullmatch(wording)
    if previous.offline and _ALLOW_INTERNET.fullmatch(wording):
        updated = _OFFLINE.sub(" ", requirements.casefold().replace("ё", "е"))
        updated = " ".join(re.sub(r"(?<!\w)[-–—](?=[а-я])", "", updated).split())
    elif _OFFLINE_REFINEMENT.fullmatch(wording):
        updated = scope if previous.offline else f"{scope} без интернета"
    elif signing := _SIGNING_REFINEMENT.fullmatch(wording):
        updated = f"{scope} с {signing[1]}"
    elif not previous.platforms and (windows or PLATFORM.fullmatch(wording)):
        platform = windows[1] if windows else wording
        updated = f"{scope} для {platform}"
    elif (windows and len(previous.platforms) == 1 and previous.platforms[0] in _DESKTOP_WINDOWS
          and len(PLATFORM.findall(scope)) == 1):
        updated = PLATFORM.sub(windows[1], scope, count=1)
    else:
        return None
    request = pdf_request(updated)
    return (request, updated) if request else None


def _eligible(row: dict) -> bool:
    attrs = row.get("attrs") or {}
    offer_id = str(row.get("offer_id") or "")
    return bool(
        row.get("available") is True and row.get("vendor") == "Code Industry"
        and isinstance(row.get("source_revision"), str) and row["source_revision"].strip()
        and re.match(r"^code industry master pdf editor\s*\(", str(row.get("name")).casefold())
        and row.get("category") == "Текстовые редакторы"
        and attrs.get("Тип организации") == "Коммерческая"
        and attrs.get("Тип лицензии") in {"Полная версия", "Подписка"}
        and offer_id.isascii() and offer_id.isdigit()
        and row.get("url") == f"https://store.softline.ru/codeindustry/-{offer_id}/"
    )


def assess_pdf(catalog, request: PdfRequest) -> PdfAssessment:
    def suitable(row):
        if not _eligible(row):
            return False
        source = str(row["attrs"].get("Операционная система") or "").casefold()
        return all(re.search(r"(?<!\w)" + re.escape(platform) + r"(?![\w.])", source)
                   for platform in request.platforms)

    rows = catalog.search("Master PDF Editor", limit=6, diversify=True, accepts=suitable)
    missing = []
    if request.offline:
        missing.append("автономная работа и активация без интернета")
    if request.signing:
        missing.append("тип электронной подписи и совместимость сертификата")
    if request.domestic:
        # A Russian-language interface or supplier name does not establish legal origin.
        missing.append("российское происхождение или запись в реестре российского ПО")
    if request.other_constraints:
        missing.append("дополнительные условия запроса")
    if not rows:
        missing.append("доступная коммерческая лицензия для требуемой платформы")
    return PdfAssessment([] if missing else rows, rows if missing else [], tuple(missing))


def commander_reference(catalog, request: PdfRequest) -> dict | None:
    """Find a referenced Business Windows license without treating family details as SKU proof."""
    if (request.other_constraints or not (request.domestic or request.offline or request.signing)
            or set(request.platforms) - {"windows", "windows 10", "windows 11"}):
        return None

    def eligible(row):
        attrs = row.get("attrs") or {}
        offer_id = str(row.get("offer_id") or "")
        return (
            row.get("available") is True and row.get("vendor") == "AMS Software"
            and isinstance(row.get("source_revision"), str) and bool(row["source_revision"].strip())
            and str(row.get("name", "")).casefold().startswith("ams software pdf commander бизнес (бессрочная лицензия)")
            and attrs.get("Операционная система") == "Windows" and attrs.get("Конечный пользователь") == "Юрлицо"
            and attrs.get("Тип организации") == "Коммерческая" and attrs.get("Тип лицензии") == "Полная версия"
            and offer_id.isascii() and offer_id.isdigit()
            and row.get("url") == f"https://store.softline.ru/ams-software/-{offer_id}/"
        )

    rows = catalog.search("pdf commander бизнес бессрочная лицензия", limit=1, accepts=eligible)
    return rows[0] if rows else None
