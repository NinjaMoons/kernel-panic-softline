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
    r"друг(?:ую|ая|ое|ой|ого|ие)|"
    r"карточк[ауи]|позици[юяи]|товар|продукт|по|с|у|меня|есть|это|в|каталоге)\b|[\s,.!?;:—–-])*", re.I
)


def _carried(state):
    """Keep buyer constraints and drop the previous card, its shortlist and comparison."""
    from .consultation import _state

    carried = _state(state)
    carried["candidate_ids"] = []
    carried["selected_offer_id"] = None
    carried.pop("compared_offers", None)
    return carried


def _buyer_needs(carried):
    from .catalog_agent import requirements

    prior = {}
    if carried.get("license_kind") in {"new", "renewal"}:
        prior["license_kind"] = carried["license_kind"]
    return requirements(carried.get("requirements") or "", {"agent_requirements": prior} if prior else None)


def _recheck_selected(catalog, result, carried):
    """Fit only the new row. A missing field stays unknown and cannot become a quote."""
    needs = _buyer_needs(carried)
    result.pop("quote_calculation", None)
    result.pop("quote_draft", None)
    if not needs:
        return result
    from .agent_evidence import assess_rules_selection

    assess_rules_selection(catalog, result, needs)
    if (result.get("assessment") or {}).get("verdict") != "supported":
        result["status"] = "unknown"
        result.pop("quote_calculation", None)
        result.pop("quote_draft", None)
    return result


def lookup(catalog, message, state=None):
    from .consultation import MAX_CANDIDATES, _answer_question, _result

    labels = list(_LABEL.finditer(message))
    if not labels or not hasattr(catalog, "exact_identifier"):
        return None
    carried = _carried(state)
    if len(labels) != 1:
        return _result("Укажите один код производителя или выберите один артикул магазина.", carried, "A", "clarify")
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
                       "Проверьте написание кода или укажите артикул магазина.", carried, "A", "unknown")
    shown = [row for row in matches[:MAX_CANDIDATES] if row.get("source_revision") == revision
             and _catalog_card_url(row.get("url"), row.get("offer_id"))]
    if not shown or catalog.manifest()["revision"] != revision:
        return _result("Не удалось подтвердить актуальную карточку. Уточните артикул магазина.", carried, "A", "unknown")
    carried["candidate_ids"] = [row["offer_id"] for row in shown]
    if len(matches) > 1:
        return _result("Этому коду производителя соответствуют несколько позиций. "
                       "Выберите карточку или укажите артикул магазина.", carried, "A", "clarify", shown)
    row = shown[0]
    carried["selected_offer_id"] = row["offer_id"]
    if not navigation:
        return _answer_question(question(row["offer_id"]), carried, row, catalog=catalog)
    found = _result("Нашёл карточку по точному коду производителя.", carried, "A", "results", shown)
    return _recheck_selected(catalog, found, carried)
