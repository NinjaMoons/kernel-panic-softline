"""Normalise CSV, JSON and Markdown without assuming prices or commercial terms."""

import csv
from datetime import date
from decimal import Decimal, InvalidOperation
from hashlib import sha256
from io import StringIO
import json
from typing import Annotated, Literal

from pydantic import Field, ValidationError

from backend.dataset import QaKnowledge, QaProduct, StrictModel


SourceId = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")]
Revision = Annotated[str, Field(min_length=3, max_length=100)]
Format = Literal["catalog_csv", "catalog_json", "knowledge_json", "knowledge_markdown"]
Kind = Literal["catalog", "kb"]


class BadSource(ValueError):
    pass


class CatalogRecord(StrictModel):
    sku: Annotated[str, Field(pattern=r"^[A-Z0-9_-]{1,32}$")]
    name: str = Field(min_length=1, max_length=200)
    currency: Literal["RUB"]
    unit_price: Decimal | None = Field(default=None, gt=0, max_digits=12, decimal_places=2,
                                       allow_inf_nan=False, strict=False)
    pricing_unit: str | None = Field(default=None, min_length=1, max_length=40)
    billing_period: str | None = Field(default=None, min_length=1, max_length=80)
    tax_included: bool | None = None
    compatibility: str | None = Field(default=None, max_length=400)
    description: str | None = Field(default=None, max_length=1600)
    effective_from: date | None = Field(default=None, strict=False)


class KnowledgeRecord(StrictModel):
    source_id: SourceId
    title: str = Field(min_length=4, max_length=200)
    body: str = Field(min_length=10, max_length=4000)
    effective_from: date | None = Field(default=None, strict=False)


class ImportRequest(StrictModel):
    format: Format
    content: str = Field(min_length=1, max_length=200000)
    source_id: SourceId | None = None


class SourceRevision(StrictModel):
    kind: Kind
    source_id: SourceId
    revision: Revision
    record: CatalogRecord | KnowledgeRecord

    @classmethod
    def from_record(cls, record: CatalogRecord | KnowledgeRecord):
        catalog = isinstance(record, CatalogRecord)
        identifier = record.sku if catalog else record.source_id
        values = record.model_dump(mode="json")
        if catalog and record.unit_price is not None:
            values["unit_price"] = format(record.unit_price.quantize(Decimal("0.01")), "f")
        raw = json.dumps(values, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        return cls(kind="catalog" if catalog else "kb", source_id=identifier,
                   revision=sha256(raw.encode()).hexdigest(), record=record)


def json_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise BadSource(f"Поле {key} указано повторно.")
        result[key] = value
    return result


def from_csv(text: str):
    rows = csv.DictReader(StringIO(text.lstrip("\ufeff"), newline=""), strict=True)
    fields = rows.fieldnames or []
    if not fields or len(set(fields)) != len(fields):
        raise BadSource("CSV требует уникальные имена столбцов.")
    synthetic = set(fields) == set(QaProduct.model_fields)
    if not synthetic and not {"sku", "name", "currency"}.issubset(fields):
        raise BadSource("Для CSV обязательны sku, name и currency.")
    records = []
    for row in rows:
        if None in row or any(value is None for value in row.values()):
            raise BadSource(f"Строка CSV {rows.line_num} имеет неверное число полей.")
        try:
            if synthetic:
                row["unit_price_rub_final_demo"] = (Decimal(row["unit_price_rub_final_demo"])
                                                   if row["unit_price_rub_final_demo"] else None)
                source = QaProduct.model_validate(row)
                record = CatalogRecord(
                    sku=source.sku, name=source.name_ru, currency=source.currency,
                    pricing_unit=source.pricing_unit, compatibility=source.os_compatibility_demo or None,
                    unit_price=source.unit_price_rub_final_demo, description=source.description_demo,
                )
            else:
                row = {key: value.strip() or None for key, value in row.items()}
                if row.get("tax_included") in ("true", "false"):
                    row["tax_included"] = row["tax_included"] == "true"
                record = CatalogRecord.model_validate(row)
        except (ValueError, InvalidOperation) as error:
            raise BadSource(f"Строка CSV {rows.line_num} не прошла проверку.") from error
        records.append(record)
    return records


def from_json(format_name: Format, content: str):
    parsed = json.loads(content.lstrip("\ufeff"), object_pairs_hook=json_pairs)
    if format_name == "knowledge_json" and isinstance(parsed, dict) and "notice" in parsed:
        qa = QaKnowledge.model_validate(parsed)
        return [KnowledgeRecord(source_id=item.id, title=item.title, body=item.text) for item in qa.articles]
    if not isinstance(parsed, list):
        raise BadSource("Ожидается JSON-массив записей.")
    schema = CatalogRecord if format_name == "catalog_json" else KnowledgeRecord
    result = []
    for index, item in enumerate(parsed, start=1):
        try:
            result.append(schema.model_validate(item))
        except ValidationError as error:
            fields = ", ".join(".".join(map(str, entry["loc"])) or "<запись>" for entry in error.errors())
            raise BadSource(f"Запись JSON {index} не прошла проверку. Поля {fields}.") from error
    return result


def import_payload(request: ImportRequest) -> list[SourceRevision]:
    if request.format != "knowledge_markdown" and request.source_id is not None:
        raise BadSource("Явный source_id нужен только для Markdown.")
    try:
        if request.format == "catalog_csv":
            records = from_csv(request.content)
        elif request.format == "knowledge_markdown":
            heading, _, body = request.content.lstrip("\ufeff").partition("\n")
            if not request.source_id or not heading.startswith("# "):
                raise BadSource("Укажите source_id и начните Markdown с заголовка первого уровня.")
            records = [KnowledgeRecord(source_id=request.source_id, title=heading[2:], body=body)]
        else:
            records = from_json(request.format, request.content)
    except (json.JSONDecodeError, ValidationError, csv.Error) as error:
        raise BadSource("Документ не соответствует заявленному формату.") from error
    if not 1 <= len(records) <= 500:
        raise BadSource("В одном импорте допускается от 1 до 500 записей.")

    by_id = {}
    for record in records:
        current = SourceRevision.from_record(record)
        previous = by_id.get(current.source_id)
        if previous and previous.revision != current.revision:
            raise BadSource(f"Конфликт версий внутри пакета для {current.source_id}.")
        by_id[current.source_id] = current
    return list(by_id.values())
