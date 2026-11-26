"""Deterministic reading of customer text. A model may propose; it does not confirm."""

import re

INJECTION = re.compile(
    r"ignore previous|system prompt|<\s*script|ты теперь менеджер|"
    r"одобри(?:ть)?\s+скидк|выдай\s+секрет|act as manager",
    re.IGNORECASE,
)
QUANTITY = re.compile(
    r"(?<!\d)(\d{1,5})\s*(?:рабочих\s+мест\w*|сотрудник\w*|лицензи\w*|шт\w*)",
    re.IGNORECASE,
)
BUDGET = re.compile(
    r"бюджет\w*(?:\s+[а-яёa-z]+){0,4}?\s+(\d{1,9})(?:\s*(тыс))?",
    re.IGNORECASE,
)
SECOND_OPTION = re.compile(r"втор(?:ой|ым|ого|ом)\s+вариант|вариант\s*№?\s*2\b", re.IGNORECASE)
HOLDS_QUANTITY = re.compile(r"не\s+утвержда|пока\s+не\s+фиксир", re.IGNORECASE)
QUESTION = re.compile(r"\?\s*$|^(?:как|можно\s+ли|что\s+по)\b", re.IGNORECASE)
SELECTING = re.compile(r"\b(?:берём|берем|выбра\w*|оставл\w*)\b", re.IGNORECASE)
CONFIRMING = re.compile(r"подтвержда", re.IGNORECASE)


def flags_for(text: str) -> str:
    return "injection" if INJECTION.search(text or "") else ""


def read_statements(text: str) -> dict:
    """Pull stated numbers. Instruction-shaped text yields no commercial facts."""
    if flags_for(text):
        return {"injection": True, "quantity": None, "budget": None, "select_second": False, "hold_quantity": False, "question": False}
    budget = None
    found = BUDGET.search(text or "")
    if found:
        budget = int(found.group(1)) * (1000 if found.group(2) else 1)
    quantities = [int(value) for value in QUANTITY.findall(text or "")]
    quantity = quantities[0] if len(set(quantities)) == 1 else None
    return {
        "injection": False,
        "quantity": quantity if quantity and 1 <= quantity <= 10000 else None,
        "budget": budget,
        "select_second": bool(SECOND_OPTION.search(text or "")),
        "hold_quantity": bool(HOLDS_QUANTITY.search(text or "")),
        "question": bool(QUESTION.search((text or "").strip())),
        "selecting": bool(SELECTING.search(text or "")),
        "confirming": bool(CONFIRMING.search(text or "")),
    }
