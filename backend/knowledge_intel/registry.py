from datetime import datetime, timezone
from decimal import Decimal
import json

from backend.dataset import Dataset
from backend.grounding import COMMERCIAL_CLAIM, UNTRUSTED, conflict
from backend.intent import fold
from backend.store import now, rows

from .adapters import CatalogRecord, KnowledgeRecord, SourceRevision


SCHEMA = """
CREATE TABLE IF NOT EXISTS intel_sources (
    kind TEXT NOT NULL,
    source_id TEXT NOT NULL,
    revision TEXT NOT NULL,
    payload TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('draft','published','rejected','superseded')),
    last_seen TEXT NOT NULL,
    PRIMARY KEY (kind,source_id,revision)
);
CREATE UNIQUE INDEX IF NOT EXISTS intel_one_published
    ON intel_sources(kind,source_id) WHERE status='published';
CREATE TABLE IF NOT EXISTS intel_reviews (
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL,
    source_id TEXT NOT NULL,
    revision TEXT NOT NULL,
    decision TEXT NOT NULL,
    at TEXT NOT NULL
)
"""


class StaleReview(ValueError):
    pass


def initialize(db):
    for statement in SCHEMA.split(";"):
        if statement.strip():
            db.execute(statement)


def store_import(db, sources: list[SourceRevision]) -> list[dict]:
    output = []
    for source in sources:
        result = db.execute("""
        INSERT INTO intel_sources VALUES (?,?,?,?,'draft',?)
        ON CONFLICT(kind,source_id,revision) DO UPDATE SET last_seen=excluded.last_seen
        RETURNING kind,source_id,revision,status,last_seen
        """, (source.kind, source.source_id, source.revision, source.model_dump_json(), now()))
        output.append(dict(result.fetchone()))
    return output


def base_exists(kind: str, source_id: str, dataset: Dataset) -> bool:
    if kind == "catalog":
        return source_id in dataset.products
    return any(article.get("id") == source_id for article in dataset.articles)


def active_revision(db, kind: str, source_id: str, dataset: Dataset) -> str | None:
    hit = db.execute(
        "SELECT revision FROM intel_sources WHERE kind=? AND source_id=? AND status='published'",
        (kind, source_id),
    ).fetchone()
    if hit:
        return hit["revision"]
    return dataset.revision if base_exists(kind, source_id, dataset) else None


def active_knowledge(db) -> dict[str, dict]:
    result = {}
    for row in rows(db, "SELECT payload FROM intel_sources WHERE kind='kb' AND status='published' ORDER BY source_id"):
        source = SourceRevision.model_validate_json(row["payload"])
        record = source.record
        assert isinstance(record, KnowledgeRecord)
        result[source.source_id] = {
            "id": f"{source.source_id}@{source.revision[:16]}",
            "title": record.title, "body": record.body, "revision": source.revision,
        }
    return result


def quote_impact(db, sku: str, catalog: Dataset) -> list[dict]:
    current = rows(db, """
        SELECT q.session_id,q.version,q.payload
        FROM quotes q JOIN sessions s ON s.id=q.session_id AND s.quote_version=q.version
        ORDER BY q.session_id
    """)
    matches = []
    for row in current:
        quote = json.loads(row["payload"])
        items = quote.get("items") or ([{"sku": quote["sku"]}] if quote.get("sku") else [])
        if any(item.get("sku") == sku for item in items):
            matches.append({"session_id": row["session_id"], "document_version": row["version"],
                            "pinned_catalog_revision": catalog.revision})
    return matches


def price_delta(db, record: CatalogRecord, dataset: Dataset):
    pinned = dataset.products.get(record.sku, {})
    previous = pinned.get("price")
    if previous == record.unit_price and pinned:
        return None
    return {
        "sku": record.sku,
        "pinned_unit_price_rub": str(previous) if previous is not None else None,
        "proposed_unit_price_rub": str(record.unit_price) if record.unit_price is not None else None,
        "change_rub": str(record.unit_price - previous) if previous is not None and record.unit_price is not None else None,
        "active_documents_for_review": quote_impact(db, record.sku, dataset),
        "configured_catalog_revision": dataset.revision,
    }


def knowledge_conflicts(db, source: SourceRevision, dataset: Dataset) -> list[str]:
    record = source.record
    assert isinstance(record, KnowledgeRecord)
    data = {"title": record.title, "body": record.body}
    overlays = active_knowledge(db)
    others = {key: article for key, article in overlays.items() if key != source.source_id}
    for article in dataset.articles:
        key = article.get("id")
        if key and key != source.source_id and key not in overlays:
            others[key] = article
    for article in rows(db, "SELECT id,title,body FROM kb_drafts WHERE status='published' ORDER BY id"):
        others[f"published:{article['id']}"] = article
    return [others[key].get("id") or key for key in sorted(others) if conflict(data, others[key])]


def publish_blockers(db, source: SourceRevision, dataset: Dataset) -> list[dict]:
    record = source.record
    issues = []
    if record.effective_from is not None and record.effective_from > datetime.now(timezone.utc).date():
        issues.append({"code": "future_effective_date", "sources": [source.source_id]})
    if isinstance(record, CatalogRecord):
        if record.unit_price is None:
            issues.append({"code": "price_unconfirmed", "sources": [source.source_id]})
    else:
        folded = fold(record.title + " " + record.body)
        if UNTRUSTED.search(folded) or COMMERCIAL_CLAIM.search(folded):
            issues.append({"code": "untrusted_instruction", "sources": [source.source_id]})
        if conflicted := knowledge_conflicts(db, source, dataset):
            issues.append({"code": "contradictory_sources", "sources": conflicted})
    return issues


def stage_view(db, row, dataset: Dataset) -> dict:
    source = SourceRevision.model_validate_json(row["payload"])
    result = {
        **source.model_dump(mode="json"), "status": row["status"], "last_seen": row["last_seen"],
        "expected_active_revision": active_revision(db, source.kind, source.source_id, dataset),
        "blockers": publish_blockers(db, source, dataset) if row["status"] == "draft" else [],
    }
    if isinstance(source.record, CatalogRecord):
        result["delta"] = price_delta(db, source.record, dataset)
    return result


def review(
    db, *, kind, source_id, revision, expected_active_revision, decision, dataset: Dataset,
) -> dict | None:
    row = db.execute(
        "SELECT * FROM intel_sources WHERE kind=? AND source_id=? AND revision=?", (kind, source_id, revision),
    ).fetchone()
    if row is None:
        return None
    if row["status"] == {"publish": "published", "reject": "rejected"}[decision]:
        return stage_view(db, row, dataset)
    if row["status"] != "draft" or active_revision(db, kind, source_id, dataset) != expected_active_revision:
        raise StaleReview("Версия источника изменилась. Обновите очередь проверки.")
    source = SourceRevision.model_validate_json(row["payload"])
    if decision == "publish":
        if blockers := publish_blockers(db, source, dataset):
            reasons = ", ".join(item["code"] for item in blockers)
            raise StaleReview(f"Публикация требует проверки источника ({reasons}).")
        db.execute("""
            UPDATE intel_sources SET status='superseded'
            WHERE kind=? AND source_id=? AND status='published'
        """, (kind, source_id))
    status = "published" if decision == "publish" else "rejected"
    new_row = db.execute("""
        UPDATE intel_sources SET status=?
        WHERE kind=? AND source_id=? AND revision=? RETURNING *
    """, (status, kind, source_id, revision)).fetchone()
    db.execute("""
        INSERT INTO intel_reviews (kind,source_id,revision,decision,at) VALUES (?,?,?,?,?)
    """, (kind, source_id, revision, decision, now()))
    return stage_view(db, new_row, dataset)


def revoke_knowledge(db, source_id: str, revision: str) -> None:
    """Remove only the reviewed active revision and keep the audit trail."""
    revoked = db.execute("""
        UPDATE intel_sources SET status='superseded'
        WHERE kind='kb' AND source_id=? AND revision=? AND status='published'
    """, (source_id, revision)).rowcount
    if not revoked:
        already = db.execute("""
            SELECT 1 FROM intel_reviews
            WHERE kind='kb' AND source_id=? AND revision=? AND decision='revoke'
        """, (source_id, revision)).fetchone()
        if already is None:
            raise StaleReview("Активная версия знания изменилась.")
        return
    db.execute("""
        INSERT INTO intel_reviews(kind,source_id,revision,decision,at)
        VALUES ('kb',?,?,'revoke',?)
    """, (source_id, revision, now()))
