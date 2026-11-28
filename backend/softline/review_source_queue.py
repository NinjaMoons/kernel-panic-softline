"""Published catalog confirmations whose live card no longer matches.

The standing comes from reviewed memory. A new snapshot id alone does not
list a confirmation when the same field value is still on the card. Customer
questions are not selected.
"""

import sqlite3

from fastapi import Depends, Response

from .enrichment_sources import build_anchor
from .journal import _catalog_card_url


_REASONS = ("unavailable", "changed")
_PUBLIC = ("sku", "field", "field_label", "catalog_revision", "status", "disagreement")


def mount_review_source_queue(app, knowledge, access):
    """Attach the manager queue. Opening it does not publish or revoke."""

    @app.get(
        "/api/softline/knowledge/manager/review-queue",
        dependencies=[Depends(access.require_manager)],
    )
    def review_queue(response: Response):
        response.headers["Cache-Control"] = "no-store"
        return queue(knowledge)

    return review_queue


def queue(knowledge) -> dict:
    memory = getattr(knowledge, "reviewed_memory", None)
    if memory is None:
        return {"records": [], "total": 0}
    with knowledge.store.transaction() as db:
        rows = db.execute("""
            SELECT s.revision, o.cluster_id, o.offer_id, o.catalog_revision AS origin_catalog_revision
            FROM intel_sources s
            JOIN softline_feedback_origins o USING (revision)
            WHERE s.kind='kb' AND s.status='published' AND s.source_id LIKE 'sl-field-%'
            ORDER BY s.source_id, s.revision
        """).fetchall()
    records = []
    for row in rows:
        fact = memory.fact_for_stored(row["cluster_id"], row["offer_id"], row["origin_catalog_revision"])
        if not fact or fact.get("status") not in _REASONS:
            continue
        if fact["status"] == "changed" and _same_card(memory, row["cluster_id"]):
            continue
        records.append({
            "revision": row["revision"],
            **{key: fact[key] for key in _PUBLIC},
        })
    records.sort(key=lambda item: (
        _REASONS.index(item["status"]), item["sku"], item["field"], item["catalog_revision"], item["revision"],
    ))
    return {"records": records, "total": len(records)}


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
