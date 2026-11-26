from decimal import Decimal
from typing import Annotated, Literal

from pydantic import Field, model_validator

from backend.dataset import StrictModel
from backend.domain import Quantity


Purpose = Literal[
    "endpoint_protection", "server_protection", "office", "collaboration", "backup",
    "device_management", "remote_access", "mail_security", "password_management",
    "monitoring", "network_security",
]
Unit = Literal["per_user", "per_device", "per_server", "per_mailbox", "per_instance"]
Platform = Annotated[str, Field(min_length=2, max_length=80)]
Capability = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{1,63}$")]
Money = Annotated[Decimal, Field(gt=0, max_digits=12, decimal_places=2, allow_inf_nan=False, strict=False)]
SKU = Annotated[str, Field(pattern=r"^[A-Z0-9_-]{1,32}$")]
Mode = Literal["recommend", "compare"]


class Need(StrictModel):
    purpose: Purpose
    quantity: Quantity
    unit: Unit
    platforms: list[Platform] = Field(default_factory=list, max_length=5)
    required_features: list[Capability] = Field(default_factory=list, max_length=8)
    preferred_features: list[Capability] = Field(default_factory=list, max_length=8)


class CommercialTerms(StrictModel):
    discount_percent: Annotated[Decimal, Field(
        gt=0, le=100, decimal_places=4, allow_inf_nan=False, strict=False,
    )] | None = None
    postpay_days: Annotated[int, Field(ge=1, le=365)] | None = None
    priority_days: Annotated[int, Field(ge=1, le=365)] | None = None


class Requirements(StrictModel):
    needs: list[Need] = Field(min_length=1, max_length=3)
    budget_rub: Money | None = None
    priority: Literal["price", "preferred_features"] = "price"
    require_product_interoperation: bool = False
    commercial: CommercialTerms = Field(default_factory=CommercialTerms)

    @model_validator(mode="after")
    def distinct_purposes(self):
        if len({need.purpose for need in self.needs}) != len(self.needs):
            raise ValueError("Specify one quantity and set of constraints per purpose")
        return self


class Evidence(StrictModel):
    source_id: str
    source_revision: str
    field: Literal["name", "description", "compatibility", "pricing_unit", "unit_price"]
    value: str


class ConstraintViolation(StrictModel):
    code: Literal[
        "budget", "purpose_unconfirmed", "price_unavailable", "unit_unconfirmed", "unit_mismatch",
        "platform_unconfirmed", "feature_unconfirmed", "interoperation_unconfirmed", "unknown_sku",
        "no_distinct_bundle",
    ]
    purpose: Purpose | None = None
    sku: SKU | None = None
    detail: str
    possible_change: str
    evidence: list[Evidence] = Field(default_factory=list)


class Tradeoff(StrictModel):
    kind: Literal["price_delta", "confirmed_features", "preference_gap", "interoperation_unconfirmed"]
    detail: str
    amount_rub: Decimal | None = None
    evidence: list[Evidence] = Field(default_factory=list)


class SolutionLine(StrictModel):
    purpose: Purpose
    sku: SKU
    name: str
    quantity: Quantity
    pricing_unit: Unit
    unit_price_rub: Money
    subtotal_rub: Decimal
    platforms: list[str]
    confirmed_features: list[Capability]
    evidence: list[Evidence]


class CandidateSolution(StrictModel):
    id: str
    lines: list[SolutionLine]
    total_rub: Decimal
    preference_matches: int
    tradeoffs: list[Tradeoff] = Field(default_factory=list)


class Assessment(StrictModel):
    mode: Mode
    status: Literal["feasible", "no_feasible"]
    catalog_revision: str
    requirements: Requirements
    candidates: list[CandidateSolution] = Field(default_factory=list)
    violations: list[ConstraintViolation] = Field(default_factory=list)
    minimum_rub: Decimal | None = None
    notices: list[str] = Field(default_factory=list)
