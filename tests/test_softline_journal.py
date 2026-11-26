from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import sqlite3
from uuid import uuid4

import pytest

from backend.access import digest
from backend.softline.journal import ConsultationJournal, JournalConflict


OWNER = digest("synthetic owner")
OTHER = digest("different synthetic owner")


def test_records_only_redacted_visible_text_and_approved_metadata(tmp_path):
    path = tmp_path / "local-journal.sqlite3"
    journal = ConsultationJournal(path)
    session_id = uuid4()
    request_id = uuid4()
    question = (
        "Подберите продукт. Тестовый адрес buyer@example.test, звонок +7 (900) 123-45-67. "
        "Пароль: 'synthetic multi word'. Карта 4111 1111 1111 1111. "
        "Мой телефон 900-123-45-67. Пароль — synthetic-dash-password. "
        "https://fixture.example.test/?secret=link-credential\n"
        "Cookie: ssid=fake-session; next=extra-cookie\n"
        "Authorization: Bearer private-auth"
    )
    result = {
        "path": "C", "status": "answered",
        "answer": "Смотрите карточку. password synthetic-bare-password",
        "offers": [{"offer_id": "SYN-1", "name": "not-retained-fixture-card"}, {"offer_id": "broken@fixture.test"}],
        "sources": [
            {"offer_id": "SYN-1", "revision": "catalog-1", "url": "https://store.softline.ru/item/?trace=private-query"},
            {"offer_id": "SYN-1", "revision": "catalog-2", "url": "https://fixture.example.test/internal"},
        ],
        "telemetry": {
            "mode": "local_model", "retrieval_calls": 2, "elapsed_ms": 2.34567, "model": "qwen3:4b-instruct",
            "model_calls": 1, "input_tokens": None, "output_tokens": 8,
            "model_action": "inspect_offer", "model_tool": "inspect_offer",
            "provider_cost_usd": None, "prompt": "not-retained-model-prompt", "thinking": "not-retained-reasoning",
        },
        "state": {"requirements": "not-retained-full-state"},
    }
    row = journal.record(OWNER, session_id, request_id, question, result, outcome="manager_request")
    assert row["status"] == "answered" and row["outcome"] == "manager_request" and row["path"] == "C"
    assert row["offer_ids"] == ["SYN-1"]
    assert row["sources"] == [
        {"offer_id": "SYN-1", "revision": "catalog-1", "url": "https://store.softline.ru/item/"},
        {"offer_id": "SYN-1", "revision": "catalog-2", "url": None},
    ]
    assert row["telemetry"]["elapsed_ms"] == 2.346
    assert row["telemetry"]["provider_cost_usd"] is None and row["telemetry"]["input_tokens"] is None
    assert "[email]" in row["question"] and "[phone]" in row["question"] and "[number]" in row["question"]
    assert "[credential]" in row["answer"]
    assert journal.events(OWNER, session_id) == [row]
    raw = path.read_bytes()
    for private in (
        "buyer@example.test", "900) 123", "synthetic multi word", "4111 1111", "link-credential",
        "fake-session", "extra-cookie", "private-auth", "synthetic-bare-password", "private-query",
        "900-123-45-67", "synthetic-dash-password",
        "not-retained-model-prompt", "not-retained-reasoning", "not-retained-full-state", "not-retained-fixture-card",
        "fixture.example.test", OWNER,
    ):
        assert private.encode() not in raw


def test_restart_replay_and_owner_session_scope(tmp_path):
    path = tmp_path / "journal.sqlite3"
    session_id, other_session, request_id = uuid4(), uuid4(), uuid4()
    answer = {"answer": "Проверяемый ответ", "status": "answered", "telemetry": {"elapsed_ms": 30}}
    first = ConsultationJournal(path).record(OWNER, session_id, request_id, "Вопрос", answer)
    reopened = ConsultationJournal(path)
    replay = dict(answer, telemetry={"elapsed_ms": 100})
    assert reopened.record(OWNER, session_id, request_id, "Вопрос", replay) == first
    with pytest.raises(JournalConflict, match="already used"):
        reopened.record(OWNER, session_id, request_id, "Вопрос", dict(answer, answer="Другой ответ"))
    with pytest.raises(ValueError, match="server-verified owner"):
        reopened.events("untrusted-cookie", session_id)
    assert reopened.events(OTHER, session_id) == []
    assert reopened.events(OWNER, other_session) == []
    assert reopened.erase_session(OTHER, session_id) == 0
    assert reopened.erase_session(OWNER, session_id) == 1
    assert reopened.events(OWNER, session_id) == []


def test_retention_caps_and_releases_expired_request(tmp_path):
    current = datetime(2026, 11, 26, tzinfo=timezone.utc)
    session_id, request_id = uuid4(), uuid4()
    journal = ConsultationJournal(tmp_path / "journal.sqlite3", retention_days=1, max_entries=2,
                                  clock=lambda: current.isoformat())
    oldest = journal.record(OWNER, session_id, request_id, "Первый")
    current += timedelta(hours=2)
    kept = journal.record(OWNER, session_id, uuid4(), "Второй")
    newest = journal.record(OWNER, session_id, uuid4(), "Третий")
    assert journal.events(OWNER, session_id) == [newest, kept]
    current += timedelta(days=2)
    assert journal.events(OWNER, session_id) == []
    assert journal.purge() == 2
    repeated = journal.record(OWNER, session_id, request_id, "Снова")
    assert repeated["event_id"] != oldest["event_id"]
    assert journal.events(OWNER, session_id) == [repeated]


def test_fallback_error_and_payload_bound(tmp_path):
    journal = ConsultationJournal(tmp_path / "journal.sqlite3")
    session_id = uuid4()
    fallback = journal.record(
        OWNER, session_id, uuid4(), "x" * 20_000,
        {"path": "B", "status": "clarify", "answer": "y" * 20_000, "telemetry": {"mode": "model_fallback",
         "model_calls": 1, "elapsed_ms": float("inf"), "provider_cost_usd": "not-known"}},
    )
    assert fallback["outcome"] == "fallback"
    assert len(fallback["question"]) == 2000 and len(fallback["answer"]) == 3000
    assert fallback["telemetry"]["elapsed_ms"] is None and fallback["telemetry"]["provider_cost_usd"] is None
    failed = journal.record(OWNER, session_id, uuid4(), "Повторите")
    assert failed["outcome"] == "error" and failed["answer"] is None


def test_concurrent_replay_inserts_one_event(tmp_path):
    journal = ConsultationJournal(tmp_path / "journal.sqlite3")
    session_id, request_id = uuid4(), uuid4()
    with ThreadPoolExecutor(max_workers=4) as workers:
        events = list(workers.map(
            lambda _: journal.record(OWNER, session_id, request_id, "Повтор", {"status": "clarify"}), range(4)
        ))
    assert len({row["event_id"] for row in events}) == 1
    assert journal.events(OWNER, session_id) == events[:1]


def test_erased_session_is_fenced_on_restart_and_can_expire(tmp_path):
    current = datetime(2026, 11, 26, tzinfo=timezone.utc)
    path = tmp_path / "journal.sqlite3"
    session_id, request_id = uuid4(), uuid4()
    journal = ConsultationJournal(path, retention_days=1, max_entries=1, clock=lambda: current.isoformat())

    # No event has finished yet. The first delayed write must still be fenced.
    assert journal.erase_session(OWNER, session_id) == 0
    reopened = ConsultationJournal(path, retention_days=1, max_entries=1, clock=lambda: current.isoformat())
    assert reopened.erase_session(OWNER, session_id) == 0
    with pytest.raises(JournalConflict, match="was erased"):
        reopened.record(OWNER, session_id, request_id, "Задержанная запись")
    assert reopened.events(OWNER, session_id) == []

    unaffected = reopened.record(OTHER, session_id, request_id, "Чужая сессия")
    with pytest.raises(sqlite3.OperationalError, match="at capacity"):
        reopened.erase_session(OTHER, session_id)
    assert reopened.events(OTHER, session_id) == [unaffected]
    with pytest.raises(JournalConflict, match="was erased"):
        reopened.record(OWNER, session_id, uuid4(), "Повтор после переполнения")

    current += timedelta(days=2)
    assert reopened.purge() == 1
    assert reopened.erase_session(OTHER, session_id) == 0
    later = reopened.record(OWNER, session_id, request_id, "Запись после истечения метки")
    assert reopened.events(OWNER, session_id) == [later]
