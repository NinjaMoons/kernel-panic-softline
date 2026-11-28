"""Expose applicable native tools for one explicit catalog-field question on small local models."""
import json

from .memory_layers import catalog_question_field
from .references import SKU_REFERENCE


def exact_fact_step(inputs, final_format):
    if not inputs or not final_format or final_format.get("name") != "consult_outcome":
        return None
    first = inputs[0]
    if first.get("role") != "user":
        return None
    try:
        data = json.loads(first.get("content", ""))
    except (TypeError, ValueError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("message"), str) or data.get("amended_selection"):
        return None
    text = data["message"].casefold().replace("ё", "е")
    codes = SKU_REFERENCE.findall(text)
    if len(codes) != 1:
        return None
    field = catalog_question_field(text, codes[0].rstrip("."))
    if not field or field not in (data.get("allowed_fields") or []):
        return None
    if len(inputs) == 1:
        return "search", {}, (
            "Сначала вызови search. В query скопируй только сам артикул из вопроса без знака вопроса, "
            "слова «артикул» и префикса catalog:. Для артикула exact=true."
        )
    last = inputs[-1]
    if last.get("role") != "tool":
        return None
    try:
        observation = json.loads(last.get("content", ""))
    except (TypeError, ValueError):
        return None
    if not isinstance(observation, dict):
        return None
    tool, status = last.get("tool_name"), observation.get("status")
    if tool == "search" and status == "exact_found":
        items = observation.get("items") or []
        if len(items) == 1 and isinstance(items[0].get("ref"), str):
            return "read", {"ref": [items[0]["ref"]], "field": [field]}, (
                "Прочитай запрошенное поле. Полный ref выдан инструментом search; "
                "используй точный JSON Pointer в параметре field."
            )
    if tool == "read" and status == "verified" and observation.get("field") == field:
        return "check", {"ref": [observation["ref"]]}, "Проверь прочитанную карточку с тем же полным ref."
    if tool == "check" and status == "checked":
        return "submit_answer", {}, (
            "Верни action=fact. Скопируй полные ref, field и value из подтверждённого ответа инструмента read. "
            "Не заменяй значение описанием продукта или результатом проверки check."
        )
    return None
