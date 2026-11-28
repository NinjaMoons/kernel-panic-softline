"""Deterministic keyboard and lookalike spellings; callers verify every name in the catalog."""

import re
from itertools import product
from math import prod

from .index import _DISCOVERY_FILLER


_EN_KEYS = "qwertyuiop[]asdfghjkl;'zxcvbnm,."
_RU_KEYS = "йцукенгшщзхъфывапролджэячсмитьбю"
_TO_RU = str.maketrans(_EN_KEYS, _RU_KEYS)
_TO_EN = str.maketrans(_RU_KEYS, _EN_KEYS)
_LATIN_LOOK = "abcekmhoptxy"
_CYRILLIC_LOOK = "авсекмнортху"
_TO_LATIN_LOOK = str.maketrans(_CYRILLIC_LOOK, _LATIN_LOOK)
_TO_CYRILLIC_LOOK = str.maketrans(_LATIN_LOOK, _CYRILLIC_LOOK)


def _alternate(token: str) -> tuple[str, ...]:
    if len(token) < 4:
        return ()
    if re.fullmatch("[a-z]+", token):
        other = token.translate(_TO_RU)
        return (other,) if re.fullmatch("[а-я]+", other) else ()
    if re.fullmatch("[а-я]+", token):
        other = token.translate(_TO_EN)
        return (other,) if re.fullmatch("[a-z]+", other) else ()
    latin = token.translate(_TO_LATIN_LOOK)
    cyrillic = token.translate(_TO_CYRILLIC_LOOK)
    return tuple(word for word, pattern in ((latin, "[a-z]+"), (cyrillic, "[а-я]+"))
                 if re.fullmatch(pattern, word))


def keyboard_spellings(text: str, terms: list[str], missing: list[int]) -> list[tuple[str, ...]]:
    if (not missing or not re.fullmatch(r"[a-zа-яё]+(?:\s+[a-zа-яё]+)*", text.strip(), re.I)
            or len(text.split()) != len(terms) or (len(terms) == 1 and len(terms[0]) < 5)):
        return []
    choices = [_alternate(word) if i in missing else (word,) for i, word in enumerate(terms)]
    return list(product(*choices)) if prod(map(len, choices)) <= 8 else []


def confirmable_search(message, typed, canonical, patterns):
    """Only offer an explicit search action if all surrounding words are search framing or filters."""
    if (not message or len(message) > 600 or not re.fullmatch(r"[a-zа-я]+(?: [a-zа-я]+){0,5}", canonical)
            or not re.fullmatch(r"[\w\s.,!?₽-]+", message)):
        return None
    phrase = r"(?<!\w)" + r"\s+".join(re.escape(word) for word in typed.split()) + r"(?!\w)"
    matches = list(re.finditer(phrase, message, re.I))
    if len(matches) != 1:
        return None
    match = matches[0]
    before, after = message[:match.start()], message[match.end():]
    remainder = (before + " " + after).casefold()
    filtered = remainder
    for pattern in patterns:
        filtered = pattern.sub(" ", filtered)
    words = re.findall(r"\w+", filtered)
    if any(word not in _DISCOVERY_FILLER and word not in {"под", "ос", "только", "бюджет"} for word in words):
        return None
    return before + canonical + after, filtered != remainder
