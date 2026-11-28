"""Explicit manufacturer part numbers resolve in their own catalog namespace."""
import re
import sqlite3

from backend.intent import fold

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


def _reference(message, label):
    token = _CODE.match(message, label.end())
    if not token:
        return None
    code = (token["russian"] or token["quoted"] or token["plain"]).strip()
    if token["plain"]:
        code = code.rstrip(".")
    if code and any(c.isalnum() for c in code):
        return code, message[:label.start()], message[token.end():]
    return None


def _shop_sku_prompt():
    from .consultation import _result, _state
    return _result("Укажите точный артикул магазина и условия, которые нужно проверить.",
                   _state(None), "A", "clarify")


def fit_choice_turn(catalog, message, state, *, selected_offer_id=None):
    """Offer a small, complete group before checking any member for suitability."""
    from .agent_evidence import _FIT_ASK, _FIT_DOMAIN, _FitScope, _fit_scope
    from .consultation import MAX_CANDIDATES, _result, _state

    if selected_offer_id or not hasattr(catalog, "exact_identifier") or not _LABEL.search(message):
        return None
    labels = list(_LABEL.finditer(message))
    parts = _reference(message, labels[0]) if len(labels) == 1 else None
    if not parts:
        return None
    code, before, after = parts
    rest = fold(before + " " + after)
    if not _FIT_ASK.search(rest) or not _FIT_DOMAIN.search(rest):
        return None
    revision, rows = catalog.exact_identifier(code, "vendor_code", literal_limit=MAX_CANDIDATES + 1)
    if len(rows) == 1:
        return None
    if not 2 <= len(rows) <= MAX_CANDIDATES or not all(
        row.get("source_revision") == revision and row.get("url")
        and _catalog_card_url(row["url"], row.get("offer_id")) == row["url"]
        for row in rows
    ):
        return _shop_sku_prompt()
    first = rows[0]["offer_id"]
    parsed = _fit_scope(catalog, fold(before + "артикул " + first + after), store_id_only=True)
    if not isinstance(parsed, _FitScope) or parsed.row["offer_id"] != first:
        return None
    if catalog.manifest()["revision"] != revision:
        return _shop_sku_prompt()
    ids = [r["offer_id"] for r in rows]
    scope = _state({"requirements": message, "candidate_ids": ids, "clarification": "manufacturer_fit"})
    return _result("У этого кода производителя несколько позиций. Выберите артикул магазина, "
                   "и я проверю выбранную карточку по вашим условиям.", scope, "A", "clarify", rows)


_PICK_SKU = re.compile(r"(?:выбираю\s+)?(?:магазинный\s+)?(?:артикул(?:\s+магазина)?\s+)?([\w./+-]{1,128}?)[.!]?", re.I)
_PICK_WORDS = re.compile(
    r"(?:(?:пожалуйста|да|выбираю|беру|выбрал[аи]?|проверь(?:те)?|проверить|оцените|подойд[её]т|подходит|"
    r"совместим[аы]?|соответству\w*|соответстви\w*|ли|мне|нам|мой|моя|нашим|этот|эт[ауио]?|из|этих|выбранн\w*|услови\w*|"
    r"требовани\w*|вариант\w*|позици\w*|карточк\w*|по)\b|[\s:,.!?—–-])+", re.I)


def owner_fit_choice(catalog, journal, owner_session, state, message, selected, expected_event):
    """Return a verified response or a trusted state for an unrelated follow-up on the chosen card."""
    from .agent_evidence import exact_fit_answer
    from .consultation import _state

    marked = isinstance(state, dict) and state.get("clarification") == "manufacturer_fit"
    typed = _PICK_SKU.fullmatch(message.strip())
    if selected is None:
        if not marked or not typed or typed[1] not in state.get("candidate_ids", []):
            return None, state
        selected = typed[1]
    try:
        events = journal.events(*owner_session, limit=1) if journal and owner_session else []
    except sqlite3.Error:
        events = []
    event = events[0] if events else None
    if not event or event["status"] != "clarify" or len(event["offer_ids"]) < 2 or not _LABEL.search(event["question"]):
        return (_shop_sku_prompt(), _state(None)) if marked else (None, state)
    if expected_event and event["event_id"] != str(expected_event):
        return _shop_sku_prompt(), _state(None)
    original = event["question"]
    offered = fit_choice_turn(catalog, original, None)
    if offered is None and not marked:
        return None, state
    if (not offered or selected not in offered["state"]["candidate_ids"]
            or offered["state"]["candidate_ids"] != event["offer_ids"] or offered["sources"] != event["sources"]):
        return _shop_sku_prompt(), _state(None)
    basis = offered["state"]
    if not (_PICK_WORDS.fullmatch(message.strip()) or typed and typed[1] == selected):
        # Other questions use the ordinary card route with the owner's actual state.
        return None, basis
    _, before, after = _reference(original, _LABEL.search(original))
    explicit = before + "артикул " + selected + after
    answer = exact_fit_answer(catalog, fold(explicit), store_id_only=True)
    assessment = (answer or {}).get("assessment") or {}
    if assessment.get("ref") != "catalog:" + selected or assessment.get("revision") != offered["sources"][0]["revision"]:
        return _shop_sku_prompt(), _state(None)
    accepted = assessment["verdict"] == "supported"
    basis.update(clarification="", candidate_ids=[selected] if accepted else [], selected_offer_id=selected if accepted else None)
    return {**answer, "state": basis, "path": "A"}, basis


def lookup(catalog, message, state=None):
    from .consultation import MAX_CANDIDATES, _answer_question, _result

    labels = list(_LABEL.finditer(message))
    if not labels or not hasattr(catalog, "exact_identifier"):
        return None
    carried = _carried(state)
    if len(labels) != 1:
        return _result("Укажите один код производителя или выберите один артикул магазина.", carried, "A", "clarify")
    label = labels[0]
    parts = _reference(message, label)
    if not parts:
        return None
    code, before, after = parts
    remaining = before + " " + after
    navigation = _NAVIGATION.fullmatch(remaining) is not None
    # The fact classifier expects an alphanumeric store ID. Substitute only the
    # identifier span; constraints, another SKU or other intents stay in the wording.
    def question(sku):
        return before + "артикул " + sku + after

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
