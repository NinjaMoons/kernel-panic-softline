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
    if len(inputs) > 1 and inputs[-1].get("role") != "tool":
        return None
    # A rejected invocation provides feedback but no catalog evidence. Keep the
    # same stage, tool restrictions and thinking setting when the model retries it.
    for item in reversed(inputs[1:]):
        if item.get("role") != "tool":
            continue
        try:
            observation = json.loads(item.get("content", ""))
        except (TypeError, ValueError):
            return None
        if not isinstance(observation, dict):
            return None
        if observation.get("status") != "invalid_arguments":
            tool, status = item.get("tool_name"), observation.get("status")
            break
    else:
        return "search", {}, (
            "Вызови search с двумя обязательными аргументами. query — строка с артикулом из вопроса "
            "без слова «артикул», знака вопроса и префикса catalog:. exact — логическое true без кавычек."
        )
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
