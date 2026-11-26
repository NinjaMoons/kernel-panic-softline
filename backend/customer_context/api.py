"""HTTP boundary. The caller is the ik5_client cookie principal, never a header or a body field."""

import os
from pathlib import Path

from fastapi import APIRouter, FastAPI, HTTPException, Request, Response

from backend.access import Access

from .service import ContextError, ContextService


router = APIRouter(prefix="/api/context")


def _service(request: Request) -> ContextService:
    return request.app.state.context


def _actor(request: Request) -> str:
    access: Access = request.app.state.access
    owner = access.client_owner(request)
    if not owner:
        raise HTTPException(401, "Нет подтверждённой сессии клиента.")
    try:
        return _service(request).contact_for_owner(owner)
    except ContextError as error:
        raise HTTPException(error.status, error.detail) from error


def _call(action):
    try:
        return action()
    except ContextError as error:
        raise HTTPException(error.status, error.detail) from error


@router.get("/me")
def me(request: Request):
    return {"contact_id": _actor(request)}


@router.post("/organizations")
def create_organization(payload: dict, request: Request):
    actor = _actor(request)

    def action():
        org = _service(request).register_organization(payload.get("legal_name", ""), payload.get("tax_id"))
        _service(request).add_membership(actor, actor, org["id"], "account_owner")
        return org

    return _call(action)


@router.post("/contacts")
def create_contact(payload: dict, request: Request):
    _actor(request)
    return _call(lambda: _service(request).register_contact(payload.get("display_name", "")))


@router.post("/memberships")
def create_membership(payload: dict, request: Request):
    actor = _actor(request)
    return _call(lambda: _service(request).add_membership(
        actor, payload["contact_id"], payload["organization_id"], payload["role"], payload.get("branch_key", ""),
    ))


@router.post("/cases")
def create_case(payload: dict, request: Request):
    actor = _actor(request)
    return _call(lambda: _service(request).open_case(
        actor, payload["organization_id"], payload.get("title", ""), payload.get("goal"), payload.get("branch_key", ""),
    ))


@router.post("/cases/{case_id}/sessions")
def link_session(case_id: str, payload: dict, request: Request):
    actor = _actor(request)
    return _call(lambda: _service(request).link_session(actor, case_id, payload.get("session_id", "")))


@router.post("/cases/{case_id}/messages")
def create_message(case_id: str, payload: dict, request: Request):
    actor = _actor(request)
    return _call(lambda: _service(request).post_message(actor, case_id, payload.get("body", ""), payload.get("external_id")))


@router.post("/cases/{case_id}/options")
def create_options(case_id: str, payload: dict, request: Request):
    actor = _actor(request)
    return _call(lambda: _service(request).record_options(actor, case_id, payload.get("options") or []))


@router.post("/cases/{case_id}/challenges")
def create_challenge(case_id: str, payload: dict, request: Request):
    actor = _actor(request)
    issued = _call(lambda: _service(request).issue_challenge(actor, case_id, payload.get("address", "")))
    issued.pop("token", None)
    return issued


@router.post("/proposals/{proposal_id}/confirm")
def confirm(proposal_id: str, payload: dict, request: Request):
    actor = _actor(request)
    return _call(lambda: _service(request).confirm_proposal(
        actor, proposal_id, int(payload["expected_case_revision"]), payload["idempotency_key"],
    ))


@router.get("/cases/{case_id}/snapshot")
def snapshot(case_id: str, request: Request, q: str | None = None):
    actor = _actor(request)
    return _call(lambda: _service(request).snapshot(actor, case_id, q))


@router.get("/cases/{case_id}/journey")
def journey(case_id: str, request: Request):
    actor = _actor(request)
    return _call(lambda: _service(request).journey(actor, case_id))


def create_context_app(path: Path, core=None, clock=None, access: Access | None = None) -> FastAPI:
    access = access if access is not None else Access("protected", os.environ.get("IK5_MANAGER_PASSWORD", ""))
    app = FastAPI(title="Customer context")
    app.state.access = access
    app.state.context = ContextService(path, core=core, clock=clock)
    app.include_router(router)

    @app.get("/api/access")
    def access_state(request: Request, response: Response):
        return access.bootstrap(request, response)

    return app
