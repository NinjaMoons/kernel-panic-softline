"""Explicit manufacturer part numbers resolve in their own catalog namespace."""
import re

from .journal import _catalog_card_url
from .memory_layers import catalog_question_field


_LABEL = re.compile(r"\b(?:(?:артикул(?:ом|а|у)?|код(?:ом|а|у)?)\s+производителя|part[ -]+number|p/n)\b", re.I)
_CODE = re.compile(
    r'\s*[:№#]?\s*(?:«(?P<russian>[^«»\r\n]{1,128})»|"(?P<quoted>[^"\r\n]{1,128})"|'
    r'(?P<plain>[\w.+/\-]{1,128})(?![\w.+/\-]))'
)
_NAVIGATION = re.compile(
    r"(?:(?:здравствуйте|пожалуйста|покажи(?:те)?|найди(?:те)?|открой(?:те)?|ищу|нуж(?:ен|на)|"
    r"карточк[ауи]|позици[юяи]|товар|продукт|по|с|у|меня|есть|это|в|каталоге)\b|[\s,.!?;:—–-])*", re.I
)


def lookup(catalog, message):
    from .consultation import MAX_CANDIDATES, _answer_question, _result, _state

    labels = list(_LABEL.finditer(message))
    if not labels or not hasattr(catalog, "exact_identifier"):
        return None
    state = _state(None)
    if len(labels) != 1:
        return _result("Укажите один код производителя или выберите один артикул магазина.", state, "A", "clarify")
    label = labels[0]
    token = _CODE.match(message, label.end())
    if not token:
        return None
    code = (token["russian"] or token["quoted"] or token["plain"]).strip()
    if token["plain"]:
        code = code.rstrip(".")
    if not code or not any(c.isalnum() for c in code):
        return None
    remaining = message[:label.start()] + " " + message[token.end():]
    navigation = _NAVIGATION.fullmatch(remaining) is not None
    # The fact classifier expects an alphanumeric store ID. Substitute only the
    # identifier span; constraints, another SKU or other intents stay in the wording.
    def question(sku):
        return message[:label.start()] + "артикул " + sku + message[token.end():]

    if not navigation and not catalog_question_field(question("SKU"), "SKU"):
        return None
    revision, matches = catalog.exact_identifier(code, "vendor_code", literal_limit=MAX_CANDIDATES + 1)
    if not matches:
        return _result("По этому коду производителя позиция в текущем каталоге не найдена. "
                       "Проверьте написание кода или укажите артикул магазина.", state, "A", "unknown")
    shown = [row for row in matches[:MAX_CANDIDATES] if row.get("source_revision") == revision
             and _catalog_card_url(row.get("url"), row.get("offer_id"))]
    if not shown or catalog.manifest()["revision"] != revision:
        return _result("Не удалось подтвердить актуальную карточку. Уточните артикул магазина.", state, "A", "unknown")
    state["candidate_ids"] = [row["offer_id"] for row in shown]
    if len(matches) > 1:
        return _result("Этому коду производителя соответствуют несколько позиций. "
                       "Выберите карточку или укажите артикул магазина.", state, "A", "clarify", shown)
    row = shown[0]
    state["selected_offer_id"] = row["offer_id"]
    if not navigation:
        return _answer_question(question(row["offer_id"]), state, row, catalog=catalog)
    return _result("Нашёл карточку по точному коду производителя.", state, "A", "results", shown)
