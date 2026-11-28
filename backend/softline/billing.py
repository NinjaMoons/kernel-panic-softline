"""A manager verifies the billing basis. Only the buyer accepts the resulting amount."""
from datetime import date
from decimal import Decimal
from html import escape

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, model_validator

from backend.domain import money


class BillingBasis(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    supplier: str = Field(min_length=2, max_length=160)
    supplier_inn: str = Field(pattern=r"^(?:[0-9]{10}|[0-9]{12})$")
    bank: str = Field(min_length=2, max_length=160)
    bic: str = Field(pattern=r"^[0-9]{9}$")
    account: str = Field(pattern=r"^[0-9]{20}$")
    buyer: str = Field(min_length=2, max_length=160)
    buyer_inn: str = Field(pattern=r"^(?:[0-9]{10}|[0-9]{12})$")
    discount_percent: Decimal = Field(ge=0, le=100, decimal_places=2)
    vat_included_percent: Decimal = Field(ge=0, le=100, decimal_places=2)
    due: date
    source: str = Field(min_length=3, max_length=200)

    @model_validator(mode="after")
    def valid_due(self):
        if self.due < date.today():
            raise ValueError("Срок оплаты уже прошёл.")
        return self


def calculate(current, basis):
    if current.get("customer") and current["customer"].casefold() != basis.buyer.casefold():
        raise HTTPException(409, "Смена плательщика требует новой версии сделки.")
    lines = []
    total = Decimal(0)
    for row in current["lines"]:
        if row.get("price") is None or row.get("currency") != "RUB" or not row.get("unit") or row.get("unresolved"):
            raise HTTPException(409, "Для счёта нужны подтверждённая рублёвая цена и единица каждой позиции.")
        if any(warning.get("status") == "contradicted" for warning in row.get("fit_warnings", [])):
            raise HTTPException(409, "Позиция противоречит условиям покупателя. Сначала измените подбор.")
        amount = Decimal(money(Decimal(row["price"]) * row["quantity"] * (100 - basis.discount_percent) / 100))
        lines.append({"name": row["name"], "sku": row["offer_id"], "quantity": row["quantity"],
                      "price": row["price"], "amount": money(amount)})
        total += amount
    rate = basis.vat_included_percent
    agreed = basis.model_dump(mode="json")
    for key in ("discount_percent", "vat_included_percent"):
        value = getattr(basis, key)
        agreed[key] = format(value.normalize(), "f") if value else "0"
    return {"basis": agreed, "lines": lines, "currency": "RUB",
            "total": money(total), "vat": money(total * rate / (100 + rate))}


def invoice_html(current):
    bill = current["billing"]
    basis = bill["basis"]
    def e(value):
        return escape(str(value))
    rows = "".join("<tr>" + "".join(f"<td>{e(line[key])}</td>"
                     for key in ("sku", "name", "quantity", "price", "amount")) + "</tr>"
                   for line in bill["lines"])
    return f"""<!doctype html><html lang="ru"><meta charset="utf-8"><title>Счёт на оплату</title>
<h1>Счёт на оплату</h1><p>Сделка {e(current['id'])} · версия {e(current['deal_version'])}</p>
<p>Поставщик: {e(basis['supplier'])} · ИНН {e(basis['supplier_inn'])}</p>
<p>Банк: {e(basis['bank'])} · БИК {e(basis['bic'])} · счёт {e(basis['account'])}</p>
<p>Плательщик: {e(basis['buyer'])} · ИНН {e(basis['buyer_inn'])}</p>
<table><thead><tr><th>Артикул</th><th>Позиция</th><th>Количество</th><th>Цена до скидки, ₽</th>
<th>Сумма, ₽</th></tr></thead><tbody>{rows}</tbody></table>
<p>Скидка: {e(basis['discount_percent'])}% · Итого: {e(bill['total'])} RUB ·
НДС в сумме ({e(basis['vat_included_percent'])}%): {e(bill['vat'])} RUB</p>
<p>Оплатить до {e(basis['due'])}. Основание: {e(basis['source'])}.</p>
<p>Ревизия каталога: {e(current['catalog_revision'])}.</p></html>"""
