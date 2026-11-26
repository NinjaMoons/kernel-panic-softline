"""Select a published sandbox revision as the dataset the agent prices against.

The process baseline stays in dataset_config. Issued quote payloads keep the revision
they were calculated from, so an older document is not rewritten.
"""

import json

from backend.dataset import Dataset
from backend.integrations.catalog_sandbox import SCHEMA, validate_batch
from backend.integrations.contracts import CatalogBatch, utc_now


ACTIVE_SCHEMA = """
CREATE TABLE IF NOT EXISTS catalog_active (
  singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
  revision TEXT NOT NULL,
  previous_revision TEXT,
  activated_at TEXT NOT NULL
);
"""


class CatalogView:
    def __init__(self, baseline: Dataset):
        self.baseline = baseline
        self.overlay: Dataset | None = None
        self.listeners = []

    @property
    def current(self) -> Dataset:
        return self.overlay or self.baseline

    def set_overlay(self, dataset: Dataset | None):
        self.overlay = dataset
        for listener in list(self.listeners):
            listener(self.current)


def dataset_from_batch(batch: CatalogBatch, revision: str, baseline: Dataset) -> Dataset:
    report = validate_batch(batch)
    if any(issue.code == "duplicate_sku" for issue in report.issues):
        raise ValueError("В поставке остались дубликаты SKU.")
    rejected = {issue.sku for issue in report.issues if issue.sku}
    products = {}
    for item in batch.items:
        if item.sku in rejected or item.unit_price_rub is None:
            continue
        products[item.sku] = {
            "sku": item.sku,
            "name": item.name_ru,
            "names": tuple(dict.fromkeys((item.name_ru, item.name_en))),
            "description": item.description,
            "aliases": item.name_en,
            "price": item.unit_price_rub,
            "compatibility": item.os_compatibility,
            "pricing_unit": item.pricing_unit,
        }
    if not products:
        raise ValueError("В ревизии нет позиции с подтверждённой ценой.")
    return Dataset(
        revision=revision,
        products=products,
        articles=list(baseline.articles),
        annual=baseline.annual,
        payers=baseline.payers,
    )


def _ensure(db):
    db.execute(SCHEMA)
    db.execute(ACTIVE_SCHEMA)


def quote_freshness(store, active: Dataset) -> dict:
    with store.transaction() as db:
        db.execute(SCHEMA)
        rows = db.execute(
            """SELECT q.payload FROM sessions s
               JOIN quotes q ON q.session_id = s.id AND q.version = s.quote_version
               WHERE s.quote_version IS NOT NULL"""
        ).fetchall()
    stale = 0
    for row in rows:
        pinned = json.loads(row["payload"]).get("catalog_revision")
        if pinned is not None and pinned != active.revision:
            stale += 1
    return {"current_quotes": len(rows), "stale_current_quotes": stale}


def activate(store, view: CatalogView, revision: str) -> dict:
    with store.transaction(write=True) as db:
        _ensure(db)
        row = db.execute(
            "SELECT revision, status, payload FROM partner_catalog_revisions WHERE revision=?",
            (revision,),
        ).fetchone()
        if row is None:
            raise LookupError(revision)
        if row["status"] not in ("published", "superseded"):
            raise ValueError("Активной можно сделать только опубликованную ревизию.")
        dataset = dataset_from_batch(CatalogBatch.model_validate_json(row["payload"]), row["revision"], view.baseline)
        current = db.execute("SELECT revision, previous_revision FROM catalog_active WHERE singleton=1").fetchone()
        previous = None if current is None or current["revision"] == revision else current["revision"]
        if current is not None and current["revision"] == revision:
            previous = current["previous_revision"]
        else:
            db.execute(
                """INSERT INTO catalog_active (singleton, revision, previous_revision, activated_at)
                   VALUES (1, ?, ?, ?)
                   ON CONFLICT(singleton) DO UPDATE SET
                     revision=excluded.revision,
                     previous_revision=excluded.previous_revision,
                     activated_at=excluded.activated_at""",
                (revision, previous, utc_now().isoformat()),
            )
    view.set_overlay(dataset)
    return {
        "revision": revision,
        "previous_revision": previous,
        "products": len(dataset.products),
        "source": "published",
    }


def clear_active(store, view: CatalogView) -> dict:
    with store.transaction(write=True) as db:
        _ensure(db)
        db.execute("DELETE FROM catalog_active WHERE singleton=1")
    view.set_overlay(None)
    return {"revision": None, "previous_revision": None, "source": "baseline", "products": len(view.baseline.products)}


def rollback(store, view: CatalogView) -> dict:
    with store.transaction() as db:
        _ensure(db)
        row = db.execute("SELECT revision, previous_revision FROM catalog_active WHERE singleton=1").fetchone()
    if row is None:
        raise ValueError("Активная ревизия не выбрана.")
    if row["previous_revision"] is None:
        return clear_active(store, view)
    return activate(store, view, row["previous_revision"])


def authoritative_dataset(db, view: CatalogView) -> Dataset:
    """Price from the catalog row committed in this transaction, not process memory."""
    ready = db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='catalog_active'"
    ).fetchone()
    if ready is None:
        return view.current
    row = db.execute("SELECT revision FROM catalog_active WHERE singleton=1").fetchone()
    if row is None:
        return view.baseline
    stored = db.execute(
        "SELECT payload FROM partner_catalog_revisions WHERE revision=?",
        (row["revision"],),
    ).fetchone()
    if stored is None:
        return view.baseline
    return dataset_from_batch(
        CatalogBatch.model_validate_json(stored["payload"]), row["revision"], view.baseline,
    )


def load_active(store, view: CatalogView):
    if not store.path.exists():
        return
    with store.transaction() as db:
        ready = db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='catalog_active'"
        ).fetchone()
        if ready is None:
            return
        row = db.execute("SELECT revision FROM catalog_active WHERE singleton=1").fetchone()
        if row is None:
            return
        stored = db.execute(
            "SELECT payload FROM partner_catalog_revisions WHERE revision=?",
            (row["revision"],),
        ).fetchone()
    if stored is None:
        return
    dataset = dataset_from_batch(
        CatalogBatch.model_validate_json(stored["payload"]), row["revision"], view.baseline,
    )
    view.set_overlay(dataset)


def describe(store, view: CatalogView) -> dict:
    return {
        "revision": None if view.overlay is None else view.overlay.revision,
        "baseline_revision": view.baseline.revision,
        "source": "baseline" if view.overlay is None else "published",
        **quote_freshness(store, view.current),
    }
