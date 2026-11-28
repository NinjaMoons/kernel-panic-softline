"""Hand one definitive missing catalog code to the existing manager ladder.

Rules consultation answers an absent exact code with another clarification and
does not open a manager case. This fail-safe applies only when the current
snapshot's ``exact_identifier`` read is empty for both the literal code and its
normalized key. A product name, a second code, an uncertain question, a
malformed token, or a normalized twin keeps the original answer. The function
does not search names or substrings, and it does not invent a product, a stock
figure, or a price.

The shared router is intentionally not modified. In ``backend/softline/api.py``,
inside ``build_turn``, on the rules branch (the ``else`` after a knowledge miss),
immediately after the ``describe_selected_quote(...)`` call and before
``if agent is not None``, call::

    from .missing_sku_handoff import missing_sku_handoff
    if mode == "catalog_rules" and not planning.get("model_applied"):
        missing_sku_handoff(
            measured, body.message, result,
            manager_available=journal is not None and quote_enabled,
        )

``measured`` is the ``TimedCatalog`` already opened for that turn.
``manager_available`` is the protected journal together with the manager screen
(``IK5_SOFTLINE_JOURNAL=1`` and ``IK5_SOFTLINE_QUOTE=1``, the same pair that
sets ``features.manager_inbox``). The function only sets ``escalate`` on the
result. ``consultation`` already stores one owner-scoped ``manager_request``,
and a repeated ``request_id`` returns that same event.
"""

import re
import sqlite3

from .consultation import _clean, _named_spans, _short, _unclear_item, requires_exact_item
from .references import SKU_REFERENCE


_UNCERTAIN = re.compile(
    r"\b(?:не\s+уверен\w*|не\s+знаю|может(?:\s+быть)?|примерно|около|"
    r"какой-нибудь|какая-нибудь|какое-нибудь|что-нибудь|что-то\s+похож\w*|"
    r"некий|некая|некое|любой|любая|любое|подскаж\w*|посовету\w*|наверн\w*|вроде)\b"
)
_CHOICE = re.compile(r"\b(?:или|либо)\b")
_QUOTED_NAME = re.compile(r"[«\"][^«»\"]{2,80}[»\"]")
_CODE_SHAPE = re.compile(r"[\w./+-]{2,128}\Z")
_SEPARATOR = re.compile(r"\w[-_./]\w")


def missing_sku_handoff(catalog, message, result, *, manager_available=False):
    """Return ``result`` unchanged, or the same object marked for one manager handoff."""
    if not isinstance(result, dict) or not isinstance(message, str):
        return result
    if result.get("path") != "A" or result.get("status") != "clarify" or result.get("escalate"):
        return result
    if result.get("offers") or result.get("sources"):
        return result
    if any(result.get(key) for key in ("quote_calculation", "quote_draft", "assessment")):
        return result
    code = _definitive_code(message)
    if code is None or manager_available is not True or not _authoritative_miss(catalog, code):
        return result
    state = result.get("state")
    if not isinstance(state, dict):
        state = {}
        result["state"] = state
    state["candidate_ids"] = []
    state["selected_offer_id"] = None
    state["clarification"] = ""
    state["path"] = "A"
    result.pop("actions", None)
    result.update(
        path="A",
        status="unknown",
        escalate=True,
        offers=[],
        sources=[],
        answer=(
            f"Код {code} в текущем каталоге не найден. "
            "Подходящую карточку по этому коду не подтверждаю. "
            "Передаю этот запрос менеджеру. Ответ появится в этом диалоге."
        ),
    )
    return result


def _definitive_code(message):
    """One explicit catalog code, not a name, a guess, or a broken token."""
    text = _clean(_short(message, 2400))
    if not text or not requires_exact_item(text) or _unclear_item(text):
        return None
    if _UNCERTAIN.search(text) or _CHOICE.search(text):
        return None
    matches = list(SKU_REFERENCE.finditer(text))
    if len(matches) != 1:
        return None
    code = matches[0].group(1).rstrip(".")
    if not _CODE_SHAPE.fullmatch(code) or not (re.search(r"\d", code) or _SEPARATOR.search(code)):
        return None
    outside = (text[:matches[0].start()] + " " + text[matches[0].end():]).strip()
    names, rejected = _named_spans(outside)
    if names or rejected or _QUOTED_NAME.search(outside):
        return None
    return code


def _authoritative_miss(catalog, code):
    """True only when this snapshot has neither the literal code nor its normalized key."""
    if catalog is None or not hasattr(catalog, "exact_identifier") or not hasattr(catalog, "manifest"):
        return False
    try:
        current = catalog.manifest()["revision"]
        literal_revision, literal = catalog.exact_identifier(code, literal_limit=2)
        if literal_revision != current or literal:
            return False
        normalized_revision, normalized = catalog.exact_identifier(code)
        if normalized_revision != current or normalized:
            return False
        return catalog.manifest()["revision"] == current
    except (AttributeError, KeyError, sqlite3.Error, TypeError, ValueError):
        return False
