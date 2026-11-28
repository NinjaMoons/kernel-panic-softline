"""Patch the active client-requirement dictionary from one message.

`previous` is that dictionary, not an HTTP envelope. The result keeps only
allowlisted typed fields: free text from the message or from old keys is dropped.
"""

import re
import unicodedata
from collections.abc import Mapping


_CATALOG_OS = frozenset({"windows", "linux", "macos", "android", "ios"})
_OS_VALUES = _CATALOG_OS | {"any"}
_MAX_COUNT = 999_999
_MAX_MONTHS = 120
_TERM_WORDS = {
    "один": 1, "одна": 1, "одну": 1, "два": 2, "две": 2, "три": 3, "четыре": 4,
    "пять": 5, "шесть": 6, "семь": 7, "восемь": 8, "девять": 9, "десять": 10,
    "одиннадцать": 11, "двенадцать": 12,
}
_TERM_COUNT = r"(?:[1-9]\d{0,2}|" + "|".join(sorted(_TERM_WORDS, key=len, reverse=True)) + r")"
_DIGIT = r"[1-9]\d{0,5}"
_SEAT_UNIT = (
    r"рабоч\w*\s+мест\w*|пользовател\w*|сотрудник\w*|специалист\w*|seats?|users?|мест(?:о|а)?"
)
_DEVICE_UNIT = r"устройств\w*|компьютер\w*|ноутбук\w*|devices?|computers?|pcs?|пк"
_OTHER_PLATFORM = r"mac\s?os|макос|android|андроид|ios"
_OS_FAMILY = rf"windows|виндовс|виндоус|виндовз|astra\s+linux|linux|линукс|{_OTHER_PLATFORM}"
_OS_WORD = re.compile(rf"\b({_OS_FAMILY})\b")
_NAMED_OS = rf"(?:windows\s+(?:server(?:\s+20\d\d)?|10|11)|{_OS_FAMILY})"
_PLATFORM_CHANGE = re.compile(
    rf"(?:теперь\s+)?(?:мы\s+)?(?:переходим|перешли|перехожу|переш[её]л|перешла)\s+со?\s+"
    rf"(?P<old>{_NAMED_OS})\s+на\s+(?P<target>{_NAMED_OS}|[a-z][a-z0-9_+-]{{0,40}}(?:\s+\d+(?:\.\d+)*)?)[.!]?"
)
# The evidence checker supports these families, but not their editions or builds.
_SPECIFIC_OTHER_PLATFORM = re.compile(
    rf"\b({_OTHER_PLATFORM})\s+(?:(?:верси\w*|version)\b|v?\d|"
    r"(?!for\b|and\b|or\b|on\b|with\b|only\b)[a-z]+\b)"
)
# A named but unsupported OS in an explicit field correction invalidates the old choice.
# Keep only the unresolved flag; never copy the customer's unknown identifier into state.
_NAMED_PLATFORM = re.compile(
    r"(?:(?:точнее|поправка|теперь|уточняю)[,:]?\s+)?(?:наша\s+)?"
    r"(?:ос|платформа|операционная\s+система)(?:\s*[:=—–-]\s*|\s+)"
    r"[a-z][a-z0-9._+-]{0,40}(?:\s+\d[\d.]*)?[.!]?"
)
_OS_ANY = re.compile(
    r"\b(?:ос|операционн\w+\s+систем\w+|платформ\w+|os|platform)\s+не\s+(?:важн\w+|име\w+\s+значен\w+)"
    r"|не\s*важн\w+\s*,?\s*(?:какая\s+|какой\s+)?(?:ос|операционн\w+\s+систем\w+|платформ\w+|os|platform)\b"
    r"|\bлюб(?:ая|ую|ой)\s+(?:ос|операционн\w+\s+систем\w+|платформ\w+)\b(?!\s+кроме\b)"
    r"|\bany\s+(?:os|platform)\b"
    r"|\b(?:os|platform)\s+(?:does\s+not|doesn't|is\s+not)\s+(?:matter|important)\b"
    r"|\bбез\s+привязки\s+к\s+(?:ос|платформ\w+)\b"
)
_NEG_BEFORE = re.compile(
    r"(?:^|\s)(?:не|без|not|no|except|кроме)\s+"
    r"(?:(?:нуж\w+|хочу|надо|под|для|for|на|ос|операционн\w+|систем\w+)\s+)*$"
)
_NEG_AFTER = re.compile(r"^\s+не\s+(?:нуж\w+|подход\w+|рассматрива\w+|поддерж\w+)")
_INEXACT_BEFORE = re.compile(
    r"(?:около|примерно|приблизительно|от|до|не\s+менее|не\s+более|"
    r"более\s+чем|меньше\s+чем|больше\s+чем|around|about|approximately|up\s+to)\s+$"
)
_ALT_BEFORE = re.compile(rf"(?:{_DIGIT})\s*(?:[-–—]|или|либо|or)\s+$")
_ALT_AFTER_NUMBER = re.compile(rf"\s*,?\s*(?:или|либо|or)\s+{_DIGIT}\b")
_COUNT = re.compile(rf"\b(?P<count>{_DIGIT})\s+(?P<unit>{_SEAT_UNIT}|{_DEVICE_UNIT})\b")
_COUNT_CORRECTION = re.compile(
    rf"\bне\s+{_DIGIT}\s+(?P<unit>{_SEAT_UNIT}|{_DEVICE_UNIT})\s*,\s*а\s+(?P<new>{_DIGIT})\b"
)
_SEAT_KIND = re.compile(rf"(?:{_SEAT_UNIT})\Z")
_DEVICE_KIND = re.compile(rf"(?:{_DEVICE_UNIT})\Z")
_TERM = re.compile(
    rf"\b(?:срок(?:ом)?(?:\s+действия)?\s+)?(?:на|for)\s+(?:(?P<count>{_TERM_COUNT})\s+)?"
    r"(?P<unit>полгода|месяц(?:а|ев)?|мес|год(?:а|ов)?|лет|months?|years?)\b"
)
_TERM_ALT_AFTER = re.compile(r"\s*,?\s*(?:или|либо|or)\b")


def patch_requirements(message, previous) -> dict:
    """Return the next active requirements after one client message."""
    state = _sanitize(previous)
    text = _fold(message)
    if text:
        transition = _PLATFORM_CHANGE.fullmatch(text)
        _apply_os(state, "платформа " + transition["target"] if transition else text)
        _apply_quantities(state, text)
        _apply_term(state, text)
    return _export(state)


def catalog_constraints(message, previous):
    """Translate typed customer requirements to fields understood by the catalog checks."""
    prior = previous.get("platform")
    specific = r"windows(?: server)?(?: (?:10|11|20\d\d))?"
    if not isinstance(prior, str) or (prior not in _CATALOG_OS | {"unresolved"} and not re.fullmatch(specific, prior)):
        prior = None
    state = patch_requirements(message, {**previous, "os": prior.split()[0] if prior else None})
    family = state.pop("os")
    result = {key: value for key, value in state.items() if value is not None}
    text = _fold(message)
    if transition := _PLATFORM_CHANGE.fullmatch(text):
        text = "платформа " + transition["target"]
    if family in _CATALOG_OS:
        result["platform"] = family
    if family == "windows":
        versions = set(re.findall(r"\bwindows\s+(?:server(?:\s+20\d\d)?|10|11|20\d\d)\b", text))
        if len(versions) == 1:
            result["platform"] = next(iter(versions))
        if len(versions) > 1 or re.search(r"\b(?:10|11|20\d\d)\s*(?:/|или|либо|и)\s*(?:10|11|20\d\d)\b", text):
            result["platform"] = "unresolved"
        elif not versions and prior and prior.startswith("windows ") and not re.search(r"\bwindows\b", text):
            result["platform"] = prior
    elif family is None and (prior == "unresolved" or _OS_WORD.search(text) or _NAMED_PLATFORM.fullmatch(text)):
        result["platform"] = "unresolved"
    elif any(_family(m[1]) == family for m in _SPECIFIC_OTHER_PLATFORM.finditer(text)):
        result["platform"] = "unresolved"
    return result


def amendment_selection(message, previous, needs):
    """Bind a standalone change of constraints only to one owner-confirmed previous item."""
    if not isinstance(previous, Mapping):
        return None
    state = previous.get("state") or {}
    if not isinstance(state, Mapping):
        return None
    selected = state.get("selected_offer_id")
    old = previous.get("agent_requirements") or {}
    if (not isinstance(selected, str) or state.get("candidate_ids") != [selected]
            or not isinstance(old, Mapping) or not old or old == needs or not needs or needs.get("platform") == "unresolved"):
        return None
    # Consume only typed conditions and connective words. A product, new goal, question
    # about a feature, or arbitrary trailing text makes this a new unbound request.
    rest = _fold(message)
    if transition := _PLATFORM_CHANGE.fullmatch(rest):
        origin = catalog_constraints(transition["old"], {}).get("platform")
        before = old.get("platform")
        return selected if origin and isinstance(before, str) and (before == origin or before.startswith(origin + " ")) else None
    if not any(rule.search(rest) for rule in (_COUNT_CORRECTION, _COUNT, _TERM, _OS_ANY, _OS_WORD)):
        return None
    for condition in (_COUNT_CORRECTION, _COUNT, _TERM, _OS_ANY):
        rest = condition.sub(" ", rest)
    rest = re.sub(r"\bwindows\s+(?:server(?:\s+20\d\d)?|10|11)\b", " ", rest)
    rest = _OS_WORD.sub(" ", rest)
    rest = re.sub(r"\b(?:точнее|уточняю|поправка|исправление|теперь|всё-таки|все-таки|"
                  r"нужно|нужна|нужен|нужны|надо|у\s+нас|платформа|платформу|ос|"
                  r"операционная\s+система|на|под|для|не|а|и|вместо)\b", " ", rest)
    return selected if not rest.strip(" \t\n,.!—–:") else None


def _fold(message) -> str:
    if not isinstance(message, str):
        return ""
    text = unicodedata.normalize("NFKC", message).replace("\u00a0", " ").replace("ё", "е").casefold()
    return re.sub(r"\s+", " ", text).strip()


def _sanitize(previous) -> dict:
    if not isinstance(previous, Mapping):
        return _export({})
    return _export({
        "os": _os_token(previous.get("os")),
        "seats": previous.get("seats"),
        "devices": previous.get("devices"),
        "term_months": previous.get("term_months"),
    })


def _export(state) -> dict:
    os_value = state.get("os") if isinstance(state, Mapping) else None
    return {
        "os": os_value if os_value in _OS_VALUES else None,
        "seats": _bounded(state.get("seats") if isinstance(state, Mapping) else None, _MAX_COUNT),
        "devices": _bounded(state.get("devices") if isinstance(state, Mapping) else None, _MAX_COUNT),
        "term_months": _bounded(state.get("term_months") if isinstance(state, Mapping) else None, _MAX_MONTHS),
    }


def _os_token(value):
    if not isinstance(value, str):
        return None
    token = " ".join(value.casefold().replace("ё", "е").split())
    return token if token in _OS_VALUES else None


def _bounded(value, limit):
    if type(value) is int and 1 <= value <= limit:
        return value
    return None


def _apply(state, field, action, value=None):
    if action == "set":
        state[field] = value
    elif action == "clear":
        state[field] = None
    elif action == "drop_if" and state[field] == value:
        state[field] = None


def _negated_span(text, start, end) -> bool:
    return bool(_NEG_BEFORE.search(text[max(0, start - 48):start]) or _NEG_AFTER.match(text, end))


def _family(token: str) -> str:
    if "linux" in token or token == "линукс":
        return "linux"
    if token.startswith(("mac", "мак")):
        return "macos"
    if token in {"android", "андроид"}:
        return "android"
    if token == "ios":
        return "ios"
    return "windows"


def _os_mentions(text):
    mentions = []
    for match in _OS_WORD.finditer(text):
        mentions.append((_family(match.group(1)), _negated_span(text, match.start(), match.end()), match.start(), match.end()))
    return mentions


def _conflicting_or(text, mentions) -> bool:
    for index, (left, _, _, end) in enumerate(mentions):
        for right, _, start, _ in mentions[index + 1:]:
            if left != right and re.search(r"\b(?:или|либо|or)\b|/", text[end:start]):
                return True
    return False


def _apply_os(state, text):
    mentions = _os_mentions(text)
    if not mentions and _NAMED_PLATFORM.fullmatch(text):
        _apply(state, "os", "clear")
        return
    positives = {family for family, negated, _, _ in mentions if not negated}
    negatives = {family for family, negated, _, _ in mentions if negated}
    conflict = _conflicting_or(text, mentions) or len(positives) > 1 or not positives.isdisjoint(negatives)
    if len(positives) == 1 and not conflict:
        _apply(state, "os", "set", next(iter(positives)))
        return
    if _OS_ANY.search(text) and not positives:
        _apply(state, "os", "set", "any")
        return
    if conflict or state["os"] in negatives:
        _apply(state, "os", "clear")


def _kind(unit: str):
    if _SEAT_KIND.fullmatch(unit):
        return "seats"
    if _DEVICE_KIND.fullmatch(unit):
        return "devices"
    return None


def _apply_quantities(state, text):
    grouped = {"seats": [], "devices": []}
    blocked = {"seats": False, "devices": False}
    covered = []
    for match in _COUNT_CORRECTION.finditer(text):
        kind = _kind(match["unit"])
        value = _bounded(int(match["new"]), _MAX_COUNT)
        if kind is None or value is None:
            if kind is not None:
                blocked[kind] = True
            continue
        grouped[kind].append((value, False, match.start(), match.end()))
        covered.append(match.span())
    for match in _COUNT.finditer(text):
        if any(start <= match.start() < end for start, end in covered):
            continue
        kind = _kind(match["unit"])
        if kind is None:
            continue
        if _INEXACT_BEFORE.search(text[max(0, match.start() - 32):match.start()]) or _ALT_BEFORE.search(
            text[max(0, match.start() - 24):match.start()]
        ) or _ALT_AFTER_NUMBER.match(text, match.end()):
            blocked[kind] = True
            continue
        value = _bounded(int(match["count"]), _MAX_COUNT)
        if value is None:
            blocked[kind] = True
            continue
        grouped[kind].append((value, _negated_span(text, match.start(), match.end()), match.start(), match.end()))
    for field, mentions in grouped.items():
        if blocked[field]:
            continue
        positives = {value for value, negated, _, _ in mentions if not negated}
        negatives = {value for value, negated, _, _ in mentions if negated}
        if len(positives) == 1 and positives.isdisjoint(negatives):
            _apply(state, field, "set", next(iter(positives)))
        elif not positives and len(negatives) == 1:
            _apply(state, field, "drop_if", next(iter(negatives)))


def _months(count, unit):
    if unit == "полгода":
        return 6 if count is None else None
    if unit in {"мес", "месяц", "month"} or unit.startswith("месяц") or unit.startswith("month"):
        multiplier = 1
        singular = unit in {"мес", "месяц", "month"}
    elif unit in {"год", "лет", "year"} or unit.startswith("год") or unit.startswith("year"):
        multiplier = 12
        singular = unit in {"год", "year"}
    else:
        return None
    if count is None:
        if not singular:
            return None
        count = 1
    total = count * multiplier
    return total if 1 <= total <= _MAX_MONTHS else None


def _term_count(token):
    if token is None:
        return None
    if token.isdigit():
        return int(token)
    return _TERM_WORDS.get(token)


def _apply_term(state, text):
    mentions = []
    ambiguous = False
    for match in _TERM.finditer(text):
        if _INEXACT_BEFORE.search(text[max(0, match.start() - 32):match.start()]) or _TERM_ALT_AFTER.match(text, match.end()):
            ambiguous = True
            continue
        value = _months(_term_count(match["count"]), match["unit"])
        if value is None:
            ambiguous = True
            continue
        mentions.append((value, _negated_span(text, match.start(), match.end())))
    if ambiguous:
        return
    positives = {value for value, negated in mentions if not negated}
    negatives = {value for value, negated in mentions if negated}
    if len(positives) == 1 and positives.isdisjoint(negatives):
        _apply(state, "term_months", "set", next(iter(positives)))
    elif not positives and len(negatives) == 1:
        _apply(state, "term_months", "drop_if", next(iter(negatives)))
