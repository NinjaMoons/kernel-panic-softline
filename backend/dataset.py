"""Validated reader for the team's synthetic CSV/JSON QA pack."""

import csv
from copy import deepcopy
from dataclasses import dataclass, replace
from decimal import Decimal
from hashlib import sha256
import io
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)


class QaProduct(StrictModel):
    sku: str = Field(pattern=r"^[A-Z0-9_-]{1,32}$")
    name_ru: str = Field(min_length=1, max_length=200)
    name_en: str = Field(min_length=1, max_length=200)
    unit_price_rub_final_demo: Decimal | None = Field(
        default=None, gt=0, max_digits=10, decimal_places=2, allow_inf_nan=False,
    )
    currency: Literal["RUB"]
    type: str = Field(min_length=1)
    pricing_unit: str = Field(min_length=1)
    os_compatibility_demo: str
    description_demo: str = Field(min_length=1, max_length=1000)


class QaArticle(StrictModel):
    id: str = Field(min_length=1)
    title: str = Field(min_length=1, max_length=200)
    text: str = Field(min_length=1, max_length=4000)


class QaPayer(StrictModel):
    customer_id: str = Field(min_length=1)
    company: str = Field(min_length=1, max_length=200)
    tax_id_demo: str = Field(pattern=r"^0[0-9]{9}$")


class QaKnowledge(StrictModel):
    notice: str
    currency: Literal["RUB"]
    pricing_assumptions: dict[str, str]
    articles: list[QaArticle] = Field(min_length=1)
    test_customers: list[QaPayer] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_synthetic_pack(self):
        if not self.notice.casefold().startswith("синтетические"):
            raise ValueError("QA knowledge must be marked as synthetic")
        if len({a.id for a in self.articles}) != len(self.articles):
            raise ValueError("Duplicate QA article ID")
        if len({p.company.casefold() for p in self.test_customers}) != len(self.test_customers):
            raise ValueError("Duplicate QA payer name")
        if len({p.customer_id for p in self.test_customers}) != len(self.test_customers):
            raise ValueError("Duplicate QA payer ID")
        return self


@dataclass(frozen=True)
class Dataset:
    revision: str
    products: dict[str, dict]
    articles: list[dict]
    annual: bool = True
    payers: dict[str, QaPayer] | None = None


def catalog_snapshot(dataset: Dataset) -> Dataset:
    """Prices for one sentence. A later mutation of the live catalog does not change this copy."""
    return replace(dataset, products=deepcopy(dataset.products))


def load_qa_dataset(directory: Path) -> Dataset:
    product_bytes = (directory / "products_synthetic.csv").read_bytes()
    knowledge_bytes = (directory / "knowledge_synthetic.json").read_bytes()
    knowledge = QaKnowledge.model_validate_json(knowledge_bytes.decode("utf-8-sig"))
    reader = csv.DictReader(io.StringIO(product_bytes.decode("utf-8-sig"), newline=""))
    if reader.fieldnames is None or sorted(reader.fieldnames) != sorted(QaProduct.model_fields):
        raise ValueError("Unexpected columns in products_synthetic.csv")

    products = {}
    for row in reader:
        try:
            raw_price = row["unit_price_rub_final_demo"]
            row["unit_price_rub_final_demo"] = Decimal(raw_price) if raw_price else None
            item = QaProduct.model_validate(row)
        except (ValueError, ArithmeticError, TypeError) as exc:
            raise ValueError(f"Invalid QA catalog row {reader.line_num}") from exc
        if item.sku in products:
            raise ValueError(f"Duplicate QA SKU at catalog row {reader.line_num}")
        products[item.sku] = {
            "sku": item.sku,
            "name": item.name_ru,
            "names": (item.name_ru, item.name_en),
            "description": item.description_demo,
            "aliases": item.name_en,
            "price": item.unit_price_rub_final_demo,
            "compatibility": item.os_compatibility_demo,
        }
    if not products:
        raise ValueError("Empty QA catalog")

    provenance = sha256(sha256(product_bytes).digest() + sha256(knowledge_bytes).digest())
    return Dataset(
        revision=f"qa-v1:{provenance.hexdigest()}",
        products=products,
        articles=[{"id": article.id, "title": article.title, "body": article.text}
                  for article in knowledge.articles],
        annual=False,
        payers={payer.customer_id: payer for payer in knowledge.test_customers},
    )
