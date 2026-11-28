"""Ground a comparison in two already selected catalog views."""

import hashlib
import re
from collections.abc import Mapping
from dataclasses import dataclass
from html import unescape
from typing import Literal

from .agent_requirements import patch_requirements
from .candidate_reference import ordinal_reference
from .license_facts import license_lifecycle
from .references import PLATFORM, SKU_REFERENCE


@dataclass(frozen=True, slots=True)
class ComparisonRequest:
    positions: tuple[int, int] | None
    labels: tuple[str, ...] = ()
    price_requested: bool = False


@dataclass(frozen=True, slots=True)
class ComparisonFact:
    label: str
    left: str | None
    right: str | None


@dataclass(frozen=True, slots=True)
class ComparisonChoice:
    criterion: Literal[
        "platform", "expired", "license_kind", "seats", "devices", "new_seats",
        "pair_ambiguous", "ambiguous", "unsupported",
    ]
    target: str | int | None = None


@dataclass(frozen=True, slots=True)
class PurchaseCheck:
    position: int
    sku: str
    status: Literal["supported", "contradicted", "unknown"]
    field: str | None
    sources: tuple


@dataclass(frozen=True, slots=True)
class PairStep:
    kind: Literal["open", "ordinal", "decline"]
    position: int | None = None


@dataclass(frozen=True, slots=True)
class PairOutcome:
    answer: str
    status: str
    field_sources: tuple = ()
    actions: tuple = ()
    seats: int | None = None
    pending: Mapping | None = None
    clear_pending: bool = False
    selected_offer_id: str | None = None
    offer: Mapping | None = None
    focus_offer_id: str | None = None
    reset_catalog: bool = False


_INTENT = re.compile(
    r"^(?:(?:пожалуйста|можно|можешь),?\s+)?"
    r"(?:сравни(?:те|ть)?|сопоставь(?:те)?|чем\s+отлича(?:е|ю)тся|в\s+чем\s+разница)"
    r"(?:\s+между)?\s*[:,]?\s+(?P<choices>.+)$"
)
_NEGATION = re.compile(r"\b(?:не|кроме|исключая|без)\b")
_NOUN = (
    r"(?:вариант(?:а|ов|ом|ы)?|позици(?:я|и|й|ю|ей)"
    r"|предложени(?:е|я|ю|ем|й)|карточк(?:а|и|у|ой|ек))"
)
_REFERENCE = (
    r"(?:[№#]\s*[0-9]{1,2}|(?:под\s+номером|номер)\s+(?:[0-9]{1,2}|[а-я]+)"
    r"|[0-9]{1,2}(?:[-‐‑–—]?[а-я]{1,3})?|[а-я]+)"
)
_TWO_DEFAULT = re.compile(
    r"(?:оба\s+|обе\s+|эти\s+|два\s+|две\s+)?(?:варианты|варианта|позиции|предложения|карточки)"
    r"(?:\s+из\s+(?:текущей\s+)?подборки)?"
)
_PAIR = re.compile(
    rf"(?:{_NOUN}\s*)?(?P<left>{_REFERENCE})(?:\s+{_NOUN})?\s+(?:и|со?|от)\s+"
    rf"(?:{_NOUN}\s*)?(?P<right>{_REFERENCE})(?:\s+{_NOUN})?"
)
_PAIR_CHOICE = re.compile(
    r"^(?:(?:пожалуйста|подскажите|скажите),?\s+)?"
    r"(?:какой|какая|какое|который|которая|которое|что)(?:\s+лучше)?\s+из\s+"
    r"(?:(?:(?:этих(?:\s+двух)?|двух|сравниваемых)\s+)?(?:вариантов|позиций|предложений|карточек)|этих\s+двух)"
    r"(?:\s+(?P<criterion>.+))?$"
)
_CHOICE_UNSPECIFIED = re.compile(
    r"(?:лучше(?:\s+(?:выбрать|подходит))?|подходит|подойдет|выбрать|взять|предпочтительнее|рекомендуете)"
    r"(?:\s+(?:для\s+меня|мне))?"
)
_CHOICE_PLATFORM = re.compile(
    r"(?:(?:лучше(?:\s+подходит)?|подходит|подойдет|работает|выбрать)\s+)?"
    r"(?:(?:для|на|под)(?:\s+ос)?|совместим(?:а|о)?\s+с|поддерживает)\s+(?P<target>.+)"
)
_CHOICE_EXPIRED = re.compile(
    r"(?:(?:лучше(?:\s+подходит)?|подходит|подойдет|выбрать)\s+)?"
    r"(?:для\s+(?:продления\s+)?просроченной\s+подписки|чтобы\s+продлить\s+просроченную\s+подписку)"
)
_PURCHASE_CONTEXT = re.compile(r"(?:(?:лучше\s+подходит|подходит|подойдет|выбрать|взять)\s+)?(?:для|под|на)\s+(?P<need>.+)")
_NEW_PURCHASE = re.compile(r"(?:перв(?:ой|ичной)|новой)\s+(?:покупки|закупки|лицензии)")
_RENEW_PURCHASE = re.compile(r"продлени[ея](?:\s+(?:лицензии|подписки))?")
_COUNT_NEED = re.compile(r"\d{1,6}\s+(?:пользовател\w*|сотрудник\w*|рабоч\w*\s+мест\w*|устройств\w*|компьютер\w*)")
_NEW_PHRASE = r"(?:перв(?:ой|ичной|ую|ая)|нов(?:ой|ая|ую))\s+(?:покупки|закупки|лицензии|лицензию)"
_USER_PHRASE = r"([1-9]\d{0,5})\s+пользовател\w*"
_NEW_SEATS = re.compile(
    rf"(?:{_NEW_PHRASE})(?:\s+(?:для|на|и))?\s+{_USER_PHRASE}|{_USER_PHRASE}\s+(?:для|на)\s+{_NEW_PHRASE}"
)
_HAS_NEW = re.compile(r"(?:перв(?:ой|ичной|ую|ая)|нов(?:ой|ая|ую|ый))\s+(?:покупк\w*|закупк\w*|лицензи\w*)")
_HAS_USERS = re.compile(r"\d{1,6}\s+пользовател")
_HAS_ALT = re.compile(r"\b(?:или|либо)\b")
_OPEN = re.compile(
    r"^(?:открыть вариант|выбрать вариант|подтверждаю открытие варианта) (?P<position>[1-9]\d?)$"
)
_NAMED_OPEN = re.compile(r"^(?:откройте|покажите) (?P<ordinal>первый|второй) вариант$")
_DECLINE = re.compile(r"^(?:ни один не подходит|отказаться)$")
_SAFE_SKU = re.compile(r"[\w][\w./+\-]{0,119}")
_EXPECTED_FIELD = {"license_kind": "Тип лицензии", "seats": "К-во пользователей", "devices": "К-во устройств"}
_PRICE = re.compile(
    r"[₽€$¥]|\b(?:rub|rur|usd|eur|cny|руб(?:л\w*)?|доллар\w*|евро|"
    r"цен(?:а|ы|у|е|ой|ам|ами|ах)|стоимост\w*|прайс\w*|prices?|costs?)\b",
    re.IGNORECASE,
)
_MISSING = re.compile(
    r"^(?:не\s+(?:указан\w*|определен\w*|подтвержден\w*|извест\w*)|нет\s+данных"
    r"|другое\s+или\s+отсутствует|n/?a|unknown|none|null|[-—])(?:\b|$)"
)
_VERSION_PLACEHOLDERS = {"лицензия", "подписка", "полная версия", "продление", "по запросу"}
_FIELDS = (
    ("Тип лицензии", {"тип лицензии", "вид лицензии", "license type"}),
    ("Редакция", {"редакция", "edition"}),
    ("Версия", {"версия", "версия продукта", "version"}),
    ("Срок действия", {"срок действия", "срок лицензии", "срок действия лицензии", "license duration", "license term"}),
    ("Операционная система", {"операционная система", "операционные системы", "поддерживаемые операционные системы",
                             "ос", "operating system", "operating systems", "os"}),
)
_REQUEST_LABELS = {
    "типу лицензии": "Тип лицензии",
    "виду лицензии": "Тип лицензии",
    "редакции": "Редакция",
    "редакциям": "Редакция",
    "версии": "Версия",
    "версиям": "Версия",
    "версии продукта": "Версия",
    "сроку": "Срок действия",
    "сроку действия": "Срок действия",
    "сроку лицензии": "Срок действия",
    "сроку действия лицензии": "Срок действия",
    "длительности лицензии": "Срок действия",
    "ос": "Операционная система",
    "поддерживаемым ос": "Операционная система",
    "операционной системе": "Операционная система",
    "операционным системам": "Операционная система",
    "наличию": "Наличие",
    "наличию в каталоге": "Наличие",
    "доступности": "Наличие",
}
_DIMENSIONS = re.compile(r"\s*,?\s+по\s+")
_DIMENSION_JOIN = re.compile(r"\s*,\s*(?:и\s+)?|\s+и\s+")


def _fold(text: str) -> str:
    return " ".join(text.casefold().replace("ё", "е").split())


def _index(token: str) -> int | None:
    reference = ordinal_reference(f"вариант {token}")
    return reference.position if reference and not reference.ambiguous else None


def comparison_positions(text: str, candidate_count: int) -> ComparisonRequest | None:
    """Resolve a recognized comparison only to two distinct positions from the current list."""
    command = _INTENT.fullmatch(_fold(text).strip(" .!?"))
    if not command:
        return None
    choices = command["choices"].removesuffix(", пожалуйста")
    if _PRICE.search(choices):
        return ComparisonRequest(None, price_requested=True)
    if _NEGATION.search(choices) or SKU_REFERENCE.search(choices):
        return ComparisonRequest(None)
    labels: tuple[str, ...] = ()
    pair_text, *suffix = _DIMENSIONS.split(choices, maxsplit=1)
    if suffix:
        # Parse the field names separately so numerals from a field cannot select cards.
        requested = [
            _REQUEST_LABELS.get(part.removeprefix("по "))
            for part in _DIMENSION_JOIN.split(suffix[0])
        ]
        if any(label is None for label in requested):
            return ComparisonRequest(None)
        labels = tuple(dict.fromkeys(label for label in requested if label is not None))
    choices = pair_text.strip(" ,")
    if _TWO_DEFAULT.fullmatch(choices):
        return ComparisonRequest((1, 2), labels) if candidate_count == 2 else ComparisonRequest(None)
    if not (pair := _PAIR.fullmatch(choices)):
        return ComparisonRequest(None)
    left, right = _index(pair["left"]), _index(pair["right"])
    if left is None or right is None or left == right or max(left, right) > candidate_count:
        return ComparisonRequest(None)
    return ComparisonRequest((left, right), labels)


def _combined_new_seats(criterion: str) -> ComparisonChoice | None:
    """Accept only an explicit conjunction; alternatives and negation stay unresolved."""
    if _HAS_NEW.search(criterion) and _HAS_USERS.search(criterion) and (
        _NEGATION.search(criterion) or _HAS_ALT.search(criterion)
    ):
        return ComparisonChoice("pair_ambiguous")
    normalized = re.sub(
        r"^(?:лучше\s+)?(?:(?:подходит|подойдет|выбрать|взять)\s+)?(?:для|под|на)\s+", "", criterion,
    )
    match = _NEW_SEATS.fullmatch(normalized)
    if not match:
        return None
    return ComparisonChoice("new_seats", int(match.group(1) or match.group(2)))


def comparison_choice(message: str) -> ComparisonChoice | None:
    """Parse a relative choice without ranking products or assuming their applicability."""
    text = _fold(message).strip(" .!?")
    choice = _PAIR_CHOICE.fullmatch(text)
    if not choice:
        return None
    criterion = choice["criterion"] or ""
    if not criterion or _CHOICE_UNSPECIFIED.fullmatch(criterion):
        return ComparisonChoice("ambiguous")
    if combined := _combined_new_seats(criterion):
        return combined
    if SKU_REFERENCE.search(text) or _NEGATION.search(criterion):
        return ComparisonChoice("unsupported")
    if _CHOICE_EXPIRED.fullmatch(criterion):
        return ComparisonChoice("expired")
    if (platform := _CHOICE_PLATFORM.fullmatch(criterion)) and PLATFORM.fullmatch(platform["target"]):
        return ComparisonChoice("platform", platform["target"])
    if purchase := _PURCHASE_CONTEXT.fullmatch(criterion):
        need = purchase["need"]
        if _NEW_PURCHASE.fullmatch(need):
            return ComparisonChoice("license_kind", "new")
        if _RENEW_PURCHASE.fullmatch(need):
            return ComparisonChoice("license_kind", "renewal")
        if _COUNT_NEED.fullmatch(need):
            parsed = patch_requirements(need, {})
            for key in ("seats", "devices"):
                if type(parsed.get(key)) is int:
                    return ComparisonChoice(key, parsed[key])
    return ComparisonChoice("unsupported")


def purchase_actions(rows):
    if {license_lifecycle(row).kind for row in rows} != {"new", "renewal"}:
        return []
    return [
        {"label": "Новая покупка", "message": "Какой из вариантов подходит для новой покупки?"},
        {"label": "Продление", "message": "Какой из вариантов подходит для продления лицензии?"},
    ]


def _field_name(locator: object, fallback: str) -> str:
    if isinstance(locator, str) and locator.startswith("/attrs/"):
        return locator.removeprefix("/attrs/") or fallback
    if locator == "/name":
        return "Название"
    return fallback


def assess_purchase_pair(catalog, choice, offer_ids, revision, positions):
    """Run the ordinary checker once, for one requirement, on the saved pair and revision."""
    from .agent_evidence import EvidenceTools, PUBLIC_CATALOG_FIELDS

    needs = {choice.criterion: choice.target}
    checker = EvidenceTools(catalog, revision=revision, allowed_fields=PUBLIC_CATALOG_FIELDS,
                            requirements=needs, allowed_offer_ids=set(offer_ids))
    checks = []
    for position, sku in zip(positions, offer_ids):
        ref = "catalog:" + sku
        status = "unknown"
        field = None
        sources = ()
        exact = checker.search("offer_id:" + sku, True)
        if exact["status"] == "exact_found" and checker.read(ref, "/name")["status"] == "verified":
            assessment = checker.check(ref)
            evidence = checker.condition_sources(ref, assessment)
            if assessment["status"] == "checked" and evidence and assessment["verdict"] in {"supported", "contradicted"}:
                status = assessment["verdict"]
                sources = tuple(evidence)
                field = _field_name(evidence[0].get("locator"), _EXPECTED_FIELD.get(choice.criterion, "поле карточки"))
        checks.append(PurchaseCheck(position, sku, status, field, sources))
    if catalog.manifest()["revision"] != revision:
        return None
    return checks


def check_purchase_pair(catalog, choice, offer_ids, revision, positions):
    """Use the ordinary catalog checker on exactly the two cards in the saved comparison."""
    checks = assess_purchase_pair(catalog, choice, offer_ids, revision, positions)
    if checks is None:
        return None
    return _purchase_report(choice, checks)


def _purchase_report(choice, checks):
    if choice.criterion == "license_kind":
        label = "первичная покупка" if choice.target == "new" else "продление"
    else:
        label = f"{choice.target} " + ("пользователей" if choice.criterion == "seats" else "устройств")
    lines = [f"Проверил условие «{label}» для двух вариантов."]
    sources = []
    confirmed = []
    documented = False
    for item in checks:
        if item.status in {"supported", "contradicted"}:
            documented = True
            sources.extend(item.sources)
        if item.status == "supported":
            confirmed.append((item.position, item.sku))
        disposition = {"supported": "условие подтверждено", "contradicted": "условие не выполняется",
                       "unknown": "в карточке недостаточно сведений"}[item.status]
        lines.append(f"Вариант {item.position} — {disposition}.")
    if len(confirmed) == 1:
        lines.append(f"По этому условию подходит вариант {confirmed[0][0]}.")
    elif len(confirmed) == 2:
        lines.append("По этому условию подходят оба варианта.")
    actions = [{"label": f"Открыть вариант {position}", "message": (
        f"Открыть вариант {position}" if choice.criterion == "license_kind" else f"Артикул {sku}")}
               for position, sku in confirmed if _SAFE_SKU.fullmatch(sku)]
    return "\n".join(lines), "answered" if documented else "unknown", sources, actions


def pair_followup(message: str) -> PairStep | None:
    text = _fold(message).strip(" .!?")
    if _DECLINE.fullmatch(text):
        return PairStep("decline")
    if match := _OPEN.fullmatch(text):
        return PairStep("open", int(match["position"]))
    if match := _NAMED_OPEN.fullmatch(text):
        return PairStep("ordinal", 1 if match["ordinal"] == "первый" else 2)
    return None


def retain_compared_offers(compared: Mapping, candidate_ids: list[str]) -> dict | None:
    """Keep the saved pair, and a conjunction choice only when it still points at that pair."""
    pair = compared.get("offer_ids")
    revision = compared.get("revision")
    revision = revision.strip()[:128] if isinstance(revision, str) else ""
    if not (revision and isinstance(pair, list) and len(pair) == 2 and pair[0] != pair[1]
            and all(isinstance(ref, str) and candidate_ids.count(ref) == 1 for ref in pair)):
        return None
    kept = {"offer_ids": list(pair), "revision": revision}
    seats = compared.get("seat_count")
    if type(seats) is not int or not 1 <= seats <= 999999:
        pending = compared.get("pending_choice")
        if isinstance(pending, Mapping) and pending.get("kind") in ("new", "renewal"):
            proofs = pending.get("proofs")
            if (isinstance(proofs, list) and 1 <= len(proofs) <= 2
                    and all(isinstance(proof, str) and re.fullmatch(r"[0-9a-f]{64}", proof) for proof in proofs)):
                kept["pending_choice"] = {"kind": pending["kind"], "proofs": list(proofs)}
        return kept
    kept["seat_count"] = seats
    pending = compared.get("pending_choice")
    cards = _retain_checked_cards(pending, pair, candidate_ids, seats)
    if cards is not None:
        kept["pending_choice"] = {"seats": seats, "cards": cards}
    return kept


def _edition(row: Mapping) -> tuple[str | None, str]:
    attrs = row.get("attrs") if isinstance(row.get("attrs"), Mapping) else {}
    found = []
    for key, raw in attrs.items():
        if not isinstance(key, str) or _fold(key) not in {"редакция", "edition"}:
            continue
        shown = _display(raw)
        if not shown or _fold(shown).rstrip(".") in _VERSION_PLACEHOLDERS:
            continue
        found.append(shown)
    keys = list(dict.fromkeys(_fold(item) for item in found))
    if len(keys) == 1:
        return found[0], keys[0]
    if not found:
        return None, ""
    return None, "*"


def _edition_line(shown: str | None, key: str) -> str:
    if key == "*":
        return "Редакция: однозначное значение не подтверждено."
    if not shown:
        return "Редакция: не указана в карточке."
    return f"Редакция: {shown}."


def _card_name(row: Mapping) -> str:
    name = row.get("name")
    text = " ".join(name.split()) if isinstance(name, str) else ""
    return text[:320] if text else "Карточка без названия"


def _plain_mark(value: object, limit: int) -> str | None:
    if not isinstance(value, str) or len(value) > limit or "\n" in value or "\r" in value:
        return None
    return value


def _retain_checked_cards(pending, pair, candidate_ids, seats):
    if not isinstance(pending, Mapping) or pending.get("seats") != seats:
        return None
    cards = pending.get("cards")
    if not isinstance(cards, list) or not 1 <= len(cards) <= 2:
        return None
    kept = []
    seen = set()
    for card in cards:
        if not isinstance(card, Mapping):
            return None
        offer_id = card.get("offer_id")
        position = card.get("position")
        edition_key = _plain_mark(card.get("edition_key"), 240)
        license_mark = _plain_mark(card.get("license_mark"), 400)
        seat_mark = _plain_mark(card.get("seat_mark"), 400)
        if (not isinstance(offer_id, str) or offer_id not in pair or offer_id in seen
                or type(position) is not int or not 1 <= position <= len(candidate_ids)
                or candidate_ids[position - 1] != offer_id
                or edition_key is None or license_mark is None or seat_mark is None):
            return None
        seen.add(offer_id)
        kept.append({
            "offer_id": offer_id, "position": position, "edition_key": edition_key,
            "license_mark": license_mark, "seat_mark": seat_mark,
        })
    return kept


def _source_mark(item: PurchaseCheck) -> str:
    parts = [item.status, item.field or ""]
    for source in item.sources:
        if isinstance(source, Mapping):
            parts.append(str(source.get("locator") or ""))
            parts.append(str(source.get("content_sha256") or ""))
    return "|".join(parts)[:400]


def _condition_line(item: PurchaseCheck, label: str, fallback: str) -> str:
    field = item.field or fallback
    if item.status == "supported":
        return f"Условие «{label}» подтверждено, поле «{field}»."
    if item.status == "contradicted":
        return f"Условие «{label}» не выполняется, поле «{field}»."
    return f"Условие «{label}»: соответствие не подтверждено, не хватает поля «{field}»."


def resolve_license_choice(catalog, kind, offer_ids, revision, positions, rows, *, step=None, pending=None):
    """Only open an offered position after checking both current cards against the same condition."""
    choice = ComparisonChoice("license_kind", kind)
    checks = assess_purchase_pair(catalog, choice, offer_ids, revision, positions)
    if checks is None:
        return PairOutcome("Каталог изменился во время проверки. Обновите подборку.", "unknown", reset_catalog=True)
    if step and step.kind == "decline":
        return PairOutcome("Выбор отменён. Карточка не открыта.", "answered", clear_pending=True)
    proofs = {}
    for item in checks:
        if item.status == "supported" and _SAFE_SKU.fullmatch(item.sku):
            # A reordered list or a changed source cannot reuse a previously displayed button.
            mark = "\0".join((revision, kind, item.sku, str(item.position), _source_mark(item),
                              *(source["url"] for source in item.sources)))
            proofs[item.position] = hashlib.sha256(mark.encode()).hexdigest()
    if (step and (step.kind == "open" or list(positions) == [1, 2]) and step.position in proofs
            and pending and pending.get("kind") == kind and proofs[step.position] in pending["proofs"]):
        index = positions.index(step.position)
        item = checks[index]
        label = "новая лицензия" if kind == "new" else "продление"
        answer = f"Открыт вариант {item.position}. {_card_name(rows[index])}. " + _condition_line(item, label, "Тип лицензии")
        return PairOutcome(answer, "answered", item.sources, selected_offer_id=item.sku,
                           offer=rows[index], focus_offer_id=item.sku)
    answer, status, sources, actions = _purchase_report(choice, checks)
    if step:
        answer = "Карточка не открыта. Сверьте условие и номер варианта в подборке.\n" + answer
    snapshot = {"kind": kind, "proofs": list(proofs.values())} if proofs else None
    return PairOutcome(answer, status, tuple(sources), tuple(actions), pending=snapshot)


def _pair_fields(license_checks, seat_checks, sku: str | None = None) -> tuple:
    sources = []
    for checks in (license_checks, seat_checks):
        for item in checks:
            if sku is None or item.sku == sku:
                sources.extend(item.sources)
    return tuple(sources)


def resolve_new_license_seats(
    catalog, seats, offer_ids, revision, positions, rows, *, step: PairStep | None = None, pending=None,
) -> PairOutcome:
    """Check new purchase and seat count separately; open one card only after both are proven."""
    if type(seats) is not int or not 1 <= seats <= 999999:
        return PairOutcome(
            "Сначала уточните новую лицензию и число пользователей для этих двух карточек.",
            "clarify", seats=None, clear_pending=True,
        )
    kind = ComparisonChoice("license_kind", "new")
    count = ComparisonChoice("seats", seats)
    license_checks = assess_purchase_pair(catalog, kind, offer_ids, revision, positions)
    seat_checks = assess_purchase_pair(catalog, count, offer_ids, revision, positions)
    if license_checks is None or seat_checks is None:
        return PairOutcome("Каталог изменился во время проверки. Обновите подборку.", "unknown", reset_catalog=True)
    cards = {
        sku: (position, row, license_by, seat_by, *_edition(row))
        for position, sku, row, license_by, seat_by in zip(
            positions, offer_ids, rows, license_checks, seat_checks, strict=True,
        )
    }
    seat_label = f"{seats} пользователей"
    documented = any(item.status in {"supported", "contradicted"} for item in (*license_checks, *seat_checks))
    eligible = [
        (position, sku) for sku, (position, _row, license_by, seat_by, _shown, _key) in cards.items()
        if license_by.status == "supported" and seat_by.status == "supported" and _SAFE_SKU.fullmatch(sku)
    ]
    eligible.sort()

    def contradicted(license_by: PurchaseCheck, seat_by: PurchaseCheck) -> bool:
        return "contradicted" in {license_by.status, seat_by.status}

    def snapshot() -> dict:
        return {
            "seats": seats,
            "cards": [
                {
                    "offer_id": sku,
                    "position": cards[sku][0],
                    "edition_key": cards[sku][5],
                    "license_mark": _source_mark(cards[sku][2]),
                    "seat_mark": _source_mark(cards[sku][3]),
                }
                for sku in offer_ids
            ],
        }

    def report(prefix: str = "") -> tuple[str, tuple]:
        license_ok = {item.sku for item in license_checks if item.status == "supported"}
        seat_ok = {item.sku for item in seat_checks if item.status == "supported"}
        every_contradicted = all(contradicted(cards[sku][2], cards[sku][3]) for sku in offer_ids)
        lines = [f"Проверил оба условия отдельно для каждой карточки в одной ревизии каталога: "
                 f"новая лицензия и {seat_label}."]
        for sku in offer_ids:
            position, row, license_by, seat_by, shown, key = cards[sku]
            lines.append(f"Вариант {position}. {_card_name(row)}.")
            lines.append(_edition_line(shown, key))
            lines.append(_condition_line(license_by, "новая лицензия", "Тип лицензии"))
            lines.append(_condition_line(seat_by, seat_label, "К-во пользователей"))
            if license_by.status == "supported" and seat_by.status == "supported":
                lines.append(f"Оба условия подтверждены для варианта {position}.")
            elif contradicted(license_by, seat_by):
                refuted = [label for label, item in (("новая лицензия", license_by), (seat_label, seat_by))
                           if item.status == "contradicted"]
                lines.append(f"Вариант {position} не подходит: опровергнуто условие «{' и '.join(refuted)}».")
            else:
                lines.append(f"Вариант {position}: соответствие не подтверждено.")
        if len(eligible) == 2:
            lines.append("Подходят оба варианта. Откройте один из двух. Ничего не выбрано заранее.")
        elif len(eligible) == 1:
            position = eligible[0][0]
            others = [sku for sku in offer_ids if cards[sku][0] != position]
            if others and all(contradicted(cards[sku][2], cards[sku][3]) for sku in others):
                lines.append(f"Подходит только вариант {position}. Ничего не выбрано заранее.")
            else:
                rest = " и ".join(str(cards[sku][0]) for sku in others)
                lines.append(
                    f"Подтвержден вариант {position}. Вариант {rest} не исключен: "
                    "соответствие не подтверждено. Ничего не выбрано заранее."
                )
        elif license_ok and seat_ok and license_ok.isdisjoint(seat_ok):
            lines.append("Первое условие подтверждено только в одной карточке, второе — только в другой. "
                         "Поля разных карточек не объединяются, выбор недоступен.")
        elif every_contradicted:
            lines.append("Ни одна карточка не подходит. Выбор лицензии недоступен.")
        else:
            lines.append("Выбор лицензии недоступен: соответствие не подтверждено.")
        actions = [{"label": f"Открыть вариант {position}", "message": f"Открыть вариант {position}"}
                   for position, _sku in eligible]
        if not eligible and every_contradicted:
            actions.append({"label": "Ни один не подходит", "message": "Ни один не подходит"})
        else:
            actions.append({"label": "Отказаться", "message": "Отказаться"})
        text = "\n".join(line for line in (prefix, *lines) if line)
        return text, tuple(actions)

    def checked(prefix: str = "") -> PairOutcome:
        answer, actions = report(prefix)
        return PairOutcome(
            answer, "answered" if documented else "unknown", _pair_fields(license_checks, seat_checks),
            actions, seats=seats, pending=snapshot(),
        )

    if step is None:
        return checked()
    if step.kind == "decline":
        return PairOutcome(
            "Выбор отменён. Карточка не открыта.", "answered", seats=seats, clear_pending=True,
        )
    if step.kind == "ordinal" and list(positions) != [1, 2]:
        return checked("Укажите номер из исходной подборки или нажмите кнопку рядом с нужным вариантом.")
    selected = None
    for sku in offer_ids:
        if cards[sku][0] == step.position:
            selected = (sku, cards[sku])
            break
    if selected is None:
        return PairOutcome(
            "Укажите один из двух сравниваемых вариантов. Карточка не открыта.", "clarify",
            seats=seats, pending=snapshot(),
        )
    sku, (position, row, license_by, seat_by, shown, key) = selected
    proven = license_by.status == "supported" and seat_by.status == "supported" and bool(_SAFE_SKU.fullmatch(sku))
    if not isinstance(pending, Mapping) or not isinstance(pending.get("cards"), list):
        return checked("Прежний выбор не найден. Проверка повторена. Карточка не открыта.")
    if pending.get("seats") != seats:
        return checked("Прежний выбор аннулирован: изменился критерий. Проверка повторена.")
    stored = next((card for card in pending["cards"]
                   if isinstance(card, Mapping) and card.get("position") == position), None)
    if not isinstance(stored, Mapping) or stored.get("offer_id") != sku:
        return checked("Прежний выбор аннулирован: изменился артикул. Проверка повторена.")
    if (stored.get("edition_key") != key or stored.get("license_mark") != _source_mark(license_by)
            or stored.get("seat_mark") != _source_mark(seat_by)):
        return checked("Документированное поле изменилось. Прежний выбор аннулирован. Проверка повторена.")
    if not proven:
        return checked("Карточка не изменилась. Открытие недоступно, пока оба условия не подтверждены.")
    lines = [
        f"Открыт вариант {position}. {_card_name(row)}.",
        _edition_line(shown, key),
        _condition_line(license_by, "новая лицензия", "Тип лицензии"),
        _condition_line(seat_by, seat_label, "К-во пользователей"),
        "Оба условия снова подтверждены для той же карточки и ревизии. Карточка открыта.",
    ]
    return PairOutcome(
        "\n".join(lines), "answered", _pair_fields(license_checks, seat_checks, sku),
        ({"label": "Отказаться", "message": "Отказаться"},),
        seats=seats, pending=snapshot(), selected_offer_id=sku, offer=row, focus_offer_id=sku,
    )


def _display(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    text = " ".join(re.sub(r"<[^>]+>", " ", unescape(value)).split())
    if not text or len(text) > 240 or _MISSING.search(_fold(text)) or _PRICE.search(text):
        return None
    return text


def _confirmed(view: Mapping, label: str, keys: set[str]) -> str | None:
    attrs = view.get("attrs")
    if not isinstance(attrs, Mapping):
        return None
    values = {}
    for key, raw in attrs.items():
        if not isinstance(key, str) or _fold(key) not in keys or not (value := _display(raw)):
            continue
        canonical = _fold(value)
        if label in {"Версия", "Редакция"} and canonical.rstrip(".") in _VERSION_PLACEHOLDERS:
            continue
        values.setdefault(canonical, value)
    return next(iter(values.values())) if len(values) == 1 else None


def _availability(view: Mapping) -> str | None:
    flag = view.get("available")
    if flag is True:
        return "Доступна по выгрузке"
    if flag is False:
        return "Недоступна по выгрузке"
    return None


def compare_catalog_facts(
    left_view: Mapping, right_view: Mapping, labels: tuple[str, ...] = (),
) -> tuple[ComparisonFact, ...]:
    """Report allowlisted catalog facts, with None for missing or conflicting values."""
    facts = tuple(
        ComparisonFact(label, _confirmed(left_view, label, keys), _confirmed(right_view, label, keys))
        for label, keys in _FIELDS
    )
    facts = (*facts, ComparisonFact("Наличие", _availability(left_view), _availability(right_view)))
    if not labels:
        return facts
    by_label = {fact.label: fact for fact in facts}
    return tuple(by_label[label] for label in labels if label in by_label)
