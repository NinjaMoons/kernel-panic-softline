from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

from fastapi.testclient import TestClient

from backend.access import CLIENT_COOKIE
from backend.softline.api import contest_profile
from backend.softline.document_sources import REVISION, anchor_for
from backend.softline.index import build_index
from backend.softline.journal import ConsultationJournal
from backend.softline.manager_case import ManagerCases
from backend.support_workflow.models import OperatorCommand
from backend.support_workflow.resolver import RevisionConflict


JOURNAL = "/api/softline/journal"
CONSULT = "/api/softline/consult"
QUOTE = "/api/softline/quote"
PASSWORD = "fixture-review-password"


def test_manager_reply_returns_to_the_same_client_and_stays_personal(monkeypatch, tmp_path):
    index = tmp_path / "index.sqlite3"
    journal_path = tmp_path / "journal.sqlite3"
    build_index(index, [{
        "offer_id": "A", "name": "Лицензия A", "price": "100.00", "currency": "RUR",
        "url": "https://store.softline.ru/a",
    }], revision="reply-1")
    monkeypatch.setenv("IK5_SOFTLINE_INDEX", str(index))
    monkeypatch.setenv("IK5_SOFTLINE_JOURNAL", "1")
    monkeypatch.setenv("IK5_SOFTLINE_JOURNAL_DB", str(journal_path))
    monkeypatch.setenv("IK5_SOFTLINE_QUOTE", "1")
    monkeypatch.setenv("IK5_MANAGER_PASSWORD", PASSWORD)
    monkeypatch.delenv("IK5_SOFTLINE_KNOWLEDGE", raising=False)
    monkeypatch.delenv("IK5_SOFTLINE_SNAPSHOT_DIR", raising=False)
    monkeypatch.delenv("IK5_SOFTLINE_MODEL", raising=False)
    app = contest_profile(tmp_path)
    session = str(uuid4())
    with TestClient(app) as buyer, TestClient(app) as manager, TestClient(app) as stranger:
        buyer.get(JOURNAL + "/bootstrap").raise_for_status()
        stranger.get(JOURNAL + "/bootstrap").raise_for_status()
        handoff = buyer.post(CONSULT, json={
            "message": "Нужна отсрочка платежа", "session_id": session, "request_id": str(uuid4()),
        }).raise_for_status().json()
        assert handoff["journal"]["manager_request"] is True
        manager.post(QUOTE + "/manager/login", json={"password": PASSWORD}).raise_for_status()
        event = manager.get(JOURNAL + "/manager/recent").json()[0]
        assert event["outcome"] == "manager_request"
        card = manager.get(f"{JOURNAL}/manager/cases/{event['event_id']}").raise_for_status().json()
        assert card["revision"] == 0 and card["zero_touch"] is False and card["prepared_answer"] is None
        command = {
            "request_id": str(uuid4()), "revision": card["revision"], "action": "reply",
            "text": "Для этого диалога отсрочка 10 дней. Сумма 100 руб остаётся только здесь.",
        }
        posted = manager.post(
            f"{JOURNAL}/manager/cases/{event['event_id']}/operator", json=command,
        ).raise_for_status().json()
        assert posted["replayed"] is False and posted["human_actions"] == 1 and posted["zero_touch"] is False
        assert posted["active_seconds"] is None and posted["waiting_seconds"] >= 0
        replay = manager.post(
            f"{JOURNAL}/manager/cases/{event['event_id']}/operator", json=command,
        ).raise_for_status().json()
        assert replay["replayed"] is True and replay["event_id"] == posted["event_id"]
        assert replay["human_actions"] == 1
        restored = buyer.get(f"{JOURNAL}/sessions/{session}").raise_for_status().json()
        reply = next(item for item in restored if item["outcome"] == "manager_reply")
        assert reply["answer"] == command["text"]
        assert reply["reply_to_event_id"] == handoff["journal"]["event_id"]
        assert reply["actor_role"] == "manager" and reply["addressee_session_id"] == session
        hidden = stranger.get(f"{JOURNAL}/sessions/{session}").raise_for_status().json()
        assert all(item.get("answer") != command["text"] for item in hidden)
        buyer.post(CONSULT, json={
            "message": "Нужна отсрочка на другой срок", "session_id": session, "request_id": str(uuid4()),
        }).raise_for_status()
        stale = {**command, "request_id": str(uuid4()), "text": "Старый ответ уже не подходит к новым требованиям."}
        assert manager.post(
            f"{JOURNAL}/manager/cases/{event['event_id']}/operator", json=stale,
        ).status_code == 409
        cookie = buyer.cookies.get(CLIENT_COOKIE)

    restarted = contest_profile(tmp_path)
    with TestClient(restarted) as buyer, TestClient(restarted) as other:
        buyer.cookies.set(CLIENT_COOKIE, cookie)
        buyer.get(JOURNAL + "/bootstrap").raise_for_status()
        restored = buyer.get(f"{JOURNAL}/sessions/{session}").raise_for_status().json()
        assert any("10 дней" in (item.get("answer") or "") for item in restored)
        other.get(JOURNAL + "/bootstrap").raise_for_status()
        personal = other.post(CONSULT, json={
            "message": "Нужна отсрочка платежа", "session_id": str(uuid4()), "request_id": str(uuid4()),
        }).raise_for_status().json()
        assert "10 дней" not in personal["answer"] and "100 руб" not in personal["answer"]


def test_changed_document_blocks_repeating_the_old_conclusion(tmp_path):
    journal = ConsultationJournal(tmp_path / "journal.sqlite3")
    anchor = anchor_for("commercial", "activation")
    event = journal.record("ab" * 32, uuid4(), uuid4(), "Когда активируется коммерческая подписка?", {
        "path": "C", "status": "unknown", "answer": anchor.value,
        "sources": [{"url": anchor.evidence.url, "revision": "docs.softline.com/subscriptions@old"}],
    }, outcome="manager_request")
    cases = ManagerCases(journal)
    case_id = UUID(event["event_id"])
    card = cases.open(case_id)
    assert card["document_status"] == "recheck" and card["prepared_answer"] is None
    try:
        cases.reply(case_id, OperatorCommand(
            request_id=uuid4(), revision=card["revision"], action="reply", text=anchor.value,
        ))
    except RevisionConflict as error:
        assert "документ" in str(error).casefold()
    else:
        raise AssertionError("stale document conclusion was accepted")
    fresh = cases.reply(case_id, OperatorCommand(
        request_id=uuid4(), revision=card["revision"], action="reply",
        text="Проверьте актуальную страницу справки перед ответом клиенту.",
    ))
    assert fresh["zero_touch"] is False and "Проверьте актуальную" in fresh["answer"]
    assert anchor.evidence.revision == REVISION


def test_personal_clusters_follow_the_lease_and_leave_with_the_session(tmp_path):
    class Clock:
        def __init__(self):
            self.value = datetime(2026, 11, 27, tzinfo=timezone.utc)

        def __call__(self):
            return self.value.isoformat()

        def advance(self, seconds):
            self.value += timedelta(seconds=seconds)

    clock = Clock()
    journal = ConsultationJournal(tmp_path / "journal.sqlite3", clock=clock, memory_idle_seconds=1)
    owner, session = "cd" * 32, uuid4()
    journal.record(owner, session, uuid4(), "Какой срок у артикула AC-1?", {
        "path": "A", "status": "answered", "answer": "1 год", "offers": [{"offer_id": "AC-1"}],
    }, outcome="answered")
    clock.advance(1)
    job = journal.memory._claim()
    assert journal.memory._finish(job, {
        "version": 1, "turn_count": 1, "paths": {"A": 1}, "outcomes": {"answered": 1}, "pending_topics": [],
    }, clock()) == "done"
    with journal._db() as db:
        assert db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='softline_memory_cluster_sources'"
        ).fetchone() is None
    journal.record(owner, session, uuid4(), "Срок лицензии артикула AC-1 какой?", {
        "path": "A", "status": "answered", "answer": "1 год", "offers": [{"offer_id": "AC-1"}],
    }, outcome="answered")
    clock.advance(1)
    assert journal.memory.drain()["done"] == 1
    with journal._db() as db:
        stored = db.execute(
            "SELECT COUNT(*) FROM softline_memory_clusters WHERE cluster_id LIKE 'session:%'"
        ).fetchone()[0]
    assert stored >= 1
    assert journal.erase_session(owner, session) >= 1
    with journal._db() as db:
        assert db.execute(
            "SELECT COUNT(*) FROM softline_memory_clusters WHERE cluster_id LIKE 'session:%'"
        ).fetchone()[0] == 0
