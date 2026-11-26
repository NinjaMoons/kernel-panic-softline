"""Local catalog import sandbox: validate → preview → publish a new dataset revision."""

import csv
from decimal import Decimal, InvalidOperation
from hashlib import sha256
from io import StringIO
import json
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request

from backend.integrations.contracts import (
    CatalogBatch, CatalogRow, PreviewReport, Provenance, ValidationIssue, utc_now,
)


SCHEMA = """
CREATE TABLE IF NOT EXISTS partner_catalog_revisions (
  revision TEXT PRIMARY KEY,
  source_id TEXT NOT NULL,
  publisher TEXT NOT NULL,
  trust TEXT NOT NULL,
  status TEXT NOT NULL,
  payload TEXT NOT NULL,
  report TEXT NOT NULL,
  created_at TEXT NOT NULL
);
"""


def validate_batch(batch: CatalogBatch) -> PreviewReport:
    issues: list[ValidationIssue] = []
    seen = set()
    accepted = 0
    for item in batch.items:
        if item.sku in seen:
            issues.append(ValidationIssue(code="duplicate_sku", sku=item.sku, detail="SKU повторяется в поставке."))
            continue
        seen.add(item.sku)
        if item.unit_price_rub is None:
            issues.append(ValidationIssue(
                code="price_missing", sku=item.sku,
                detail="Цена отсутствует. Агент не должен выдавать эту сумму клиенту.",
            ))
            continue
        if item.currency != "RUB":
            issues.append(ValidationIssue(code="currency", sku=item.sku, detail="Поддерживается только RUB."))
            continue
        accepted += 1
    digest = sha256(json.dumps(
        [item.model_dump(mode="json") for item in batch.items], ensure_ascii=False, sort_keys=True,
    ).encode()).hexdigest()[:16]
    return PreviewReport(
        accepted=accepted,
        rejected=len(batch.items) - accepted,
        issues=issues,
        next_revision=f"{batch.provenance.source_id}:{digest}",
        previous_revision=None,
    )


def rows_from_csv(text: str) -> list[CatalogRow]:
    reader = csv.DictReader(StringIO(text))
    items = []
    for raw in reader:
        raw_price = (raw.get("unit_price_rub") or raw.get("unit_price_rub_final_demo") or "").strip()
        price = None
        if raw_price:
            try:
                price = Decimal(raw_price)
            except (InvalidOperation, ArithmeticError):
                price = None
        items.append(CatalogRow(
            sku=raw["sku"],
            name_ru=raw.get("name_ru") or raw["sku"],
            name_en=raw.get("name_en") or raw.get("name_ru") or raw["sku"],
            unit_price_rub=price,
            pricing_unit=raw.get("pricing_unit") or "per_user",
            os_compatibility=raw.get("os_compatibility") or raw.get("os_compatibility_demo") or "",
            description=raw.get("description") or raw.get("description_demo") or "Без описания",
        ))
    return items


def build_router(store, access, catalog_view=None) -> APIRouter:
    router = APIRouter(prefix="/api/manager/integrations/catalog")

    def require_manager(request: Request):
        if not access.manager_authenticated(request):
            raise HTTPException(401, "Войдите как менеджер.")

    @router.post("/preview")
    def preview(body: CatalogBatch, request: Request):
        require_manager(request)
        report = validate_batch(body)
        with store.transaction() as db:
            db.execute(SCHEMA)
            previous = db.execute(
                "SELECT revision FROM partner_catalog_revisions WHERE status='published' ORDER BY created_at DESC LIMIT 1"
            ).fetchone()
            report.previous_revision = previous["revision"] if previous else None
        return report.model_dump(mode="json")

    @router.post("/publish")
    def publish(body: CatalogBatch, request: Request):
        require_manager(request)
        report = validate_batch(body)
        if report.rejected and report.accepted == 0:
            raise HTTPException(422, "Поставка не содержит пригодных позиций.")
        if any(issue.code == "duplicate_sku" for issue in report.issues):
            raise HTTPException(422, "Исправьте дубликаты SKU перед публикацией.")
        with store.transaction(write=True) as db:
            db.execute(SCHEMA)
            previous = db.execute(
                "SELECT revision FROM partner_catalog_revisions WHERE status='published' ORDER BY created_at DESC LIMIT 1"
            ).fetchone()
            report.previous_revision = previous["revision"] if previous else None
            if previous:
                db.execute(
                    "UPDATE partner_catalog_revisions SET status='superseded' WHERE revision=?",
                    (previous["revision"],),
                )
            db.execute(
                """INSERT INTO partner_catalog_revisions
                   (revision, source_id, publisher, trust, status, payload, report, created_at)
                   VALUES (?,?,?,?,?,?,?,?)""",
                (
                    report.next_revision, body.provenance.source_id, body.provenance.publisher,
                    body.provenance.trust, "published",
                    body.model_dump_json(), report.model_dump_json(), utc_now().isoformat(),
                ),
            )
        return {"revision": report.next_revision, "report": report.model_dump(mode="json")}

    @router.get("/revisions")
    def revisions(request: Request):
        require_manager(request)
        with store.transaction() as db:
            db.execute(SCHEMA)
            rows = db.execute(
                "SELECT revision, source_id, publisher, trust, status, created_at FROM partner_catalog_revisions ORDER BY created_at DESC"
            ).fetchall()
            return {"revisions": [dict(row) for row in rows]}

    def require_runtime():
        if catalog_view is None:
            raise HTTPException(409, "Каталог процесса не подключён к агенту.")
        return catalog_view

    @router.post("/activate")
    def activate_revision(payload: dict, request: Request):
        require_manager(request)
        view = require_runtime()
        from backend.integrations.catalog_runtime import activate, quote_freshness

        revision = str(payload.get("revision") or "")
        try:
            result = activate(store, view, revision)
        except LookupError:
            raise HTTPException(404, "Ревизия не найдена.") from None
        except ValueError as error:
            raise HTTPException(409, str(error)) from None
        result["freshness"] = quote_freshness(store, view.current)
        return result

    @router.post("/rollback")
    def rollback_revision(request: Request):
        require_manager(request)
        view = require_runtime()
        from backend.integrations.catalog_runtime import quote_freshness, rollback

        try:
            result = rollback(store, view)
        except ValueError as error:
            raise HTTPException(409, str(error)) from None
        result["freshness"] = quote_freshness(store, view.current)
        return result

    @router.get("/active")
    def active_revision(request: Request):
        require_manager(request)
        view = require_runtime()
        from backend.integrations.catalog_runtime import describe

        return describe(store, view)

    @router.post("/from-csv")
    def from_csv(payload: dict, request: Request):
        require_manager(request)
        text = str(payload.get("csv") or "")
        if not text.strip():
            raise HTTPException(422, "Пустой CSV.")
        batch = CatalogBatch(
            provenance=Provenance(
                source_id=str(payload.get("source_id") or "partner-csv"),
                revision=str(payload.get("revision") or "upload"),
                fetched_at=utc_now(),
                publisher=str(payload.get("publisher") or "demo-operator"),
                trust="synthetic_stand",
            ),
            items=rows_from_csv(text),
        )
        return preview(batch, request)

    return router


def load_stand_csv(path: Path) -> str:
    return path.read_text(encoding="utf-8-sig")
