from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.access import Access
from backend.softline.index import Catalog, build_index
from backend.softline.quote import PREFIX, mount_quote


PASSWORD = "fixture-managed-only"
MISSING = object()


def offer(offer_id, price="99.99", currency="RUR", available=MISSING):
    row = {
        "offer_id": offer_id, "name": f"Тестовый продукт {offer_id}", "price": price,
        "currency": currency, "url": "https://store.softline.ru/example/",
        "attrs": {"Единица измерения": "лицензия", "Срок действия": "1 год"},
    }
    if available is not MISSING:
        row["available"] = available
    return row


def publish(path, rows):
    build_index(path, rows, revision="same")


def _priced(snapshot):
    line = snapshot["lines"][0]
    assert snapshot["status"] == "draft_ready"
    assert snapshot["known_subtotals"] == {"RUB": "199.98"}
    assert line["available"] is True
    assert line["price"] == "99.99" and line["amount"] == "199.98"


def _withheld(snapshot):
    line = snapshot["lines"][0]
    assert snapshot["status"] == "needs_manager"
    assert snapshot["known_subtotals"] == {}
    assert line["available"] is False
    assert line["price"] is None and line["amount"] is None
    assert snapshot["manager_question"] == [{"offer_id": "A", "fields": ["доступность позиции"]}]


@pytest.mark.parametrize(("start", "flipped", "priced_first"), [
    (True, False, True),
    (False, True, False),
    ("false", True, False),
])
def test_same_revision_availability_flip_requires_fresh_confirmation(tmp_path, start, flipped, priced_first):
    index = tmp_path / "catalog.sqlite3"
    publish(index, [offer("A", available=start)])
    app = FastAPI()
    mount_quote(app, lambda: Catalog(index), tmp_path / "quotes.sqlite3", access=Access("protected", PASSWORD))
    selection = {"items": [{"offer_id": "A", "quantity": 2}]}
    with TestClient(app) as client:
        client.get(PREFIX + "/access").raise_for_status()
        before = client.post(PREFIX + "/preview", json=selection).raise_for_status().json()
        (_priced if priced_first else _withheld)(before)
        request = {
            **selection, "request_id": str(uuid4()), "confirmed": True,
            "confirmation": before["confirmation"],
        }
        publish(index, [offer("A", available=flipped)])
        stale = client.post(PREFIX + "/confirm", json=request)
        assert stale.status_code == 409
        assert "Обновите предпросмотр" in stale.json()["detail"]

        latest = client.post(PREFIX + "/preview", json=selection).raise_for_status().json()
        (_withheld if priced_first else _priced)(latest)
        request["confirmation"] = latest["confirmation"]
        created = client.post(PREFIX + "/confirm", json=request).raise_for_status().json()
        assert created["status"] == latest["status"] and created["known_subtotals"] == latest["known_subtotals"]
        assert created["lines"][0]["available"] is latest["lines"][0]["available"]
        assert created["lines"][0]["price"] == latest["lines"][0]["price"]

        publish(index, [offer("A", available=start)])
        assert client.post(PREFIX + "/confirm", json=request).raise_for_status().json() == created
        reused = {**request, "request_id": str(uuid4())}
        conflict = client.post(PREFIX + "/confirm", json=reused)
        assert conflict.status_code == 409
        assert "подтверждение уже использовано" in conflict.json()["detail"]


def test_mixed_draft_keeps_only_confirmed_amounts_for_missing_or_unknown_availability(tmp_path):
    index = tmp_path / "catalog.sqlite3"
    publish(index, [
        offer("OUT", available=False),
        offer("IN", price="15.20", currency="EUR", available=True),
        offer("OLD", price="5.00"),
        offer("UNK", price="1.00", available="unknown"),
    ])
    app = FastAPI()
    mount_quote(app, lambda: Catalog(index), tmp_path / "quotes.sqlite3", access=Access("protected", PASSWORD))
    selection = {"items": [
        {"offer_id": "OUT"}, {"offer_id": "IN"}, {"offer_id": "OLD"}, {"offer_id": "UNK"},
    ]}
    with TestClient(app) as client:
        client.get(PREFIX + "/access").raise_for_status()
        preview = client.post(PREFIX + "/preview", json=selection).raise_for_status().json()
        lines = {line["offer_id"]: line for line in preview["lines"]}
        assert lines["OUT"]["available"] is False
        assert lines["OUT"]["price"] is None and lines["OUT"]["amount"] is None
        assert lines["IN"]["amount"] == "15.20" and lines["OLD"]["amount"] == "5.00"
        assert lines["OLD"]["available"] is None and lines["UNK"]["available"] is None
        assert lines["UNK"]["amount"] == "1.00"
        assert preview["status"] == "needs_manager"
        assert preview["known_subtotals"] == {"EUR": "15.20", "RUB": "6.00"}
        assert preview["manager_question"] == [{"offer_id": "OUT", "fields": ["доступность позиции"]}]
        request = {
            **selection, "request_id": str(uuid4()), "confirmed": True,
            "confirmation": preview["confirmation"],
        }
        created = client.post(PREFIX + "/confirm", json=request).raise_for_status().json()
        assert created["known_subtotals"] == {"EUR": "15.20", "RUB": "6.00"}
        assert created["lines"][0]["price"] is None and created["lines"][0]["amount"] is None
        assert client.post(PREFIX + "/confirm", json=request).raise_for_status().json() == created


@pytest.mark.parametrize("available", [False, "false"])
def test_same_revision_true_to_false_requires_fresh_confirmation(tmp_path, available):
    index = tmp_path / "catalog.sqlite3"
    publish(index, [offer("A", available=True)])
    app = FastAPI()
    mount_quote(app, lambda: Catalog(index), tmp_path / "quotes.sqlite3", access=Access("protected", PASSWORD))
    selection = {"items": [{"offer_id": "A", "quantity": 2}]}
    with TestClient(app) as client:
        client.get(PREFIX + "/access").raise_for_status()
        priced = client.post(PREFIX + "/preview", json=selection).raise_for_status().json()
        assert priced["status"] == "draft_ready"
        assert priced["lines"][0]["available"] is True
        assert priced["lines"][0]["amount"] == "199.98"
        assert priced["known_subtotals"] == {"RUB": "199.98"}
        request = {
            **selection, "request_id": str(uuid4()), "confirmed": True,
            "confirmation": priced["confirmation"],
        }
        publish(index, [offer("A", available=available)])
        stale = client.post(PREFIX + "/confirm", json=request)
        assert stale.status_code == 409
        assert "Обновите предпросмотр" in stale.json()["detail"]

        blocked = client.post(PREFIX + "/preview", json=selection).raise_for_status().json()
        assert blocked["status"] == "needs_manager"
        assert blocked["known_subtotals"] == {}
        assert blocked["lines"][0]["available"] is False
        assert blocked["lines"][0]["price"] is None and blocked["lines"][0]["amount"] is None
        assert blocked["manager_question"] == [{"offer_id": "A", "fields": ["доступность позиции"]}]
        request["confirmation"] = blocked["confirmation"]
        created = client.post(PREFIX + "/confirm", json=request).raise_for_status().json()
        assert created["status"] == "needs_manager" and created["known_subtotals"] == {}
        assert created["lines"][0]["price"] is None and created["lines"][0]["amount"] is None
        assert client.post(PREFIX + "/confirm", json=request).raise_for_status().json() == created
        reused = {**request, "request_id": str(uuid4())}
        assert client.post(PREFIX + "/confirm", json=reused).status_code == 409
        publish(index, [offer("A", available=True)])
        assert client.post(PREFIX + "/confirm", json=request).raise_for_status().json() == created
