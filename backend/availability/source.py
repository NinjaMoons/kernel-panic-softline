import csv
from datetime import date, datetime, timedelta, timezone
import json
from pathlib import Path
from typing import Annotated, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator


Status = Literal["available", "limited", "on_request", "unknown", "unavailable"]
SKU = Annotated[str, Field(pattern=r"^[A-Z0-9_-]{1,32}$")]
Quantity = Annotated[int, Field(strict=True, ge=1, le=10000)]
Label = Annotated[str, Field(min_length=1, max_length=100)]


class AvailabilityRecord(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    sku: SKU
    status: Status
    qty_available: int | None = Field(default=None, strict=True, ge=0, le=10**9)
    eta: date | None = None
    fulfillment: Literal["electronic_license", "physical_stock", "vendor_confirmation"]
    source_id: Label
    source_revision: Label
    source_kind: Literal["synthetic", "operator_provided"] = "operator_provided"
    timestamp: AwareDatetime
    fresh_for_hours: int = Field(strict=True, ge=1, le=720)
    raw_basis: str = Field(min_length=1, max_length=400)

    @model_validator(mode="after")
    def consistent_quantity(self):
        if self.status in {"available", "limited"} and self.qty_available == 0:
            raise ValueError("Zero quantity contradicts an available status")
        if self.status == "unavailable" and self.qty_available not in (None, 0):
            raise ValueError("Unavailable item cannot have positive quantity")
        if self.status in {"unknown", "on_request"} and self.qty_available is not None:
            raise ValueError("Unconfirmed supply cannot declare a quantity")
        return self


class AvailabilityResult(BaseModel):
    sku: SKU
    quantity: Quantity | None
    status: Status = "unknown"
    reason: Literal["confirmed", "partial", "not_covered", "stale", "conflict", "source_error",
                    "quantity_unverified", "future_timestamp", "confirmation_required"]
    checked_at: AwareDatetime
    qty_available: int | None = None
    eta: date | None = None
    needs_manager: bool = True
    evidence: list[AvailabilityRecord] = Field(default_factory=list)


def unique_json_fields(pairs):
    data = {}
    for key, value in pairs:
        if key in data:
            raise ValueError("Repeated availability field")
        data[key] = value
    return data


def load_records(path: Path) -> list[AvailabilityRecord]:
    with path.open(encoding="utf-8-sig", newline="") as source:
        if path.suffix.lower() == ".json":
            rows = json.load(source, object_pairs_hook=unique_json_fields)
            if not isinstance(rows, list):
                raise ValueError("Expected an array of availability records")
        elif path.suffix.lower() == ".csv":
            reader = csv.DictReader(source, strict=True)
            fields = reader.fieldnames or []
            schema = AvailabilityRecord.model_fields
            required = {field for field, info in schema.items() if info.is_required()}
            if len(set(fields)) != len(fields) or not required <= set(fields) <= schema.keys():
                raise ValueError("Invalid availability columns")
            rows = []
            for raw in reader:
                if None in raw or None in raw.values():
                    raise ValueError("Incomplete availability row")
                row = {key: value for key, value in raw.items() if value != ""}
                for field in ("qty_available", "fresh_for_hours"):
                    if field in row:
                        row[field] = int(row[field])
                rows.append(row)
        else:
            raise ValueError("Unsupported availability file")
    return [AvailabilityRecord.model_validate(row) for row in rows]


class AvailabilitySource:
    def __init__(self, path: Path):
        self.path = path

    def check_availability(
        self, sku: str, quantity: int | None = None, *, now: datetime | None = None,
    ) -> AvailabilityResult:
        checked = now or datetime.now(timezone.utc)
        result = AvailabilityResult(sku=sku, quantity=quantity, reason="not_covered", checked_at=checked)
        try:
            records = [r for r in load_records(self.path) if r.sku == sku]
        except (OSError, ValueError, csv.Error):
            return result.model_copy(update={"reason": "source_error"})
        if not records:
            return result
        # One source can publish a sequence of snapshots. Never add counts across suppliers.
        latest = {}
        for record in records:
            latest[record.source_id] = max(latest.get(record.source_id, record.timestamp), record.timestamp)
        relevant = [r for r in records if r.timestamp == latest[r.source_id]]
        result.evidence = relevant
        if any(r.timestamp > checked for r in relevant):
            return result.model_copy(update={"reason": "future_timestamp"})
        fresh = [r for r in relevant if checked < r.timestamp + timedelta(hours=r.fresh_for_hours)]
        if not fresh:
            return result.model_copy(update={"reason": "stale"})
        result.evidence = fresh
        facts = {(r.status, r.qty_available, r.eta, r.fulfillment) for r in fresh}
        if len(facts) != 1:
            return result.model_copy(update={"reason": "conflict"})
        status, count, eta, _ = next(iter(facts))
        result.status = status
        result.qty_available = count
        result.eta = eta if eta and eta >= checked.astimezone(timezone.utc).date() else None
        if status in {"unknown", "on_request", "unavailable"}:
            result.reason = "confirmed" if status == "unavailable" else "confirmation_required"
        elif quantity and count is None:
            result.status, result.reason = "unknown", "quantity_unverified"
        elif quantity and count < quantity:
            result.status, result.reason = "limited", "partial"
        else:
            result.reason, result.needs_manager = "confirmed", False
        return result
