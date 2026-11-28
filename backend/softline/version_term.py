"""Explain a duration written in a catalog version field without inferring license rights."""
import re
from collections.abc import Mapping

from .journal import _catalog_card_url, _redact
from .memory_layers import catalog_question_field


_DURATION = re.compile(
    r"(?<![\w.,/+-])([1-9]\d{0,3})\s+(?:год(?:а)?|лет|месяц(?:а|ев)?|день|дня|дней|years?|months?|days?)\b",
    re.I,
)
_UNCERTAIN = re.compile(
    r"[?₽€$¥]|\b(?:руб\w*|евро|доллар\w*|rur|rub|usd|eur|цен\w*|стоимост\w*|price|"
    r"не|от|до|около|примерно|менее|более|больше|меньше|минимум|максимум|свыше|или|либо|бессрочн\w*|or|up\s+to|perpetual|"
    r"(?:релиз|выпуск|версия|release|version)\s+(?:[ivxlcdm]+|перв\w*|втор\w*|трет\w*))\b",
    re.I,
)


def version_term_note(row, value, question):
    """Only describe the sole numeral in the actual field of one explicitly identified offer."""
    if not isinstance(value, str) or len(value) > 120 or len(re.findall(r"\d+", value)) != 1:
        return None
    duration = _DURATION.search(value)
    if not duration or _UNCERTAIN.search(value) or _redact(value, 121) != value:
        return None
    attrs = row.get("attrs")
    if (value != row.get("version") or not isinstance(attrs, Mapping) or attrs.get("Версия") != value
            or not _catalog_card_url(row.get("url"), row.get("offer_id"))
            or catalog_question_field(question, row.get("offer_id")) != "/version"):
        return None
    return f"«{duration[0]}» здесь обозначает срок. Отдельный номер выпуска программы в этом поле не указан."


def explain_rules_version(catalog, message, result):
    if (result.get("path"), result.get("status")) != ("C", "answered") or len(result.get("offers") or []) != 1:
        return
    offer = result["offers"][0]
    value = offer.get("version")
    if not value or value not in result["answer"] or not version_term_note(offer, value, message):
        return
    active = catalog.get(offer["offer_id"])
    if not active or not (note := version_term_note(active, value, message)):
        return
    from .agent_evidence import _anchor, _observation
    anchor = _anchor(active, "/version")
    manifest = getattr(catalog, "manifest", None)
    if not anchor or not callable(manifest) or anchor.evidence.revision != manifest().get("revision"):
        return
    for source in result["sources"]:
        if (source.get("locator") in {None, "/version"}
                and source.get("offer_id") == active["offer_id"] and source.get("url") == anchor.evidence.url
                and source.get("revision") == anchor.evidence.revision):
            source.update(_observation(anchor)["source"], value=value)
            result["answer"] += " " + note
            return
