"""Answer a single current public card field locally, before a model would be called."""
import re
import sqlite3
from collections.abc import Mapping

from .agent_evidence import _anchor, _numeric_condition, _observation, _quantity_range
from .consultation import _SELECTED_CARD_REFERENCE, _state
from .journal import _catalog_card_url, _redact
from .license_facts import license_lifecycle
from .memory_layers import _COUNT_VALUE, _FIELDS, _PUBLIC_VALUES, catalog_question_field
from .references import PLATFORM, SKU_REFERENCE
from .scientific import _DURATION_FIELD, _duration_value


def selected_fact_question(message, sku, receipt, revision):
    """Resolve a single field against a card shown in this buyer's latest retained turn."""
    if not receipt or not isinstance(sku, str) or len(message) > 400:
        return None
    sources = receipt.get("sources") or ()
    if not any(s.get("offer_id") == sku and s.get("revision") == revision for s in sources):
        return None
    if catalog_question_field(message, sku):
        return message
    # Keep every other word: qualifications, another SKU, numbers and mixed intents must still fail.
    wording = _SELECTED_CARD_REFERENCE.sub(" ", message.casefold())
    qualified = f"{sku} {wording}"
    return qualified if catalog_question_field(qualified, sku) else None


def _named_field(message):
    if not isinstance(message, str) or not 0 < len(message) <= 400 or _redact(message, 400) != message:
        return None
    folded = message.casefold()
    marked = list(SKU_REFERENCE.finditer(folded))
    if marked:
        terms = [match[1].rstrip(".") for match in marked]
    else:
        terms = [s.rstrip(".:") for s in re.findall(r"(?<![\w.-])[a-z0-9][a-z0-9_.:-]{0,127}(?![\w-])", folded)
                 if any(c.isalpha() for c in s) and (any(c.isdigit() for c in s) or "-" in s)]
    if len(terms) == 1 and (field := catalog_question_field(message, terms[0])):
        return terms[0], field
    return None


def _public_fact(row, field, revision):
    if (not isinstance(row, Mapping) or not isinstance(row.get("attrs") or {}, Mapping) or
            row.get("source_revision") != revision or
            not _catalog_card_url(row.get("url"), row.get("offer_id"))):
        return None
    anchor = _anchor(row, field)
    if not anchor or len(anchor.value) > 120:
        return None
    value, attrs = anchor.value, row.get("attrs") or {}
    pattern = _PUBLIC_VALUES.get(field, _COUNT_VALUE)
    if not pattern.fullmatch(value):
        return None
    if field == "/version":
        other = attrs.get("Версия")
        if other and str(other).strip().casefold() != value.casefold():
            return None
    elif field == "/attrs/Тип лицензии" and license_lifecycle(row).kind == "conflict":
        return None
    elif field == "/attrs/Операционная система":
        declared = {s.split()[0] for s in PLATFORM.findall(value.casefold())}
        title_os = {s.split()[0] for s in PLATFORM.findall(str(row.get("name") or "").casefold())}
        if not declared or (title_os and not title_os.issubset(declared)):
            return None
    elif field in {"/attrs/К-во пользователей", "/attrs/К-во устройств", "/attrs/Срок действия"}:
        key = {"/attrs/К-во пользователей": "seats", "/attrs/К-во устройств": "devices",
               "/attrs/Срок действия": "term_months"}[field]
        if key == "term_months":
            term = _DURATION_FIELD.fullmatch(value.casefold())
            target = _duration_value(term["value"]) if term else None
        else:
            bounds = _quantity_range(value, key)
            target = bounds[1] if bounds else None
        if _numeric_condition(key, target, anchor, _anchor(row, "/name"), row, _anchor(row, "/attrs/Тип лицензии")) != "supported":
            return None
    return anchor


def verified_catalog_fact(catalog, message):
    """Return a fully sourced product answer or None to leave ordinary consultation in charge."""
    named = _named_field(message)
    if not named:
        return None
    code, field = named
    try:
        # The broad exact namespace exposes collisions with vendor codes. A bare vendor
        # alias alone cannot silently select a different internal product ID here.
        revision, rows = catalog.exact_identifier(code)
        if (len(rows) != 1 or not isinstance(rows[0], Mapping) or str(rows[0].get("offer_id", "")).casefold() != code or
                not isinstance(revision, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", revision)):
            return None
        sku = rows[0]["offer_id"]
        anchor = _public_fact(rows[0], field, revision)
        if (not anchor or _public_fact(catalog.get(sku), field, revision) != anchor or
                catalog.manifest()["revision"] != revision):
            return None
    except (OSError, sqlite3.Error, ValueError, TypeError, KeyError):
        return None
    return {"path": "C", "status": "answered", "answer": f"{_FIELDS[field][0]} — {anchor.value}.",
            "offers": [], "state": _state({"candidate_ids": [sku], "selected_offer_id": sku}),
            "sources": [{"offer_id": sku, **_observation(anchor)["source"], "value": anchor.value}]}
