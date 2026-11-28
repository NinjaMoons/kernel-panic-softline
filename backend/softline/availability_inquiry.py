"""Check the selected card before asking the existing manager queue about stock or supply."""

import sqlite3

from .agent_evidence import _anchor, _observation
from .catalog_agent import _accepted_handoff_source
from .consultation import _result, _state


COMMAND = "Попросить менеджера проверить наличие выбранной позиции"


def availability_inquiry(catalog, journal, owner_session, *, selected_offer_id, expected_event_id=None):
    """Require an explicit selection and a retained source from the owner's last displayed list."""
    state = _state(None)
    if journal is None or not owner_session:
        return _result("Передача вопроса менеджеру в этом диалоге недоступна.", state, "C", "clarify")
    refresh = "Обновите подборку и выберите карточку, для которой нужно проверить наличие."
    if not isinstance(selected_offer_id, str) or not selected_offer_id:
        return _result(refresh, state, "C", "clarify")
    try:
        previous = journal.offered_source(*owner_session, selected_offer_id, selected=selected_offer_id,
                                          expected_event=expected_event_id)
        if not previous:
            return _result(refresh, state, "C", "clarify")
        revision = catalog.manifest()["revision"]
        if previous.get("revision") != revision:
            return _result(refresh, state, "C", "clarify")
        row = catalog.get(selected_offer_id)
        identity = _accepted_handoff_source(row, revision)
        if (not identity or identity != (selected_offer_id, previous.get("url"), revision)
                or catalog.manifest()["revision"] != revision):
            return _result(refresh, state, "C", "clarify")
    except sqlite3.Error:
        return _result("Не удалось проверить карточку. Обновите подборку и повторите выбор.", state, "C", "unknown")

    state.update(candidate_ids=[selected_offer_id], selected_offer_id=selected_offer_id)
    sources = [{"offer_id": selected_offer_id, "url": row["url"], "revision": revision}]
    stock = _anchor(row, "/available")
    if stock is not None:
        sources.append({"offer_id": selected_offer_id, **_observation(stock)["source"], "value": stock.value})
    if stock is not None and stock.value == "true":
        answer = (f"В выгрузке каталога позиция {selected_offer_id} отмечена как доступная. "
                  "Фактический остаток и срок поставки требуют отдельного подтверждения.")
        return {**_result(answer, state, "C", "answered"), "sources": sources}

    if stock is None:
        question = "наличие"
        answer = f"В выгрузке нет сведений о наличии позиции {selected_offer_id}. "
    else:
        question = "поставка"
        answer = f"В выгрузке позиция {selected_offer_id} отмечена как недоступная. "
    answer += ("Прошу менеджера проверить наличие. " if question == "наличие"
               else "Прошу менеджера уточнить возможность поставки. ")
    answer += "Ответ менеджера появится в этом диалоге."
    return {**_result(answer, state, "C", "unknown"), "sources": sources, "escalate": True,
            "manager_offer_ids": [selected_offer_id],
            "manager_question": [{"offer_id": selected_offer_id, "fields": [question]}]}
