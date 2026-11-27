"""Keep clearly separate product needs distinct across consultation turns."""

from collections.abc import Mapping
import re


_GOALS = {
    "photo": ("Фоторедактор", r"фоторедактор\w*|редактор\w*\s+(?:фото|фотографи\w*|снимк\w*)"),
    "antivirus": ("Антивирус", r"антивирус\w*|anti-?virus"),
    "mail": ("Почтовый сервер", r"почтов\w*\s+сервер\w*|mail\s+server"),
    "backup": ("Резервное копирование", r"резервн\w*\s+копирован\w*|б[эе]кап\w*|backup"),
}
_GOAL = re.compile(r"\b(?:" + "|".join(
    f"(?P<{kind}>{pattern})" for kind, (_, pattern) in _GOALS.items()
) + r")\b", re.IGNORECASE)
_JOIN = re.compile(r"\b(?:и|плюс|а\s+также)\s+(?:отдельн\w*\s+)?$")
_NEGATED = re.compile(r"\b(?:без|кроме|исключая|не\s+(?:нуж\w*|ищ\w*|предлаг\w*))\s*$")
_SHARED = re.compile(r"^(?:для|на|под|без|с\s+бюджетом|не\s+дороже)\b")
_PICK = re.compile(r"^(?:давайте\s+)?(?P<order>сначала|теперь|потом|следом)\s+")
_WANTED_ACTION = re.compile(
    r"\b(?:хочу|хотим|надо|нужно|требуется|чем|где)\s+(?:научиться\s+)?"
    r"(?P<action>[а-яё]{2,}(?:ть|ти|чь)(?:ся|сь)?)\b", re.I,
)
_PURPOSE_CLAUSE = re.compile(
    r"\b(?:программ[ау]|приложени[ея]|средство|инструмент|систем[ау]|решение|софт|по)"
    r"[\s,]+(?:для того,?\s+)?чтобы\s+\S", re.I,
)
_TRANSACTION = re.compile(r"купить|покупать|заказать|оплатить|продлить|приобрести|скачать|заплатить")


def activity_scope(text: str) -> str | None:
    """After an empty lookup, distinguish a declared software goal from an unqualified activity."""
    if _PURPOSE_CLAUSE.search(text):
        return "software"
    match = _WANTED_ACTION.search(text)
    if (match and not _TRANSACTION.fullmatch(match["action"])
            and not re.search(r"\bне\s+$", text[:match.start()]) and re.search(r"\w", text[match.end():])):
        return "unspecified"
    return None


def pair(text: str) -> dict[str, str]:
    """Split an affirmative conjunction of two supported product classes."""
    matches = list(_GOAL.finditer(text))
    if len(matches) != 2 or matches[0].lastgroup == matches[1].lastgroup:
        return {}
    first, second = matches
    prefix = text[:first.start()]
    between = text[first.end():second.start()]
    join = _JOIN.search(between)
    if not join or _NEGATED.search(prefix) or re.search(r"\b(?:или|либо)\b", between):
        return {}
    first_detail = between[:join.start()].strip(" ,;")
    second_detail = text[second.end():].strip(" ,;")
    if not first_detail and _SHARED.match(second_detail):
        first_detail = second_detail
    return {
        match.lastgroup: " ".join(part.strip() for part in (prefix, match[0], detail) if part.strip())[:700]
        for match, detail in ((first, first_detail), (second, second_detail))
    }


def retained(value) -> dict[str, str]:
    if not isinstance(value, Mapping):
        return {}
    return {
        kind: value[kind][:700]
        for kind in _GOALS
        if isinstance(value.get(kind), str) and value[kind].strip()
    } if 1 <= len(value) <= 2 else {}


def selected(text: str, pending: Mapping[str, str], *, awaiting_priority: bool) -> tuple[str, str] | None:
    order = _PICK.match(text)
    if not order and not awaiting_priority:
        return None
    choice = text[order.end():] if order else text
    match = _GOAL.match(choice)
    if not match or match.lastgroup not in pending or _GOAL.search(choice, match.end()):
        return None
    detail = choice[match.end():].strip(" ,;.!?")
    if detail and not _SHARED.match(detail):
        return None
    return match.lastgroup, detail


def actions(pending: Mapping[str, str], *, first: bool) -> list[dict[str, str]]:
    prefix = "Сначала" if first else "Теперь"
    labels = [f"{prefix} {_GOALS[kind][0].lower()}" for kind in pending]
    return [{"label": label, "message": label} for label in labels]


def question(pending: Mapping[str, str]) -> str:
    choices = " или ".join(_GOALS[kind][0].lower() for kind in pending)
    return f"Вижу две отдельные задачи. Что подобрать сначала: {choices}?"
