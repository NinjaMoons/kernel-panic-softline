"""Private continuation of a pair actually shown to the owner, without persisting an offer action."""

from .catalog_comparison import ComparisonChoice, comparison_choice
from .consultation import _answer_comparison_choice, _state

RECHECK = "Перепроверить сравнение по текущему каталогу"
ACTION = {"label": "Перепроверить сравнение", "message": RECHECK}
# The two existing single-condition buttons. Other conditions must be restated in full.
_PURCHASE_MESSAGES = {
    "Какой из вариантов подходит для новой покупки?",
    "Какой из вариантов подходит для продления лицензии?",
}


def capture(journal, owner_session, result, message, revision):
    """The initial pair must match the positions, IDs and sources from the owner's previous list."""
    state = _state(result.get("state"))
    compared = state.get("compared_offers")
    if not compared or compared["revision"] != revision:
        return None
    ids = compared["offer_ids"]
    positions = [state["candidate_ids"].index(sku) + 1 for sku in ids]
    pair = {"ids": ids, "positions": positions}
    if result.get("comparison"):
        previous = journal.events(*owner_session, limit=1)
        if not previous:
            return None
        last = previous[0]
        shown = last.get("offer_ids", [])
        sources = {(s.get("offer_id"), s.get("url"), s.get("revision")) for s in last.get("sources", [])}
        refs = result.get("sources", [])
        if ([s.get("offer_id") for s in refs] == ids
                and all(position <= len(shown) and shown[position - 1] == sku for sku, position in zip(ids, positions))
                and all((s["offer_id"], s.get("url"), revision) in sources and s.get("revision") == revision for s in refs)):
            return {**pair, "displayed_ids": shown}
        return None
    saved = journal.latest_continuation(*owner_session) or {}
    prior = saved.get("comparison_basis") or {}
    if saved.get("revision") != revision or any(prior.get(k) != v for k, v in pair.items()):
        return None
    choice = comparison_choice(message)
    if choice is None:
        return None
    if (choice.criterion == "new_seats" and type(choice.target) is int
            and compared.get("seat_count") == choice.target
            and prior.get("displayed_ids") == state["candidate_ids"]):
        return {**pair, "displayed_ids": prior["displayed_ids"], "purchase": "new_seats", "seats": choice.target}
    if (message in _PURCHASE_MESSAGES and choice.criterion == "license_kind" and choice.target in {"new", "renewal"}
            and result["status"] == "answered" and result.get("actions")
            and any(s.get("content_sha256") and s.get("revision") == revision for s in result.get("sources", []))):
        if prior.get("displayed_ids") == state["candidate_ids"]:
            return {**pair, "displayed_ids": prior["displayed_ids"], "purchase": choice.target}
        return {**pair, "purchase": "ask"}
    return {**pair, "purchase": "ask"}


def recheck(catalog, saved):
    """Re-read both source cards for exactly the stored criterion. Never copy a previous action."""
    basis = saved["comparison_basis"]
    state = _state(saved["state"])
    result = {"path": "C", "state": state, "offers": [], "sources": [], "actions": [], "status": "clarify",
              "answer": "Заново выберите две позиции и уточните все условия сравнения."}
    kind = basis.get("purchase")
    if kind not in {"new", "renewal", "new_seats"}:
        return result
    ids, positions = basis["ids"], basis["positions"]
    if len(ids) != 2 or len(positions) != 2 or any(type(pos) is not int for pos in positions):
        return result
    shown = basis.get("displayed_ids")
    if shown is None and sorted(positions) == [1, 2]:
        # Older receipts stored only the two identifiers and their original positions.
        shown = [sku for _, sku in sorted(zip(positions, ids))]
    if not isinstance(shown, list) or any(not 1 <= pos <= len(shown) or shown[pos - 1] != sku
                                          for pos, sku in zip(positions, ids)):
        return result
    choice = ComparisonChoice("license_kind", kind)
    if kind == "new_seats":
        seats = basis.get("seats")
        if type(seats) is not int or not 1 <= seats <= 999999:
            return result
        choice = ComparisonChoice("new_seats", seats)
    state.update(candidate_ids=shown, compared_offers={"offer_ids": ids, "revision": saved["revision"]})
    checked = _answer_comparison_choice(catalog, state, choice)
    if kind != "new_seats":
        # Preserve the saved single-criterion response's field-receipt contract.
        checked["sources"] = [source for source in checked["sources"] if source.get("content_sha256")]
    return checked
