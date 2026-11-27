from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.access import Access
from backend.softline.index import Catalog, build_index
from backend.softline.quote import PREFIX, Selection, _snapshot, mount_quote


RANGE = "Минимальная покупка: от 100 до 149 шт."
PER_LICENSE = "Программа (лицензии), стоимость 1 лицензии версии Standard"


def offer(offer_id, **facts):
    return {
        "offer_id": offer_id,
        "name": f"Тестовый продукт {offer_id}",
        "price": "10.01",
        "currency": "RUR",
        "attrs": {"Единица измерения": "лицензия"},
        **facts,
    }


@pytest.mark.parametrize(("quantity", "expected"), [(1, None), (100, "1001.00"), (149, "1491.49"), (150, None)])
def test_only_in_range_uses_catalog_price(tmp_path, quantity, expected):
    index = tmp_path / "quote.sqlite3"
    build_index(index, [
        offer("TIER", description=f"Вариант лицензии • {RANGE} • Примечание"),
        offer("OTHER", price="5.00"),
    ], revision="strict-tier")
    selected = Selection(items=[{"offer_id": "TIER", "quantity": quantity}, {"offer_id": "OTHER"}])
    snapshot = _snapshot(Catalog(index), selected)
    line = snapshot["lines"][0]
    assert line["quantity"] == quantity
    assert line["quantity_limits"] == [
        {"locator": "description", "value": RANGE, "minimum": 100, "maximum": 149},
    ]
    assert line["amount"] == expected
    if expected is None:
        assert line["price"] is None
        assert snapshot["known_subtotals"] == {"RUB": "5.00"}
        assert snapshot["status"] == "needs_manager"
        assert snapshot["manager_question"] == [
            {"offer_id": "TIER", "fields": [f"количество по условию каталога «{RANGE}»"]},
        ]
    else:
        assert line["price"] == "10.01"
        assert snapshot["known_subtotals"] == {"RUB": "1006.00" if quantity == 100 else "1496.49"}
        assert snapshot["status"] == "draft_ready"
        assert snapshot["manager_question"] == []


@pytest.mark.parametrize(("name", "attrs", "description", "price", "quantity", "unit", "amount"), [
    (PER_LICENSE, {}, "Минимальная покупка: от 1 шт.", "3623", 2, "лицензия", "7246.00"),
    (PER_LICENSE, {}, "Минимальная покупка: от 1 до 1 шт.", "3623", 2, "лицензия", None),
    (PER_LICENSE, {}, "", None, 2, "лицензия", None),
    (PER_LICENSE, {"Единица измерения": "лицензия", "Единица лицензирования": "пакет"}, "", "10", 1, None, None),
    ("Программа, пакет из 5 клиентских лицензий", {}, "", "10", 2, None, None),
    (PER_LICENSE + " при покупке пакета", {}, "", "10", 2, None, None),
])
def test_catalog_name_requires_explicit_unambiguous_price_unit(tmp_path, name, attrs, description, price,
                                                            quantity, unit, amount):
    index = tmp_path / "catalog.sqlite3"
    build_index(index, [offer("SKU", name=name, attrs=attrs, description=description, price=price, available=True,
                              url="https://store.softline.ru/test/-339685/")], revision="units")
    snapshot = _snapshot(Catalog(index), Selection(items=[{"offer_id": "SKU", "quantity": quantity}]))
    line = snapshot["lines"][0]
    assert (line["unit"], line["amount"]) == (unit, amount)
    assert snapshot["known_subtotals"] == ({"RUB": amount} if amount else {})
    assert snapshot["status"] == ("draft_ready" if amount else "needs_manager")


def test_price_clause_requires_confirmed_available_source_for_new_unit(tmp_path):
    index = tmp_path / "catalog.sqlite3"
    build_index(index, [
        offer("without-url", name=PER_LICENSE, attrs={}, available=True),
        offer("unknown-stock", name=PER_LICENSE, attrs={}, url="https://store.softline.ru/test/-339685/"),
    ], revision="units")
    snapshot = _snapshot(Catalog(index), Selection(items=[
        {"offer_id": "without-url", "quantity": 2}, {"offer_id": "unknown-stock", "quantity": 2},
    ]))
    assert all(line["unit"] is None and line["amount"] is None for line in snapshot["lines"])


def test_structured_minimum_and_seat_capacity_stay_separate(tmp_path):
    index = tmp_path / "quote.sqlite3"
    build_index(index, [
        offer("MIN", attrs={"Минимальная покупка": "не менее 5 лицензий"}),
        offer("CAPACITY", attrs={"К-во пользователей": "от 100 до 149"}),
        offer("UNCLEAR", description="Минимальная покупка: по согласованию"),
    ], revision="potentials")
    snapshot = _snapshot(Catalog(index), Selection(items=[
        {"offer_id": "MIN"}, {"offer_id": "CAPACITY"}, {"offer_id": "UNCLEAR"},
    ]))
    minimum, capacity, unclear = snapshot["lines"]
    assert minimum["quantity_limits"] == [
        {"locator": "attrs.Минимальная покупка", "value": "не менее 5 лицензий", "minimum": 5, "maximum": None},
    ]
    assert minimum["amount"] is None
    assert "quantity_limits" not in capacity
    assert capacity["amount"] == "10.01"
    assert unclear["quantity_limits"][0]["minimum"] is None and unclear["amount"] is None
    assert snapshot["known_subtotals"] == {"RUB": "10.01"}


def test_same_revision_limit_change_requires_fresh_confirmation(tmp_path):
    index = tmp_path / "catalog.sqlite3"
    build_index(index, [offer("TIER", description=RANGE)], revision="same")
    app = FastAPI()
    mount_quote(app, lambda: Catalog(index), tmp_path / "quote.sqlite3", access=Access("protected", "fixture-managed-only"))
    selection = {"items": [{"offer_id": "TIER", "quantity": 100}]}
    with TestClient(app) as client:
        client.get(PREFIX + "/access").raise_for_status()
        before = client.post(PREFIX + "/preview", json=selection).raise_for_status().json()
        assert before["status"] == "draft_ready"
        request = {**selection, "request_id": str(uuid4()), "confirmed": True, "confirmation": before["confirmation"]}
        build_index(index, [offer("TIER", description="Минимальная покупка: от 110 до 149 шт.")], revision="same")
        assert client.post(PREFIX + "/confirm", json=request).status_code == 409
        latest = client.post(PREFIX + "/preview", json=selection).raise_for_status().json()
        request["confirmation"] = latest["confirmation"]
        created = client.post(PREFIX + "/confirm", json=request).raise_for_status().json()
        assert created["status"] == "needs_manager" and created["known_subtotals"] == {}
        assert client.post(PREFIX + "/confirm", json=request).raise_for_status().json() == created
