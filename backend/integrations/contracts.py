"""Source contracts. Adapters validate and version partner data before publication."""

from datetime import datetime, timezone
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


Kind = Literal["catalog", "pricing", "availability", "knowledge", "policy", "organization"]


class PartnerModel(BaseModel):
    """Partner payloads arrive as JSON. Coerce numbers; still forbid unknown fields."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Provenance(PartnerModel):
    source_id: str = Field(min_length=1, max_length=120)
    revision: str = Field(min_length=1, max_length=120)
    fetched_at: datetime
    publisher: str = Field(min_length=1, max_length=120)
    trust: Literal["partner_feed", "manual_upload", "synthetic_stand"] = "synthetic_stand"


class CatalogRow(PartnerModel):
    sku: str = Field(pattern=r"^[A-Z0-9_-]{1,32}$")
    name_ru: str = Field(min_length=1, max_length=200)
    name_en: str = Field(min_length=1, max_length=200)
    unit_price_rub: Decimal | None = Field(default=None, gt=0, max_digits=10, decimal_places=2)
    currency: Literal["RUB"] = "RUB"
    pricing_unit: str = Field(min_length=1, max_length=40)
    os_compatibility: str = ""
    description: str = Field(min_length=1, max_length=1000)


class CatalogBatch(PartnerModel):
    provenance: Provenance
    items: list[CatalogRow] = Field(min_length=1, max_length=5000)


class ValidationIssue(PartnerModel):
    code: str
    sku: str | None = None
    detail: str


class PreviewReport(PartnerModel):
    accepted: int
    rejected: int
    issues: list[ValidationIssue] = Field(default_factory=list)
    next_revision: str
    previous_revision: str | None = None


def utc_now() -> datetime:
    return datetime.now(timezone.utc)
