from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from backend.softline.api import contest_profile
from backend.softline.index import build_index


@pytest.fixture
def client(tmp_path, monkeypatch):
    index = tmp_path / "catalog.sqlite3"
    build_index(index, [{
        "offer_id": "office-home", "name": "Microsoft Office для дома — новая лицензия на 1 ПК",
        "available": True, "url": "https://store.softline.ru/test/office-home",
        "attrs": {"Тип лицензии": "Новая лицензия", "Операционная система": "Windows"},
    }], revision="synthetic-office")
    monkeypatch.setenv("IK5_SOFTLINE_INDEX", str(index))
    monkeypatch.setenv("IK5_SOFTLINE_JOURNAL_DB", str(tmp_path / "journal.sqlite3"))
    monkeypatch.setenv("IK5_SOFTLINE_JOURNAL", "1")
    monkeypatch.setenv("IK5_SOFTLINE_SESSION_CONTINUATION", "1")
    monkeypatch.setenv("IK5_MANAGER_PASSWORD", "office-test-password")
    for key in ("IK5_SOFTLINE_MODEL", "IK5_SOFTLINE_AGENT", "IK5_SOFTLINE_SNAPSHOT_DIR"):
        monkeypatch.delenv(key, raising=False)
    with TestClient(contest_profile(tmp_path)) as browser:
        browser.get("/api/softline/journal/bootstrap").raise_for_status()
        yield browser


def send(client, message, session, state=None):
    return client.post("/api/softline/consult", json={
        "message": message, "session_id": session, "request_id": str(uuid4()), "state": state,
    }).raise_for_status().json()


def test_office_actions_address_one_missing_condition_and_resume(client):
    session = str(uuid4())
    first = send(client, "Нужен Microsoft Office", session)
    assert first["answer"].count("?") == 1
    assert [choice["message"] for choice in first["actions"]] == ["Windows", "macOS"]
    second = send(client, first["actions"][0]["message"], session, first["state"])
    assert second["answer"].count("?") == 1
    assert [choice["message"] for choice in second["actions"]] == ["Для дома", "Для организации"]
    restored = client.get(f"/api/softline/journal/sessions/{session}/continuation").raise_for_status().json()
    assert restored["actions"] == second["actions"]
    assert restored["event_id"] == second["journal"]["event_id"]
    third = send(client, restored["actions"][0]["message"], session, restored["state"])
    assert third["answer"] == "На сколько устройств нужна лицензия?"
    result = send(client, third["actions"][0]["message"], session, third["state"])
    assert result["status"] == "results"
    assert [offer["offer_id"] for offer in result["offers"]] == ["office-home"]


def test_office_accepts_multiple_typed_details_and_preserves_explicit_product_change(client):
    session = str(uuid4())
    first = send(client, "Нужен Microsoft Office", session)
    result = send(client, "Windows, для дома на 1 ПК", session, first["state"])
    assert [offer["offer_id"] for offer in result["offers"]] == ["office-home"]
    result = send(client, "Для организации, macOS, 7 устройств", session, first["state"])
    assert result["state"]["clarification"] == "office_family"
    assert "редакцию" in result["answer"] and not result["offers"] and not result.get("actions")
    result = send(client, "Нужен Windows Server", session, first["state"])
    assert result["state"]["clarification"] != "office_family"


def test_bare_count_only_answers_a_pending_device_question(client):
    session = str(uuid4())
    first = send(client, "Нужен Microsoft Office", session)
    unrelated = send(client, "7", session, first["state"])
    assert "7 устройств" not in unrelated["state"]["requirements"]
    device = send(client, "Нужен Microsoft Office для дома под Windows", session)
    assert device["answer"] == "На сколько устройств нужна лицензия?"
    result = send(client, "7", session, device["state"])
    assert "7 устройств" in result["state"]["requirements"] and not result["offers"]
    result = send(client, "1", session, device["state"])
    assert [offer["offer_id"] for offer in result["offers"]] == ["office-home"]
