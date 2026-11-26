"""Policy, durable jobs and the only writer for automation state."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
import json
import logging
import sqlite3
from uuid import uuid4

from backend.automation.capabilities import HANDLERS
from backend.automation.extract import classify_domain
from backend.automation.clock import Clock, iso
from backend.automation.registry import BY_ID, FORBIDDEN_ACTIONS, allowed_actions
from backend.automation.schema import ensure_schema
from backend.store import Store


MODES = frozenset({"OFF", "ASSIST", "AUTO"})
TENANT = __import__("re").compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
KEY = __import__("re").compile(r"^[A-Za-z0-9_.:-]{1,80}$")


log = logging.getLogger(__name__)


class AutomationError(Exception):
    def __init__(self, status: int, message: str):
        self.status = status
        self.message = message
        super().__init__(message)


@dataclass
class StepContext:
    mode: str
    now: datetime
    reviewer: object
    sample_rate: float


class AutomationCenter:
    """Bounded worker over the application SQLite file.

    The worker does not run while the process is stopped. OFF and the kill
    switch drop results before they are written.
    """

    def __init__(
        self,
        store: Store,
        clock: Clock | None = None,
        handlers: dict | None = None,
        *,
        lease_seconds: int = 30,
        max_attempts: int = 3,
        reviewer=None,
        sample_rate: float = 0.0,
    ):
        self.store = store
        self.clock = clock or Clock()
        self.handlers = dict(HANDLERS if handlers is None else handlers)
        self.lease_seconds = lease_seconds
        self.max_attempts = max_attempts
        self.reviewer = reviewer
        self.sample_rate = sample_rate
        self.gateway = None
        self.owner = str(uuid4())
        self._ready = False

    def ensure(self) -> None:
        if not self._ready:
            ensure_schema(self.store)
            self._ready = True

    def capabilities(self) -> list[dict]:
        return [item.public() for item in BY_ID.values()]

    def set_policy(self, tenant: str, capability_id: str, mode: str, actor: str = "manager") -> dict:
        self._tenant(tenant)
        if capability_id not in BY_ID:
            raise AutomationError(404, "Такой возможности нет.")
        if mode not in MODES:
            raise AutomationError(422, "Режим должен быть OFF, ASSIST или AUTO.")
        self.ensure()
        now = self.clock.iso()
        with self.store.transaction(write=True) as db:
            self._touch(db, tenant, now)
            if mode == "OFF":
                self._bump(db, tenant, capability_id)
                self._cancel_open(db, tenant, capability_id, now, "capability_off")
            db.execute(
                """INSERT INTO automation_policy (tenant_id, capability_id, mode, actor, updated_at)
                   VALUES (?,?,?,?,?)
                   ON CONFLICT(tenant_id, capability_id) DO UPDATE SET
                     mode=excluded.mode, actor=excluded.actor, updated_at=excluded.updated_at""",
                (tenant, capability_id, mode, actor, now),
            )
            self._audit(db, tenant, capability_id, actor, f"mode:{mode}", now)
        return {"tenant_id": tenant, "capability_id": capability_id, "mode": mode,
                "effective": self.effective(tenant, capability_id)}

    def set_kill(self, tenant: str, engaged: bool, actor: str = "manager") -> dict:
        self._tenant(tenant)
        self.ensure()
        now = self.clock.iso()
        with self.store.transaction(write=True) as db:
            self._touch(db, tenant, now)
            db.execute("UPDATE automation_control SET kill=?, updated_at=? WHERE tenant_id=?",
                       (1 if engaged else 0, now, tenant))
            if engaged:
                for capability_id in BY_ID:
                    self._bump(db, tenant, capability_id)
                self._cancel_open(db, tenant, None, now, "kill_switch")
            self._audit(db, tenant, "*", actor, "kill_on" if engaged else "kill_off", now)
        return {"tenant_id": tenant, "kill": engaged}

    def effective(self, tenant: str, capability_id: str) -> str:
        self.ensure()
        with self.store.transaction() as db:
            return self._effective(db, tenant, capability_id)

    def submit_case(
        self,
        tenant: str,
        domain: str,
        text: str,
        idempotency_key: str,
        *,
        inspection: dict | None = None,
        sla_policy: dict | None = None,
    ) -> dict:
        self._tenant(tenant)
        self._key(idempotency_key)
        if domain not in {"goods", "service"}:
            raise AutomationError(422, "Домен должен быть goods или service.")
        if not isinstance(text, str) or not text.strip() or len(text) > 4000:
            raise AutomationError(422, "Текст обращения пустой или длиннее 4000 символов.")
        inspection = _inspection(inspection)
        policy = _policy(sla_policy)
        self.ensure()
        now = self.clock.iso()
        with self.store.transaction(write=True) as db:
            return self._open_case(
                db, tenant, domain, text, idempotency_key, inspection, policy, now, actor="manager",
            )

    def note_customer_message(self, db, session_id: str, message_id: int, text: str) -> dict:
        """Queue intake for a persisted customer message. Tenant is the session owner.

        Must run on the caller's write transaction. A failure rolls back only the
        automation savepoint, so the chat message itself still commits.
        """
        if not self._ready or not isinstance(text, str) or not text.strip():
            return {"accepted": False, "reason": "unavailable"}
        db.execute("SAVEPOINT automation_chat")
        try:
            owner = db.execute(
                "SELECT owner_hash FROM session_owners WHERE session_id=?",
                (session_id,),
            ).fetchone()
            if owner is None or TENANT.fullmatch(owner["owner_hash"]) is None:
                db.execute("RELEASE SAVEPOINT automation_chat")
                return {"accepted": False, "reason": "no_owner"}
            session = db.execute(
                "SELECT revision, quote_version FROM sessions WHERE id=?",
                (session_id,),
            ).fetchone()
            sources = ["session_owner"]
            server_total = None
            if session is not None and session["quote_version"] is not None:
                quote = db.execute(
                    "SELECT payload FROM quotes WHERE session_id=? AND version=?",
                    (session_id, session["quote_version"]),
                ).fetchone()
                if quote is not None:
                    server_total = json.loads(quote["payload"]).get("total")
                    sources.append("server_quote")
            inspection = _inspection({
                "sources": sources,
                "server_total": server_total,
                "current_revision": session["revision"] if session is not None else None,
            })
            result = self._open_case(
                db, owner["owner_hash"], classify_domain(text), text,
                f"chat:{session_id}:{message_id}", inspection, None, self.clock.iso(),
                actor="chat",
            )
            db.execute("RELEASE SAVEPOINT automation_chat")
            return result
        except Exception:
            log.exception("automation chat hook failed for session %s", session_id)
            db.execute("ROLLBACK TO SAVEPOINT automation_chat")
            db.execute("RELEASE SAVEPOINT automation_chat")
            return {"accepted": False, "reason": "unavailable"}

    def _open_case(
        self, db, tenant: str, domain: str, text: str, idempotency_key: str,
        inspection: dict | None, policy: dict | None, now: str, *, actor: str,
    ) -> dict:
        self._touch(db, tenant, now)
        existing = db.execute(
            "SELECT * FROM automation_cases WHERE tenant_id=? AND idempotency_key=?",
            (tenant, idempotency_key),
        ).fetchone()
        if existing is not None:
            return {"accepted": True, "created": False, "case": _case_view(existing)}
        if self._killed(db, tenant) or self._effective(db, tenant, "smart_intake") == "OFF":
            self._audit(db, tenant, "smart_intake", actor, "submit_rejected_off", now)
            return {"accepted": False, "created": False, "reason": "off", "case": None}
        case_id = str(uuid4())
        chain = [
            capability_id for capability_id in (
                "smart_intake", "quality_inspector", "workflow_autopilot",
            )
            if self._effective(db, tenant, capability_id) != "OFF"
        ]
        if policy is not None and self._effective(db, tenant, "sla_watchdog") != "OFF":
            chain.append("sla_watchdog")
        if not chain:
            self._audit(db, tenant, "smart_intake", actor, "submit_rejected_off", now)
            return {"accepted": False, "created": False, "reason": "off", "case": None}
        db.execute(
            """INSERT INTO automation_cases
               (tenant_id, case_id, idempotency_key, domain, state, next_action, reason,
                body, facts, facts_effect, quality, suggestion, sla, created_at, updated_at)
               VALUES (?,?,?,?, 'received', '', '', ?, '{}', 'none', '{}', '{}', '{}', ?, ?)""",
            (tenant, case_id, idempotency_key, domain, text, now, now),
        )
        payload = {
            "case_id": case_id,
            "tenant_id": tenant,
            "domain": domain,
            "text": text,
            "inspection": inspection,
            "sla_policy": policy,
            "opened_at": now,
            "subject_id": case_id,
            "state": "received",
            "rest": chain[1:],
        }
        self._enqueue(db, tenant, chain[0], f"{case_id}:{chain[0]}", payload, now)
        self._audit(db, tenant, chain[0], actor, "case_accepted", now)
        row = db.execute(
            "SELECT * FROM automation_cases WHERE tenant_id=? AND case_id=?",
            (tenant, case_id),
        ).fetchone()
        return {"accepted": True, "created": True, "case": _case_view(row)}

    def watch_sla(self, tenant: str, subject_id: str, policy: dict, opened_at: str, idempotency_key: str) -> dict:
        self._tenant(tenant)
        self._key(subject_id)
        self._key(idempotency_key)
        parsed = _policy(policy)
        if parsed is None:
            return {"accepted": False, "reason": "sla_unspecified", "job": None}
        opened = _opened(opened_at)
        self.ensure()
        now = self.clock.iso()
        with self.store.transaction(write=True) as db:
            self._touch(db, tenant, now)
            if self._killed(db, tenant) or self._effective(db, tenant, "sla_watchdog") == "OFF":
                self._audit(db, tenant, "sla_watchdog", "manager", "watch_rejected_off", now)
                return {"accepted": False, "reason": "off", "job": None}
            payload = {
                "subject_id": subject_id,
                "sla_policy": parsed,
                "opened_at": iso(opened),
                "rest": [],
            }
            job, created = self._enqueue(db, tenant, "sla_watchdog", idempotency_key, payload, now)
        return {"accepted": True, "created": created, "job_id": job["id"]}

    def tick(self, limit: int = 8) -> dict:
        if not 1 <= limit <= 32:
            raise AutomationError(422, "Лимит шага должен быть от 1 до 32.")
        self.ensure()
        self._recover()
        processed = []
        for _ in range(limit):
            job = self._claim()
            if job is None:
                break
            processed.append(self._run(job))
        return {"processed": processed, "count": len(processed)}

    def list_jobs(self, tenant: str) -> list[dict]:
        self._tenant(tenant)
        self.ensure()
        with self.store.transaction() as db:
            rows = db.execute(
                """SELECT id, capability_id, status, attempts, max_attempts, result, created_at, updated_at
                   FROM automation_jobs WHERE tenant_id=? ORDER BY created_at, id""",
                (tenant,),
            ).fetchall()
            return [_job_public(row) for row in rows]

    def get_job(self, tenant: str, job_id: str) -> dict:
        self._tenant(tenant)
        self.ensure()
        with self.store.transaction() as db:
            row = db.execute(
                "SELECT * FROM automation_jobs WHERE tenant_id=? AND id=?",
                (tenant, job_id),
            ).fetchone()
            if row is None:
                raise AutomationError(404, "Работа не найдена.")
            return _job_public(row)

    def list_cases(self, tenant: str) -> list[dict]:
        self._tenant(tenant)
        self.ensure()
        with self.store.transaction() as db:
            rows = db.execute(
                """SELECT * FROM automation_cases
                   WHERE tenant_id=? ORDER BY created_at, case_id""",
                (tenant,),
            ).fetchall()
            return [_case_view(row) for row in rows]

    def get_case(self, tenant: str, case_id: str) -> dict:
        self._tenant(tenant)
        self.ensure()
        with self.store.transaction() as db:
            row = db.execute(
                "SELECT * FROM automation_cases WHERE tenant_id=? AND case_id=?",
                (tenant, case_id),
            ).fetchone()
            if row is None:
                raise AutomationError(404, "Обращение не найдено.")
            return _case_view(row)

    def list_alerts(self, tenant: str) -> list[dict]:
        self._tenant(tenant)
        self.ensure()
        with self.store.transaction() as db:
            rows = db.execute(
                """SELECT id, subject_id, dedupe_key, status, body, created_at
                   FROM automation_alerts WHERE tenant_id=? ORDER BY created_at, id""",
                (tenant,),
            ).fetchall()
            return [dict(row) for row in rows]

    def audit(self, tenant: str) -> list[dict]:
        self._tenant(tenant)
        self.ensure()
        with self.store.transaction() as db:
            rows = db.execute(
                """SELECT capability_id, actor, change, created_at
                   FROM automation_audit WHERE tenant_id=? ORDER BY id""",
                (tenant,),
            ).fetchall()
            return [dict(row) for row in rows]

    def health(self, tenant: str) -> dict:
        self._tenant(tenant)
        self.ensure()
        usage = self.usage(tenant)
        with self.store.transaction() as db:
            control = db.execute(
                "SELECT kill FROM automation_control WHERE tenant_id=?", (tenant,),
            ).fetchone()
            modes = [
                {
                    "id": capability_id,
                    "configured": self._configured(db, tenant, capability_id),
                    "effective": self._effective(db, tenant, capability_id),
                }
                for capability_id in BY_ID
            ]
            killed = bool(control["kill"]) if control else False
        return {
            "tenant_id": tenant,
            "kill": killed,
            "worker": "in_process",
            "queued": usage["queued"],
            "leased": usage["leased"],
            "capabilities": modes,
            "model_calls": usage["model_calls"],
            "estimated_cost_usd": usage["estimated_cost_usd"],
            "adapters": {"email": "disabled", "crm": "disabled", "paid_model": "not_used"},
        }

    def usage(self, tenant: str) -> dict:
        self.ensure()
        with self.store.transaction() as db:
            jobs = db.execute(
                "SELECT capability_id, status, result FROM automation_jobs WHERE tenant_id=?",
                (tenant,),
            ).fetchall()
            alerts = db.execute(
                "SELECT COUNT(*) AS n FROM automation_alerts WHERE tenant_id=? AND status='open'",
                (tenant,),
            ).fetchone()["n"]
            calls = Decimal(0)
            cost = Decimal(0)
            by_status: dict[str, int] = {}
            for row in jobs:
                by_status[row["status"]] = by_status.get(row["status"], 0) + 1
                if not row["result"]:
                    continue
                body = json.loads(row["result"])
                calls += body.get("model_calls") or 0
                cost += Decimal(str(body.get("estimated_cost_usd") or "0"))
            return {
                "jobs": len(jobs),
                "queued": by_status.get("queued", 0),
                "leased": by_status.get("leased", 0),
                "model_calls": int(calls),
                "estimated_cost_usd": f"{cost:f}",
                "open_alerts": alerts,
            }

    def enqueue_job(self, tenant: str, capability_id: str, idempotency_key: str, payload: dict) -> dict:
        """Queue one capability step. Used by the SLA watcher and by tests of fencing."""
        self._tenant(tenant)
        self._key(idempotency_key)
        if capability_id not in self.handlers and capability_id not in BY_ID:
            raise AutomationError(404, "Такой возможности нет.")
        self.ensure()
        now = self.clock.iso()
        with self.store.transaction(write=True) as db:
            self._touch(db, tenant, now)
            if self._killed(db, tenant) or self._effective(db, tenant, capability_id) == "OFF":
                return {"accepted": False, "reason": "off", "job": None}
            job, created = self._enqueue(db, tenant, capability_id, idempotency_key, payload, now)
        return {"accepted": True, "created": created, "job_id": job["id"]}

    def _run(self, job: dict) -> dict:
        payload = json.loads(job["payload"])
        mode = self.effective(job["tenant_id"], job["capability_id"])
        if mode == "OFF":
            self._finish_cancel(job, "capability_off")
            return {"id": job["id"], "status": "cancelled", "reason": "capability_off"}
        handler = self.handlers.get(job["capability_id"])
        if handler is None:
            self._finish_cancel(job, "unknown_capability")
            return {"id": job["id"], "status": "cancelled", "reason": "unknown_capability"}
        ctx = StepContext(mode, self.clock.now(), self.reviewer, self.sample_rate)
        try:
            result = handler(payload, ctx)
        except Exception as exc:
            status = self._fail(job, exc.__class__.__name__)
            return {"id": job["id"], "status": status, "reason": exc.__class__.__name__}
        return self._commit(job, payload, result, mode)

    def _commit(self, job: dict, payload: dict, result: dict, mode_at_start: str) -> dict:
        now = self.clock.iso()
        with self.store.transaction(write=True) as db:
            current = db.execute("SELECT * FROM automation_jobs WHERE id=?", (job["id"],)).fetchone()
            if current is None or current["status"] != "leased" or current["lease_owner"] != self.owner:
                return {"id": job["id"], "status": "cancelled", "reason": "lost_lease"}
            mode = self._effective(db, job["tenant_id"], job["capability_id"])
            fence = self._fence(db, job["tenant_id"], job["capability_id"])
            if mode == "OFF" or fence != job["fence"]:
                self._mark(db, job["id"], "cancelled", {"reason": "fenced", "model_calls": 0,
                                                        "estimated_cost_usd": "0"}, now)
                return {"id": job["id"], "status": "cancelled", "reason": "fenced"}
            if mode != mode_at_start:
                ctx = StepContext(mode, self.clock.now(), self.reviewer, self.sample_rate)
                result = self.handlers[job["capability_id"]](payload, ctx)
            denied = _denied(job["capability_id"], result.get("actions") or [])
            calls = int(result.get("model_calls") or 0)
            if denied or (calls and mode != "AUTO"):
                reason = "policy_denied" if denied else "model_not_allowed"
                self._mark(db, job["id"], "cancelled", {
                    "reason": reason, "model_calls": 0, "estimated_cost_usd": "0", "actions": result.get("actions"),
                }, now)
                return {"id": job["id"], "status": "cancelled", "reason": reason}
            if not _safe_patch(result.get("case_patch") or {}, mode):
                self._mark(db, job["id"], "cancelled", {
                    "reason": "policy_denied", "model_calls": 0, "estimated_cost_usd": "0",
                }, now)
                return {"id": job["id"], "status": "cancelled", "reason": "policy_denied"}
            self._apply(db, job["tenant_id"], payload, result, mode, now)
            patch = result.get("case_patch") or {}
            stored = {
                "actions": result.get("actions") or [],
                "model_calls": calls,
                "estimated_cost_usd": str(result.get("estimated_cost_usd") or "0"),
                "effect": "recorded" if mode == "AUTO" else "draft",
                "summary": {
                    "state": patch.get("state"),
                    "next_action": patch.get("next_action") or (patch.get("suggestion") or {}).get("next_action"),
                    "sla": (patch.get("sla") or {}).get("status"),
                    "findings": [item.get("code") for item in ((patch.get("quality") or {}).get("findings") or [])],
                },
            }
            self._mark(db, job["id"], "succeeded", stored, now)
            self._enqueue_followups(db, job["tenant_id"], result.get("followups") or [], now)
        return {"id": job["id"], "status": "succeeded", "effect": stored["effect"]}

    def _apply(self, db, tenant: str, payload: dict, result: dict, mode: str, now: str) -> None:
        case_id = payload.get("case_id")
        patch = result.get("case_patch") or {}
        if case_id and patch:
            row = db.execute(
                "SELECT * FROM automation_cases WHERE tenant_id=? AND case_id=?",
                (tenant, case_id),
            ).fetchone()
            if row is not None:
                facts = json.loads(row["facts"])
                quality = json.loads(row["quality"])
                suggestion = json.loads(row["suggestion"])
                sla = json.loads(row["sla"])
                state, action, reason = row["state"], row["next_action"], row["reason"]
                facts_effect = row["facts_effect"]
                if "facts" in patch:
                    facts = patch["facts"]
                    facts_effect = patch.get("facts_effect") or facts_effect
                if "quality" in patch:
                    quality = patch["quality"]
                if "sla" in patch:
                    sla = patch["sla"]
                if patch.get("suggestion"):
                    suggestion = {**suggestion, **patch["suggestion"]}
                if mode == "AUTO":
                    state = patch.get("state", state)
                    action = patch.get("next_action", action)
                    reason = patch.get("reason", reason)
                db.execute(
                    """UPDATE automation_cases
                       SET state=?, next_action=?, reason=?, facts=?, facts_effect=?,
                           quality=?, suggestion=?, sla=?, updated_at=?
                       WHERE tenant_id=? AND case_id=?""",
                    (state, action, reason, json.dumps(facts, ensure_ascii=False), facts_effect,
                     json.dumps(quality, ensure_ascii=False), json.dumps(suggestion, ensure_ascii=False),
                     json.dumps(sla, ensure_ascii=False), now, tenant, case_id),
                )
        alert = result.get("alert")
        if alert and mode == "AUTO":
            db.execute(
                """INSERT INTO automation_alerts (id, tenant_id, subject_id, dedupe_key, status, body, created_at)
                   VALUES (?,?,?,?, 'open', ?, ?)
                   ON CONFLICT(tenant_id, dedupe_key) DO NOTHING""",
                (str(uuid4()), tenant, alert["subject_id"], alert["dedupe_key"], alert["body"], now),
            )

    def _enqueue_followups(self, db, tenant: str, followups: list[dict], now: str) -> None:
        for item in followups:
            capability_id = item["capability_id"]
            payload = item["payload"]
            if self._killed(db, tenant) or self._effective(db, tenant, capability_id) == "OFF":
                rest = list(payload.get("rest") or [])
                if rest:
                    self._enqueue_followups(db, tenant, [{
                        "capability_id": rest[0],
                        "idempotency_key": f"{payload.get('case_id') or payload.get('subject_id')}:{rest[0]}",
                        "payload": {**payload, "rest": rest[1:]},
                    }], now)
                continue
            self._enqueue(db, tenant, capability_id, item["idempotency_key"], payload, now)

    def _claim(self) -> dict | None:
        now = self.clock.now()
        now_s = iso(now)
        lease_until = iso(now + timedelta(seconds=self.lease_seconds))
        with self.store.transaction(write=True) as db:
            row = db.execute(
                """SELECT id FROM automation_jobs
                   WHERE status='queued' AND run_after<=?
                   ORDER BY created_at, id LIMIT 1""",
                (now_s,),
            ).fetchone()
            if row is None:
                return None
            updated = db.execute(
                """UPDATE automation_jobs
                   SET status='leased', attempts=attempts+1, lease_owner=?, lease_until=?, updated_at=?
                   WHERE id=? AND status='queued'""",
                (self.owner, lease_until, now_s, row["id"]),
            )
            if updated.rowcount != 1:
                return None
            claimed = db.execute("SELECT * FROM automation_jobs WHERE id=?", (row["id"],)).fetchone()
            return dict(claimed)

    def _recover(self) -> None:
        now_s = self.clock.iso()
        with self.store.transaction(write=True) as db:
            rows = db.execute(
                """SELECT * FROM automation_jobs
                   WHERE status='leased' AND lease_until<=?""",
                (now_s,),
            ).fetchall()
            for row in rows:
                if row["attempts"] >= row["max_attempts"]:
                    self._mark(db, row["id"], "dead", {
                        "reason": "lease_expired", "model_calls": 0, "estimated_cost_usd": "0",
                    }, now_s)
                else:
                    db.execute(
                        """UPDATE automation_jobs
                           SET status='queued', lease_owner=NULL, lease_until=NULL, run_after=?, updated_at=?
                           WHERE id=? AND status='leased'""",
                        (now_s, now_s, row["id"]),
                    )

    def _fail(self, job: dict, reason: str) -> str:
        now = self.clock.now()
        now_s = iso(now)
        status = "dead" if job["attempts"] >= job["max_attempts"] else "queued"
        delay = min(60, 2 ** job["attempts"])
        run_after = iso(now + timedelta(seconds=delay))
        with self.store.transaction(write=True) as db:
            current = db.execute("SELECT status, lease_owner FROM automation_jobs WHERE id=?", (job["id"],)).fetchone()
            if current is None or current["status"] != "leased" or current["lease_owner"] != self.owner:
                return "cancelled"
            if status == "dead":
                self._mark(db, job["id"], "dead", {
                    "reason": reason, "model_calls": 0, "estimated_cost_usd": "0",
                }, now_s)
            else:
                db.execute(
                    """UPDATE automation_jobs
                       SET status='queued', result=?, lease_owner=NULL, lease_until=NULL,
                           run_after=?, updated_at=?
                       WHERE id=?""",
                    (json.dumps({"reason": reason, "model_calls": 0, "estimated_cost_usd": "0"}),
                     run_after, now_s, job["id"]),
                )
        return status

    def _finish_cancel(self, job: dict, reason: str) -> None:
        now = self.clock.iso()
        with self.store.transaction(write=True) as db:
            current = db.execute("SELECT status, lease_owner FROM automation_jobs WHERE id=?", (job["id"],)).fetchone()
            if current and current["status"] == "leased" and current["lease_owner"] == self.owner:
                self._mark(db, job["id"], "cancelled", {
                    "reason": reason, "model_calls": 0, "estimated_cost_usd": "0",
                }, now)

    def _enqueue(self, db, tenant: str, capability_id: str, key: str, payload: dict, now: str):
        fence = self._fence(db, tenant, capability_id)
        job_id = str(uuid4())
        db.execute("SAVEPOINT automation_idem")
        try:
            db.execute(
                """INSERT INTO automation_jobs
                   (id, tenant_id, capability_id, idempotency_key, status, payload, result,
                    attempts, max_attempts, run_after, lease_owner, lease_until, fence,
                    created_at, updated_at)
                   VALUES (?,?,?,?, 'queued', ?, NULL, 0, ?, ?, NULL, NULL, ?, ?, ?)""",
                (job_id, tenant, capability_id, key, json.dumps(payload, ensure_ascii=False),
                 self.max_attempts, now, fence, now, now),
            )
            db.execute("RELEASE SAVEPOINT automation_idem")
            created = True
        except sqlite3.IntegrityError:
            db.execute("ROLLBACK TO SAVEPOINT automation_idem")
            db.execute("RELEASE SAVEPOINT automation_idem")
            created = False
        row = db.execute(
            """SELECT * FROM automation_jobs
               WHERE tenant_id=? AND capability_id=? AND idempotency_key=?""",
            (tenant, capability_id, key),
        ).fetchone()
        return dict(row), created

    def _effective(self, db, tenant: str, capability_id: str) -> str:
        if capability_id not in BY_ID and capability_id not in self.handlers:
            return "OFF"
        if self._killed(db, tenant):
            return "OFF"
        row = db.execute(
            "SELECT mode FROM automation_policy WHERE tenant_id=? AND capability_id=?",
            (tenant, capability_id),
        ).fetchone()
        if row is not None:
            return row["mode"]
        manifest = BY_ID.get(capability_id)
        return manifest.default_mode if manifest is not None else "OFF"

    def _configured(self, db, tenant: str, capability_id: str) -> str:
        row = db.execute(
            "SELECT mode FROM automation_policy WHERE tenant_id=? AND capability_id=?",
            (tenant, capability_id),
        ).fetchone()
        if row is not None:
            return row["mode"]
        manifest = BY_ID.get(capability_id)
        return manifest.default_mode if manifest is not None else "OFF"

    def _killed(self, db, tenant: str) -> bool:
        row = db.execute("SELECT kill FROM automation_control WHERE tenant_id=?", (tenant,)).fetchone()
        return bool(row and row["kill"])

    def _fence(self, db, tenant: str, capability_id: str) -> int:
        row = db.execute(
            "SELECT fence FROM automation_fence WHERE tenant_id=? AND capability_id=?",
            (tenant, capability_id),
        ).fetchone()
        return int(row["fence"]) if row else 0

    def _bump(self, db, tenant: str, capability_id: str) -> None:
        db.execute(
            """INSERT INTO automation_fence (tenant_id, capability_id, fence) VALUES (?,?,1)
               ON CONFLICT(tenant_id, capability_id) DO UPDATE SET fence=fence+1""",
            (tenant, capability_id),
        )

    def _cancel_open(self, db, tenant: str, capability_id: str | None, now: str, reason: str) -> None:
        query = "SELECT id FROM automation_jobs WHERE tenant_id=? AND status IN ('queued','leased')"
        args: list = [tenant]
        if capability_id is not None:
            query += " AND capability_id=?"
            args.append(capability_id)
        for row in db.execute(query, args):
            self._mark(db, row["id"], "cancelled", {
                "reason": reason, "model_calls": 0, "estimated_cost_usd": "0",
            }, now)

    def _mark(self, db, job_id: str, status: str, result: dict, now: str) -> None:
        db.execute(
            """UPDATE automation_jobs
               SET status=?, result=?, lease_owner=NULL, lease_until=NULL, updated_at=?
               WHERE id=?""",
            (status, json.dumps(result, ensure_ascii=False), now, job_id),
        )

    def _touch(self, db, tenant: str, now: str) -> None:
        db.execute(
            """INSERT INTO automation_control (tenant_id, kill, updated_at) VALUES (?,0,?)
               ON CONFLICT(tenant_id) DO NOTHING""",
            (tenant, now),
        )

    def _audit(self, db, tenant: str, capability_id: str, actor: str, change: str, now: str) -> None:
        db.execute(
            """INSERT INTO automation_audit (tenant_id, capability_id, actor, change, created_at)
               VALUES (?,?,?,?,?)""",
            (tenant, capability_id, actor, change, now),
        )

    @staticmethod
    def _tenant(tenant: str) -> None:
        if not isinstance(tenant, str) or TENANT.fullmatch(tenant) is None:
            raise AutomationError(400, "Идентификатор стенда должен быть коротким латинским именем.")

    @staticmethod
    def _key(value: str) -> None:
        if not isinstance(value, str) or KEY.fullmatch(value) is None:
            raise AutomationError(422, "Ключ идемпотентности содержит недопустимые символы.")


def _denied(capability_id: str, actions: list) -> bool:
    if not actions:
        return True
    permitted = allowed_actions(capability_id)
    return any(action in FORBIDDEN_ACTIONS or action not in permitted for action in actions)


def _safe_patch(patch: dict, mode: str) -> bool:
    if mode == "OFF":
        return False
    if mode == "ASSIST" and any(key in patch for key in ("state", "next_action")):
        return False
    return True


def _case_view(row) -> dict:
    return {
        "case_id": row["case_id"],
        "domain": row["domain"],
        "state": row["state"],
        "next_action": row["next_action"],
        "reason": row["reason"],
        "text": row["body"],
        "facts": json.loads(row["facts"]),
        "facts_effect": row["facts_effect"],
        "quality": json.loads(row["quality"]),
        "suggestion": json.loads(row["suggestion"]),
        "sla": json.loads(row["sla"]),
    }


def _job_public(row) -> dict:
    return {
        "id": row["id"],
        "capability_id": row["capability_id"],
        "status": row["status"],
        "attempts": row["attempts"],
        "max_attempts": row["max_attempts"],
        "result": json.loads(row["result"]) if row["result"] else None,
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def _inspection(raw) -> dict | None:
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise AutomationError(422, "Проверка качества должна быть объектом.")
    allowed = {"server_total", "current_revision", "approval_revision", "sources"}
    if set(raw) - allowed:
        raise AutomationError(422, "В проверке качества передано неизвестное поле.")
    sources = raw.get("sources") or []
    if not isinstance(sources, list) or any(not isinstance(item, str) or len(item) > 200 for item in sources):
        raise AutomationError(422, "Источники проверки должны быть короткими строками.")
    return {
        "server_total": raw.get("server_total"),
        "current_revision": raw.get("current_revision"),
        "approval_revision": raw.get("approval_revision"),
        "sources": sources[:8],
    }


def _policy(raw) -> dict | None:
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise AutomationError(422, "Политика SLA должна быть объектом.")
    hours = raw.get("deadline_hours")
    if isinstance(hours, bool) or not isinstance(hours, int) or not 1 <= hours <= 8760:
        raise AutomationError(422, "deadline_hours должен быть целым числом часов от 1 до 8760.")
    timezone_name = raw.get("timezone")
    if not isinstance(timezone_name, str) or not timezone_name or len(timezone_name) > 64:
        raise AutomationError(422, "Укажите часовой пояс политики SLA.")
    quiet = raw.get("quiet_hours") or {"start": "22:00", "end": "08:00"}
    if not isinstance(quiet, dict):
        raise AutomationError(422, "quiet_hours должен быть объектом со start и end.")
    start, end = quiet.get("start"), quiet.get("end")
    for value in (start, end):
        if not isinstance(value, str) or len(value) != 5 or value[2] != ":":
            raise AutomationError(422, "Тихие часы задаются как ЧЧ:ММ.")
        hour, minute = value.split(":")
        if not (hour.isdigit() and minute.isdigit() and 0 <= int(hour) <= 23 and 0 <= int(minute) <= 59):
            raise AutomationError(422, "Тихие часы задаются как ЧЧ:ММ.")
    return {
        "deadline_hours": hours,
        "timezone": timezone_name,
        "quiet_hours": {"start": start, "end": end},
    }


def _opened(value: str) -> datetime:
    if not isinstance(value, str):
        raise AutomationError(422, "opened_at должен быть ISO-временем с часовым поясом.")
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as exc:
        raise AutomationError(422, "opened_at должен быть ISO-временем с часовым поясом.") from exc
    if parsed.tzinfo is None:
        raise AutomationError(422, "opened_at должен включать часовой пояс.")
    return parsed
