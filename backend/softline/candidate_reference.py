"""Recognize in-dialog references to numbered catalog options."""

import re
from dataclasses import dataclass

from .references import SKU_REFERENCE


@dataclass(frozen=True, slots=True)
class OrdinalReference:
    position: int | None
    ambiguous: bool = False


_ENDINGS = ("ая", "ое", "ого", "ой", "ому", "ую", "ым", "ою", "ом")
_ORDINAL_WORDS = {
    stem + ending: number
    for number, stem, nominative in (
        (1, "перв", "ый"), (2, "втор", "ой"), (4, "четверт", "ый"),
        (5, "пят", "ый"), (6, "шест", "ой"), (7, "седьм", "ой"),
        (8, "восьм", "ой"), (9, "девят", "ый"), (10, "десят", "ый"),
    )
    for ending in (nominative, *_ENDINGS)
}
_ORDINAL_WORDS.update({
    "трет" + ending: 3
    for ending in ("ий", "ья", "ье", "ьего", "ьей", "ьему", "ью", "ьим", "ьею", "ьем")
})
_CARDINAL_WORDS = {
    word: number for number, word in enumerate(
        ("один", "два", "три", "четыре", "пять", "шесть", "семь", "восемь", "девять", "десять"), 1
    )
}
_NOUN = (
    r"(?:вариант(?:а|у|ом|е|ы|ов|ам|ами|ах)?"
    r"|предложени(?:е|я|ю|ем|и|й|ям|ями|ях)"
    r"|позици(?:я|и|ю|ей|ею|й|ям|ями|ях)"
    r"|карточк(?:а|и|у|ой|е|ам|ами|ах))"
)
_NOMINATIVE = r"(?:вариант|предложение|позиция|карточка)"
_NEXT_BOUNDARY = r"(?![\w/+‐‑-]|[.,][0-9])"
_NO_UNIT = (
    r"(?!\s+(?:(?:год\w*|лет|месяц\w*|дн(?:я|ей|и)|рубл\w*|лицензи\w*|"
    r"пк|компьютер\w*|пользовател\w*)\b|₽|руб\.))"
)
_NUMBER = r"[0-9]{1,2}"
_SUFFIX = r"(?:й|я|е|го|му|м|ю|ым|им|ой|ый|ая|ое|ий|ого|ому|ую|ье|ью)"
_WORD = "|".join(_ORDINAL_WORDS)
_CARDINAL = "|".join(_CARDINAL_WORDS)
_MARKER = r"(?:№|#|(?:под\s+номером|номер(?:ом)?)\s+)"
_EXPLICIT = rf"(?:{_WORD}|{_NUMBER}[-‐‑–—]?{_SUFFIX}|{_MARKER}\s*(?:{_NUMBER}|{_CARDINAL})){_NEXT_BOUNDARY}"
_PLAIN = rf"{_NUMBER}{_NEXT_BOUNDARY}{_NO_UNIT}"
_NUMBER_BEFORE = rf"[2-9]{_NEXT_BOUNDARY}"
_TOKEN = rf"(?:{_EXPLICIT}|{_PLAIN})"
_JOIN = r"(?:\s+(?:и|или|либо)\s+|,\s+|\s+[-–—/]\s+)"
_BEFORE = re.compile(
    rf"(?<![\w./+#-])(?P<positions>{_EXPLICIT}(?:{_JOIN}{_TOKEN})*)\s+{_NOUN}\b"
    rf"(?P<tail>(?:{_JOIN}{_EXPLICIT}{_NO_UNIT})*)"
)
_BEFORE_NUMBER = re.compile(
    rf"(?<![\w./+#-])(?P<positions>{_NUMBER_BEFORE})\s+{_NOMINATIVE}\b"
    rf"(?P<tail>(?:{_JOIN}{_EXPLICIT}{_NO_UNIT})*)"
)
_BEFORE_LIST = re.compile(rf"(?<![\w./+#-])(?P<positions>{_PLAIN}(?:{_JOIN}{_TOKEN})+)\s+{_NOUN}\b")
_AFTER = re.compile(rf"\b{_NOUN}\b\s*(?P<positions>{_TOKEN}(?:{_JOIN}{_TOKEN})*)")
_RANGE = re.compile(rf"\b{_NOUN}\b\s*(?:№|#)?\s*{_NUMBER}\s*[-–—]\s*{_NUMBER}{_NEXT_BOUNDARY}")
_READ_TOKEN = re.compile(_TOKEN)
_DIGITS = re.compile(_NUMBER)
_NEGATION = re.compile(r"\b(?:не|кроме|без(?:\s+учета)?|исключая|за\s+исключением)\s+$")


def _position(token: str) -> int:
    if number := _DIGITS.search(token):
        return int(number[0])
    word = token.split()[-1].lstrip("№#")
    return _ORDINAL_WORDS.get(word) or _CARDINAL_WORDS[word]


def ordinal_reference(text: str) -> OrdinalReference | None:
    """Return a one-based explicit reference, or flag a reference that cannot select one option."""
    normalized = text.casefold().replace("ё", "е")
    explicit_skus = tuple(match.span() for match in SKU_REFERENCE.finditer(normalized))
    positions = set()
    for pattern in (_RANGE, _BEFORE, _BEFORE_NUMBER, _BEFORE_LIST, _AFTER):
        for match in pattern.finditer(normalized):
            start, end = match.span()
            if any(start < sku_end and sku_start < end for sku_start, sku_end in explicit_skus):
                continue
            if pattern is _RANGE or _NEGATION.search(normalized[max(0, start - 40):start]):
                return OrdinalReference(None, ambiguous=True)
            for field in match.groups():
                if field:
                    positions.update(_position(token[0]) for token in _READ_TOKEN.finditer(field))
    if len(positions) > 1 or 0 in positions:
        return OrdinalReference(None, ambiguous=True)
    if positions:
        return OrdinalReference(positions.pop())
    return None
