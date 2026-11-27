"""One server decision for a Softline turn. Chat and quote read this object.

Unknown is not incompatibility. An empty shortlist is not catalog absence.
A missing price is not zero. One mail product does not close a file-protection need.
"""

import re

from backend.intent import fold


_SEATS = re.compile(r"(\d{1,5})\s*(?:пользовател\w*|ящик\w*|мест\w*)")
_FILES = re.compile(r"файл")
_MAIL = re.compile(r"почт")
_LABELS = {
    "platform": "платформа",
    "seats": "количество мест",
    "license": "тип лицензии",
    "mail": "почта",
    "files": "файлы",
}


def conditions(message: str, state: dict | None = None) -> dict:
    text = fold(f"{message} {(state or {}).get('requirements') or ''}")
    seats = _SEATS.search(text)
    license_kind = "renewal" if "продлен" in text else "new" if re.search(r"первичн|нов(ая|ую|ый)", text) else None
    platform = "windows" if "windows" in text else None
    return {
        "platform": platform,
        "seats": int(seats.group(1)) if seats else None,
        "license": license_kind,
        "mail": bool(_MAIL.search(text)),
        "files": bool(_FILES.search(text)),
    }


def build_decision(message: str, result: dict) -> dict:
    state = result.get("state") if isinstance(result.get("state"), dict) else {}
    offers = result.get("offers") if isinstance(result.get("offers"), list) else []
    sources = result.get("sources") if isinstance(result.get("sources"), list) else []
    kept = conditions(message, state)
    both = kept["mail"] and kept["files"]
    status = result.get("status")
    verdict = {"answered": "supported", "results": "feasible", "clarify": "clarify"}.get(status, "unknown")
    unmet = []
    if both:
        unmet.append("защита файлов не доказана почтовым продуктом")
        if verdict == "feasible":
            verdict = "unknown"
    assessment = result.get("assessment") or {}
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
