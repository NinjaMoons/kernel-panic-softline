"""Carry the buyer's retained consultation requirements into a catalog quote."""

from dataclasses import dataclass

from fastapi import HTTPException

from .agent_evidence import EvidenceTools, PUBLIC_CATALOG_FIELDS


_FIELDS = {
    "platform": "Операционная система",
    "seats": "Число пользователей",
    "devices": "Число устройств",
    "term_months": "Срок в месяцах",
    "license_kind": "Тип лицензии",
}
_LICENSE = {"new": "первичная", "renewal": "продление"}


@dataclass
class QuoteFitContext:
    requirements: dict
    offered_ids: set[str]


def retained_requirements(journal, owner, session_id):
    """Only completed buyer turns in the requested owner's retained session are evidence."""
    from .catalog_agent import requirements

    events = journal.events(owner, session_id, limit=100) if journal is not None else []
    if not events:
        raise HTTPException(404, "Консультация недоступна.")
    needs = {}
    offered = set()
    for event in reversed(events):
        if event["outcome"] in {"manager_reply", "error"}:
            continue
        needs = requirements(event["question"], {"agent_requirements": needs})
        offered.update(event.get("offer_ids", []))
        offered.update(source["offer_id"] for source in event.get("sources", []) if source.get("offer_id"))
    return QuoteFitContext(needs, offered)


def append_fit(catalog, revision, line, context):
    """Recheck the current SKU with the same verifier as a consultation; leave pricing untouched."""
    if context is None or line["offer_id"] not in context.offered_ids:
        line["fit_status"] = "not_assessed"
        return
    needs = {key: value for key, value in context.requirements.items() if key in _FIELDS and value is not None}
    if not needs:
        line["fit_status"] = "not_assessed"
        return
    sku = line["offer_id"]
    tools = EvidenceTools(catalog, revision=revision, allowed_fields=PUBLIC_CATALOG_FIELDS,
                          requirements=needs, allowed_offer_ids={sku})
    ref = "catalog:" + sku
    if (tools.search("offer_id:" + sku, True)["status"] != "exact_found"
            or tools.read(ref, "/name")["status"] != "verified"):
        line["notices"].append("Пригодность для условий консультации не подтверждена текущей карточкой.")
        return
    checked = tools.check(ref)
    if checked.get("status") != "checked":
        line["fit_status"] = "not_assessed"
        return
    sources = {s["locator"]: s for s in tools.condition_sources(ref, checked)}
    for item in checked["conditions"]:
        key = item["key"]
        if key not in needs or item["status"] == "supported":
            continue
        source = sources.get(item.get("field"))
        if item["status"] == "contradicted" and source and source["revision"] == revision:
            requested = _LICENSE.get(needs[key], needs[key])
            line["notices"].append(f"{_FIELDS[key]} — требуется {requested}. В карточке указано «{source['value']}». "
                                   "Условие не выполняется.")
            line.setdefault("fit_warnings", []).append({"key": key, "status": "contradicted", "source": source})
        else:
            line["notices"].append(f"{_FIELDS[key]} — соответствие условию не подтверждено карточкой.")
