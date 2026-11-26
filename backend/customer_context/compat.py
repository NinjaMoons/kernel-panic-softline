"""Shapes for unmerged Agent Core v2 and Solution Architect.

Those branches are not imported and are not modified. The dictionaries below
match the fields their public models already expose: ActionContext
(latest, history, revision, can_edit) and an assessment candidate
(id, lines[].name, lines[].sku, lines[].quantity, catalog_revision).
Prices inside an assessment are ignored. Nothing here confirms an order.
"""

from .service import ContextError


def options_from_assessment(payload: dict) -> list[str]:
    if not str(payload.get("catalog_revision") or "").strip():
        raise ContextError(422, "Нужна ревизия каталога архитектора.")
    labels = []
    for candidate in payload.get("candidates") or []:
        lines = candidate.get("lines") or []
        if len(lines) != 1:
            raise ContextError(422, "В память обращения переносится вариант из одной позиции.")
        name = str(lines[0].get("name") or "").strip()
        sku = str(lines[0].get("sku") or "").strip()
        if not name or not sku or "total" in name.casefold() or name[:1].isdigit():
            raise ContextError(422, "Название варианта должно быть именем позиции, не ценой.")
        labels.append(name)
    if not 2 <= len(labels) <= 8 or len(set(labels)) != len(labels):
        raise ContextError(422, "Нужны различимые варианты архитектора.")
    return labels


def agent_core_brief(card: dict) -> dict:
    excerpts = card.get("relevant_excerpts") or []
    return {
        "latest": card.get("goal") or "",
        "history": [
            {"role": "evidence", "text": item.get("excerpt", ""), "trust": "untrusted"}
            for item in excerpts
        ],
        "revision": card.get("revision"),
        "can_edit": False,
        "confirmed": card.get("confirmed") or [],
        "proposed_not_order": card.get("proposed") or [],
        "unknown": card.get("unknown") or [],
        "conflicts": card.get("conflicts") or [],
        "quote_version_ref": card.get("quote_version_ref"),
        "allowed_actions": card.get("allowed_actions") or [],
        "policy": card.get("policy"),
    }
