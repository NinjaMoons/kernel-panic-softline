"""Manager-only HTTP surface. The UI switch is not the security boundary."""

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from backend.access import Access
from backend.automation.center import AutomationCenter, AutomationError
from backend.store import Store


class PolicyBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    capability_id: str
    mode: str


class KillBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    engaged: bool


class CaseBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    domain: str
    text: str = Field(min_length=1, max_length=4000)
    idempotency_key: str
    inspection: dict | None = None
    sla_policy: dict | None = None


class SlaBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    subject_id: str
    idempotency_key: str
    opened_at: str
    policy: dict


class TickBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    limit: int = Field(default=8, ge=1, le=32)


def build_router(store: Store, access: Access, center: AutomationCenter | None = None) -> APIRouter:
    center = center or AutomationCenter(store)
    router = APIRouter(prefix="/api/automation", tags=["Automation Center"],
                       dependencies=[Depends(access.require_manager)])

    def call(fn):
        try:
            return fn()
        except AutomationError as exc:
            raise HTTPException(exc.status, exc.message) from exc

    @router.get("/capabilities")
    def capabilities():
        return {"items": center.capabilities()}

    @router.get("/chat-tenants")
    def chat_tenants(request: Request):
        with store.transaction() as db:
            rows = db.execute(
                """SELECT owner_hash AS tenant_id, COUNT(*) AS sessions
                   FROM session_owners GROUP BY owner_hash ORDER BY owner_hash""",
            ).fetchall()
        return {
            "current_client": access.client_owner(request),
            "items": [{"tenant_id": row["tenant_id"], "sessions": row["sessions"]} for row in rows],
        }

    @router.get("/tenants/{tenant}/health")
    def health(tenant: str):
        return call(lambda: center.health(tenant))

    @router.get("/tenants/{tenant}/jobs")
    def jobs(tenant: str):
        return {"items": call(lambda: center.list_jobs(tenant))}

    @router.get("/tenants/{tenant}/jobs/{job_id}")
    def job(tenant: str, job_id: str):
        return call(lambda: center.get_job(tenant, job_id))

    @router.get("/tenants/{tenant}/cases")
    def cases(tenant: str):
        return {"items": call(lambda: center.list_cases(tenant))}

    @router.get("/tenants/{tenant}/cases/{case_id}")
    def case(tenant: str, case_id: str):
        return call(lambda: center.get_case(tenant, case_id))

    @router.get("/tenants/{tenant}/alerts")
    def alerts(tenant: str):
        return {"items": call(lambda: center.list_alerts(tenant))}

    @router.get("/tenants/{tenant}/audit")
    def audit(tenant: str):
        return {"items": call(lambda: center.audit(tenant))}

    @router.post("/tenants/{tenant}/policy")
    def policy(tenant: str, body: PolicyBody):
        return call(lambda: center.set_policy(tenant, body.capability_id, body.mode))

    @router.post("/tenants/{tenant}/kill")
    def kill(tenant: str, body: KillBody):
        return call(lambda: center.set_kill(tenant, body.engaged))

    @router.post("/tenants/{tenant}/cases")
    def submit(tenant: str, body: CaseBody):
        return call(lambda: center.submit_case(
            tenant, body.domain, body.text, body.idempotency_key,
            inspection=body.inspection, sla_policy=body.sla_policy,
        ))

    @router.post("/tenants/{tenant}/sla")
    def sla(tenant: str, body: SlaBody):
        return call(lambda: center.watch_sla(
            tenant, body.subject_id, body.policy, body.opened_at, body.idempotency_key,
        ))

    @router.post("/worker/tick")
    def tick(body: TickBody):
        return call(lambda: center.tick(body.limit))

    return router
