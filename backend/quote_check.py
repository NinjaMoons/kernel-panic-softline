"""Read-only manager projection of a case and a hypothetical quantity change."""

import json
from sqlite3 import Connection

from fastapi import HTTPException
from pydantic import Field

from .dataset import Dataset, StrictModel
from .domain import Order, Quantity, manager_review_pending, money, priced_items, public_order, standard_estimate, update_order


class QuotePreview(StrictModel):
    sku: str = Field(pattern=r"^[A-Z0-9_-]{1,32}$")
    quantity: Quantity


def _case(db: Connection, session_id: str):
    row = db.execute(
        "SELECT revision, order_state, quote_version FROM sessions WHERE id=? AND referred=1",
        (session_id,),
    ).fetchone()
    if row is None:
        raise HTTPException(404, "Обращение не найдено в очереди менеджера.")
    return row


def _stored_amount(value):
    return str(value) if value is not None else None


def _issued_quotes(db: Connection, session_id: str, live_version: int | None) -> list[dict]:
    rows = db.execute(
        "SELECT version, payload FROM quotes WHERE session_id=? ORDER BY version DESC LIMIT 2",
        (session_id,),
    )
    issued = []
    for row in rows:
        payload = json.loads(row["payload"])
        items = payload.get("items")
        if items is None:
            # Legacy single-item snapshots may have no SKU. Never borrow one from the live order.
            items = [{
                "sku": payload.get("sku"),
                "name": payload.get("product"),
                "quantity": payload.get("quantity"),
                "unit_price": payload.get("unit_price"),
                "subtotal": payload.get("subtotal"),
            }]
        issued.append({
            "version": row["version"],
            "current": row["version"] == live_version,
            "items": [{
                "sku": item.get("sku"),
                "name": item.get("name"),
                "quantity": item.get("quantity"),
                "unit_price": _stored_amount(item.get("unit_price")),
                "subtotal": _stored_amount(item.get("subtotal")),
            } for item in items],
            "subtotal": _stored_amount(payload.get("subtotal")),
            "discount": _stored_amount(payload.get("discount")),
            "total": _stored_amount(payload.get("total")),
            "payment": payload.get("payment"),
            "delivery": payload.get("delivery"),
        })
    return issued


def _current(order: Order, dataset: Dataset, quote: dict | None, *, projected_change=False) -> dict:
    public = public_order(order, dataset)
    estimate = standard_estimate(order, dataset)
    items = []
    for item in public["items"]:
        sku = item["sku"]
        price = dataset.products[sku]["price"]
        priced = priced_items(order.model_copy(update={"items": {sku: item["quantity"]}}), dataset)
        items.append({
            **item,
            "unit_price": money(price) if price is not None else None,
            "subtotal": priced[0]["subtotal"] if priced else None,
        })
    offer = public["counteroffer"]
    if offer is not None:
        status = "offer"
    elif manager_review_pending(order):
        status = "review"
    else:
        status = "ready" if quote is not None or (projected_change and estimate is not None) else "collecting"
    return {
        "status": status,
        "items": items,
        "terms": public["terms"],
        "standard_estimate": estimate,
        "quote_version": quote["version"] if quote else None,
        "quote_total": quote["total"] if quote else None,
        "offer_total": offer["total"] if offer else None,
    }


def _changes(before: list[dict], after: list[dict]) -> list[dict]:
    old = {item["sku"]: item["quantity"] for item in before if item["sku"] is not None}
    new = {item["sku"]: item["quantity"] for item in after}
    complete_baseline = len(old) == len(before)
    changes = []
    for sku in old.keys() | new.keys():
        if sku not in new:
            kind = "removed"
        elif sku not in old:
            if not complete_baseline:
                continue
            kind = "added"
        elif old[sku] != new[sku]:
            kind = "quantity_changed"
        else:
            continue
        changes.append({
            "sku": sku, "before_quantity": old.get(sku),
            "after_quantity": new.get(sku), "kind": kind,
        })
    return sorted(changes, key=lambda change: change["sku"])


def _checks(db: Connection, session_id: str, current: dict) -> list[dict]:
    items = current["items"]
    missing = ", ".join(item["sku"] for item in items if item["unit_price"] is None)
    if missing:
        price = ("missing", f"В каталоге нет подтверждённой цены для {missing}.")
    elif not items:
        price = ("missing", "В заявке пока нет позиций.")
    else:
        skus = ", ".join(item["sku"] for item in items)
        price = ("ok", f"Цены за единицу взяты из каталога по SKU: {skus}.")

    terms = {
        "review": ("pending", "Требуется решение менеджера по текущей заявке."),
        "offer": ("pending", "Ожидается ответ клиента на встречное предложение."),
    }.get(current["status"], ("ok", "По текущей заявке нет условий на согласовании."))

    kinds = {row["kind"] for row in db.execute(
        "SELECT kind FROM documents WHERE session_id=? AND version=?",
        (session_id, current["quote_version"]),
    )}
    if "quote" in kinds:
        detail = "КП и демо-счёт выпущены." if "invoice" in kinds else "КП выпущено. Демо-счёт ещё отсутствует."
        documents = ("ok", detail)
    elif current["status"] in {"review", "offer"}:
        documents = ("pending", "КП будет доступно после согласования и подтверждения данных.")
    else:
        documents = ("missing", "У текущей заявки нет выпущенного КП.")
    return [
        {"code": code, "state": state, "message": message}
        for code, (state, message) in zip(("catalog_prices", "terms", "documents"), (price, terms, documents))
    ]


def quote_check(db: Connection, session_id: str, dataset: Dataset) -> dict:
    row = _case(db, session_id)
    order = Order.model_validate_json(row["order_state"])
    issued = _issued_quotes(db, session_id, row["quote_version"])
    live_quote = next((quote for quote in issued if quote["current"]), None)
    baseline = next((quote for quote in issued if not quote["current"]), None)
    current = _current(order, dataset, live_quote)
    return {
        "session_id": session_id,
        "revision": row["revision"],
        "current": current,
        "issued": issued,
        "changes": _changes(baseline["items"], current["items"]) if baseline else [],
        "checks": _checks(db, session_id, current),
    }


def preview_quote(db: Connection, session_id: str, body: QuotePreview, dataset: Dataset) -> dict:
    row = _case(db, session_id)
    order = Order.model_validate_json(row["order_state"])
    if body.sku not in order.items:
        raise HTTPException(422, "Выберите SKU из текущей заявки.")
    changed = order.items[body.sku] != body.quantity
    projected = order
    live_quote = None
    if changed:
        projected, _ = update_order(order, f"{body.sku} на {body.quantity}", dataset)
        if projected.items != {**order.items, body.sku: body.quantity}:
            raise HTTPException(422, "Не удалось рассчитать изменение для выбранного SKU.")
    else:
        live_quote = next(
            (quote for quote in _issued_quotes(db, session_id, row["quote_version"]) if quote["current"]),
            None,
        )
    current = _current(projected, dataset, live_quote, projected_change=changed)
    return {
        "session_id": session_id,
        "revision": row["revision"],
        "projected": current,
        "changes": _changes([{"sku": sku, "quantity": qty} for sku, qty in order.items.items()], current["items"]),
        "requires_review": current["status"] == "review",
        "live_quote_version": row["quote_version"],
    }
