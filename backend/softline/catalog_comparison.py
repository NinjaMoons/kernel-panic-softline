"""Ground a comparison in two already selected catalog views."""

import re
from collections.abc import Mapping
from dataclasses import dataclass
from html import unescape
from typing import Literal

from .candidate_reference import ordinal_reference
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
    criterion: Literal["platform", "expired", "ambiguous", "unsupported"]
    target: str | None = None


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


def comparison_choice(message: str) -> ComparisonChoice | None:
    """Parse a relative choice without ranking products or assuming their applicability."""
    text = _fold(message).strip(" .!?")
    choice = _PAIR_CHOICE.fullmatch(text)
    if not choice:
        return None
    criterion = choice["criterion"] or ""
    if not criterion or _CHOICE_UNSPECIFIED.fullmatch(criterion):
        return ComparisonChoice("ambiguous")
    if SKU_REFERENCE.search(text) or _NEGATION.search(criterion):
        return ComparisonChoice("unsupported")
    if _CHOICE_EXPIRED.fullmatch(criterion):
        return ComparisonChoice("expired")
    if (platform := _CHOICE_PLATFORM.fullmatch(criterion)) and PLATFORM.fullmatch(platform["target"]):
        return ComparisonChoice("platform", platform["target"])
    return ComparisonChoice("unsupported")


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
