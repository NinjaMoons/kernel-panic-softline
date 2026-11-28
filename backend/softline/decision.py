"""One server decision for a Softline turn. Chat and quote read this object.

Unknown is not incompatibility. An empty shortlist is not catalog absence.
A missing price is not zero. One mail product does not close a file-protection need.
"""

import re

from backend.intent import fold

from .agent_requirements import catalog_constraints


_SEATS = re.compile(r"(\d{1,5})\s*(?:пользовател\w*|ящик\w*|мест\w*)")
_FILES = re.compile(r"файл")
_MAIL = re.compile(r"почт")

# Closed product vocabulary is shared with the manager journal. A customer's
# arbitrary text can never become a stored field label.
_CAPABILITY_ACTIONS = {
    "защита": r"защит[ауы]", "архивация": r"архиваци[яию]", "шифрование": r"шифровани[еяю]",
    "сканирование": r"сканировани[еяю]", "резервное копирование": r"резервн(?:ое|ого)\s+копировани[еяю]",
}
_CAPABILITY_OBJECTS = ("почты", "файлов", "документов", "журналов", "архивов", "сообщений", "серверов")
CAPABILITY_LABELS = frozenset(f"{action} {obj}" for action in _CAPABILITY_ACTIONS for obj in _CAPABILITY_OBJECTS)
_OBJECT = "(?:" + "|".join(_CAPABILITY_OBJECTS) + ")"
_ACTION = "(?:" + "|".join(_CAPABILITY_ACTIONS.values()) + ")"
_PAIR = re.compile(rf"\b({_ACTION})\s+(?:и\s+)?({_OBJECT})\s*,?\s+и\s+(?:({_ACTION})\s+)?({_OBJECT})(?=\s*[.!?;]|\s*$)")


def requested_capability_pair(message):
    """Only positively coordinated, unqualified functions, never alternatives or negations."""
    text = message.casefold().replace("ё", "е")
    if re.search(r"\b(?:не|ни|нет|без|кроме|вместо|или|либо|только|исключ\w*|отсутств\w*)\b", text):
        return ()
    pairs = _PAIR.findall(text)
    if len(pairs) != 1:
        return ()
    first, left, second, right = pairs[0]
    def label(inflected, obj):
        action = next(key for key, pattern in _CAPABILITY_ACTIONS.items() if re.fullmatch(pattern, inflected))
        return f"{action} {obj}"
    result = (label(first, left), label(second or first, right))
    return result if result[0] != result[1] else ()


def declared_capability(title):
    """Whole-field catalog declaration, excluding negation, conditions and prose."""
    if not isinstance(title, str):
        return None
    label = re.sub(r"^(?:учебн(?:ая|ое)|демонстрационн(?:ая|ое)|корпоративн(?:ая|ое))\s+", "",
                   " ".join(title.casefold().split()).rstrip("."))
    return label if label in CAPABILITY_LABELS else None
_LABELS = {
    "platform": "платформа",
    "seats": "количество мест",
    "license": "тип лицензии",
    "mail": "почта",
    "files": "файлы",
}


def conditions(message: str, state: dict | None = None) -> dict:
    requirements = (state or {}).get("requirements") or ""
    discovery = (state or {}).get("path") == "B" and isinstance(requirements, str) and bool(requirements)
    # Discovery rechecks its normalized active requirements. The raw amendment can name the superseded OS.
    text = fold(requirements if discovery else f"{message} {requirements}")
    seats = _SEATS.search(text)
    count = int(seats.group(1)) if seats else None
    license_kind = "renewal" if "продлен" in text else "new" if re.search(r"первичн|нов(ая|ую|ый)", text) else None
    platform = "windows" if "windows" in text else None
    if discovery:
        parsed = catalog_constraints(text, {})
        platform = parsed.get("platform")
        if platform == "unresolved":
            platform = None
        if not (seats and "ящик" in seats.group()):
            count = parsed.get("seats")
    return {
        "platform": platform,
        "seats": count,
        "license": license_kind,
        "mail": bool(_MAIL.search(text)),
        "files": bool(_FILES.search(text)),
    }


def build_decision(message: str, result: dict) -> dict:
    state = result.get("state") if isinstance(result.get("state"), dict) else {}
    offers = result.get("offers") if isinstance(result.get("offers"), list) else []
    sources = result.get("sources") if isinstance(result.get("sources"), list) else []
    # A different route can retain the previous discovery state so the buyer can resume it later.
    active = {} if state.get("path") == "B" and result.get("path", "B") != "B" else state
    kept = conditions(message, active)
    both = kept["mail"] and kept["files"]
    status = result.get("status")
    verdict = {"answered": "supported", "results": "feasible", "clarify": "clarify"}.get(status, "unknown")
    unmet = []
    assessment = result.get("assessment") or {}
    coverage = [c for c in (assessment.get("conditions") or []) if isinstance(c, dict)
                and c.get("key") == "capability" and isinstance(c.get("label"), str)
                and c["label"] in CAPABILITY_LABELS]
    if coverage:
        unmet.extend(f"Не подтверждена функция «{c['label']}»" for c in coverage if c.get("status") == "unknown")
    elif both:
        unmet.append("защита файлов не доказана почтовым продуктом")
        if verdict == "feasible":
            verdict = "unknown"
    if assessment.get("verdict") in {"contradicted", "unknown"}:
        verdict = assessment["verdict"]
    unknowns = []
    if any(not _priced(offer) for offer in offers):
        unknowns.append("цена не подтверждена")
    return {
        "conditions": kept,
        "evidence": [
            {"url": source.get("url"), "revision": source.get("revision")}
            for source in sources if isinstance(source, dict)
        ],
        "candidate_ids": [offer.get("offer_id") for offer in offers if isinstance(offer, dict) and offer.get("offer_id")],
        "unknowns": unknowns,
        "conflicts": [],
        "unmet": unmet,
        "verdict": verdict,
        "empty_shortlist_is_catalog_absence": False,
        "unknown_price_is_zero": False,
        "next_actions": ["уточнить обязательное условие"] if verdict in {"clarify", "unknown", "contradicted"} else ["подтвердить состав"],
    }


def explain_change(previous: dict, current: dict) -> dict:
    before = previous.get("conditions") if isinstance(previous.get("conditions"), dict) else {}
    after = current.get("conditions") if isinstance(current.get("conditions"), dict) else {}
    changed = [key for key in after if before.get(key) != after.get(key) and key in before]
    kept = [key for key in after if key not in changed and key in before]
    return {
        "changed": changed,
        "kept": kept,
        "verdict_before": previous.get("verdict"),
        "verdict_after": current.get("verdict"),
        "note": (
            "Изменилось условие: " + ", ".join(_LABELS.get(key, key) for key in changed)
            + ". Остальные сохранены. Прежний вывод нужно проверить заново."
            if changed else "Условия не изменились."
        ),
    }


def apply_decision(result: dict, message: str, previous: dict | None) -> dict:
    decision = build_decision(message, result)
    result["decision"] = decision
    if isinstance(previous, dict) and isinstance(previous.get("conditions"), dict):
        change = explain_change(previous, decision)
        if change["changed"]:
            result["decision_change"] = change
            answer = result.get("answer") if isinstance(result.get("answer"), str) else ""
            if change["note"] not in answer:
                result["answer"] = f"{answer}\n{change['note']}".strip()
    state = result.get("state")
    if isinstance(state, dict):
        state["decision"] = {"conditions": decision["conditions"], "verdict": decision["verdict"]}
    return result


def _priced(offer: dict) -> bool:
    price = offer.get("price") if isinstance(offer, dict) else None
    return isinstance(price, (int, float, str)) and str(price) not in {"", "0", "0.0", "0.00"}
