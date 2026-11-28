"""Published catalog confirmations whose live card no longer matches.

The standing comes from reviewed memory. A new snapshot id alone does not
list a confirmation when the same field value is still on the card. Customer
questions are not selected.
"""

import sqlite3

from fastapi import Depends, HTTPException, Response

from backend.knowledge_intel.adapters import Revision
from backend.knowledge_intel.registry import stage_view

from .enrichment_sources import build_anchor
from .enrichment_contract import content_digest
from .journal import _catalog_card_url, _redact
from .memory_layers import _COUNT_VALUE, _FIELDS, _PUBLIC_VALUES
from .verified_catalog_fact import _public_fact


_REASONS = ("unavailable", "changed")
_PUBLIC = ("sku", "field", "field_label", "catalog_revision", "status", "disagreement")
_PUBLISHED = """
    FROM intel_sources s JOIN softline_feedback_origins o USING (revision)
    WHERE s.kind='kb' AND s.status='published' AND s.source_id LIKE 'sl-field-%'
"""


def mount_review_source_queue(app, knowledge, access):
    """Attach the manager queue. Opening it does not publish or revoke."""

    @app.get(
        "/api/softline/knowledge/manager/review-queue",
        dependencies=[Depends(access.require_manager)],
    )
    def review_queue(response: Response):
        response.headers["Cache-Control"] = "no-store"
        return queue(knowledge)

    @app.get(
        "/api/softline/knowledge/manager/review-queue/{revision}",
        dependencies=[Depends(access.require_manager)],
    )
    def review_card(revision: Revision, response: Response):
        response.headers["Cache-Control"] = "no-store"
        memory = getattr(knowledge, "reviewed_memory", None)
        if memory is not None:
            with knowledge.store.transaction() as db:
                row = db.execute("""
                    SELECT s.*, o.source_url, o.cluster_id, o.offer_id, o.catalog_revision AS origin_catalog_revision
                """ + _PUBLISHED + " AND s.revision=?", (revision,)).fetchone()
                if row is not None and (fact := _needs_review(memory, row)) is not None:
                    detail = {**stage_view(db, row, knowledge.store.dataset), "catalog_fact": fact,
                              "source_url": row["source_url"]}
                    comparison = _comparison(memory, row)
                    if comparison:
                        detail["source_comparison"] = comparison
                    return detail
        raise HTTPException(404, "Карточки больше нет в очереди проверки.", headers={"Cache-Control": "no-store"})

    return review_queue


def _comparison(memory, origin):
    """Show the exact reviewed scalar and its verifiable replacement on the same card."""
    retained = memory._candidates(origin["cluster_id"])
    if not retained:
        return None
    source = retained[0]["source"]
    sku, field, before = source["offer_id"], source["locator"], source["value"]
    if (field not in _FIELDS or sku != origin["offer_id"] or source["url"] != origin["source_url"]
            or source["revision"] != origin["origin_catalog_revision"] or not _catalog_card_url(source["url"], sku)
            or not isinstance(before, str) or len(before) > 120 or _redact(before, 120) != before
            or not _PUBLIC_VALUES.get(field, _COUNT_VALUE).fullmatch(before)
            or source["content_sha256"] != content_digest(before)):
        return None
    result = {"reviewed": {"value": before, "revision": source["revision"]}, "current": None}
    try:
        catalog = memory.catalog()
        current = catalog.get(sku)
        if current and current.get("url") == source["url"]:
            revision = catalog.manifest()["revision"]
            anchor = _public_fact(current, field, revision)
            if anchor and _redact(anchor.value, 120) == anchor.value:
                result["current"] = {"value": anchor.value, "revision": revision}
    except (sqlite3.Error, OSError, TypeError, ValueError, KeyError):
        pass
    return result


def queue(knowledge) -> dict:
    memory = getattr(knowledge, "reviewed_memory", None)
    if memory is None:
        return {"records": [], "total": 0}
    with knowledge.store.transaction() as db:
        rows = db.execute("""
            SELECT s.revision, o.cluster_id, o.offer_id, o.catalog_revision AS origin_catalog_revision
        """ + _PUBLISHED + " ORDER BY s.source_id, s.revision").fetchall()
    records = []
    for row in rows:
        fact = _needs_review(memory, row)
        if fact is None:
            continue
        records.append({
            "revision": row["revision"],
            **{key: fact[key] for key in _PUBLIC},
        })
    records.sort(key=lambda item: (
        _REASONS.index(item["status"]), item["sku"], item["field"], item["catalog_revision"], item["revision"],
    ))
    return {"records": records, "total": len(records)}


def _needs_review(memory, row):
    fact = memory.fact_for_stored(row["cluster_id"], row["offer_id"], row["origin_catalog_revision"])
    if not fact or fact.get("status") not in _REASONS:
        return None
    if fact["status"] == "changed" and _same_card(memory, row["cluster_id"]):
        return None
    return fact


def _same_card(memory, cluster_id) -> bool:
    """True when the retained field is still the live card, apart from the snapshot id."""
    if not cluster_id:
        return False
    found = memory._candidates(cluster_id)
    if not found:
        return False
    source = found[0]["source"]
    try:
        row = memory.catalog().get(source["offer_id"])
    except (sqlite3.Error, OSError, TypeError, ValueError, KeyError):
        return False
    if not isinstance(row, dict) or row.get("url") != source.get("url"):
        return False
    if not _catalog_card_url(row.get("url"), row.get("offer_id")):
        return False
    anchor = build_anchor(row, source["locator"])
    return bool(
        anchor and anchor.value == source.get("value")
        and anchor.evidence.content_sha256 == source.get("content_sha256")
    )
