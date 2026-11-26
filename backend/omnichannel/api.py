"""Manager and client routes. Mail is not accepted from a JSON `from` field."""

from fastapi import APIRouter, HTTPException, Request

from backend.customer_context.service import ContextError
from backend.omnichannel.local_stand import active_sink, build_payload, public_message, require_loopback


router = APIRouter(prefix="/api/omni")


def _gateway(request: Request):
    return request.app.state.omni


def _actor(request: Request) -> str:
    access = request.app.state.access
    owner = access.client_owner(request)
    if not owner:
        raise HTTPException(401, "Нет подтверждённой сессии клиента.")
    try:
        return request.app.state.context.contact_for_owner(owner)
    except ContextError as error:
        raise HTTPException(error.status, error.detail) from error


def _manager(request: Request):
    access = request.app.state.access
    if not access.manager_authenticated(request):
        raise HTTPException(401, "Войдите как менеджер.")
    return request.app.state.context.manager_grant


def _call(action):
    try:
        return action()
    except ContextError as error:
        raise HTTPException(error.status, error.detail) from error


@router.get("/mine")
def mine(request: Request):
    access = request.app.state.access
    owner = access.client_owner(request)
    if not owner:
        raise HTTPException(401, "Нет подтверждённой сессии клиента.")
    return _gateway(request).cases_for_owner(owner)


@router.post("/cases/{case_id}/challenge")
def challenge(case_id: str, payload: dict, request: Request):
    actor = _actor(request)
    result = _call(lambda: _gateway(request).send_challenge(actor, case_id, payload.get("address", "")))
    result.pop("preview", None)
    return result


@router.get("/manager/cases")
def manager_cases(request: Request):
    grant = _manager(request)
    return _call(lambda: _gateway(request).list_cases(grant))


@router.get("/manager/cases/{case_id}")
def manager_case(case_id: str, request: Request):
    grant = _manager(request)
    return _call(lambda: _gateway(request).timeline(case_id, grant))


@router.post("/manager/cases/{case_id}/facts/{fact_id}/reject")
def reject_fact(case_id: str, fact_id: str, payload: dict, request: Request):
    grant = _manager(request)
    return _call(lambda: request.app.state.context.reject_fact(
        case_id, fact_id, int(payload["expected_revision"]), grant,
    ))


@router.post("/manager/cases/{case_id}/conflicts/{conflict_id}/resolve")
def resolve_conflict(case_id: str, conflict_id: str, payload: dict, request: Request):
    grant = _manager(request)
    return _call(lambda: request.app.state.context.resolve_conflict(
        case_id, conflict_id, payload.get("keep_fact_id", ""), grant,
    ))


@router.post("/manager/cases/{case_id}/follow-up")
def draft_followup(case_id: str, request: Request):
    grant = _manager(request)
    return _call(lambda: _gateway(request).draft_followup(case_id, grant))


@router.post("/manager/cases/{case_id}/replies")
def draft_reply(case_id: str, payload: dict, request: Request):
    grant = _manager(request)
    return _call(lambda: _gateway(request).draft_reply(
        case_id, payload.get("body", ""), grant, payload.get("in_reply_to"),
    ))


@router.post("/manager/replies/{outbox_id}/approve")
def approve_reply(outbox_id: str, request: Request):
    grant = _manager(request)
    result = _call(lambda: _gateway(request).approve_reply(outbox_id, grant))
    return result


@router.post("/manager/replies/{outbox_id}/retry")
def retry_reply(outbox_id: str, request: Request):
    grant = _manager(request)
    return _call(lambda: _gateway(request).retry(outbox_id, grant))


@router.get("/local/status")
def local_smtp_status(request: Request):
    require_loopback(request)
    sink = getattr(request.app.state, "smtp", None)
    port = int(getattr(sink, "port", 0) or 0)
    host = getattr(sink, "host", "127.0.0.1") if sink is not None else "127.0.0.1"
    return {
        "enabled": port > 0,
        "host": host,
        "port": port,
        "stand": "synthetic-local-smtp",
    }


@router.get("/local/outbox")
def local_outbox(request: Request):
    """Read the in-memory stand mailbox. Loopback + explicit local SMTP only."""
    require_loopback(request)
    sink = active_sink(request)
    return {"messages": [public_message(item) for item in sink.messages()]}


@router.post("/local/inject")
def local_inject(payload: dict, request: Request):
    """Deliver a synthetic SMTP message into the stand gateway. Loopback only."""
    require_loopback(request)
    sink = active_sink(request)
    mail_from = str(payload.get("mail_from") or "").strip()
    rcpt = str(payload.get("rcpt") or "desk@example.test").strip()
    subject = str(payload.get("subject") or "Re: обращение")
    body = str(payload.get("body") or "")
    if not mail_from or not body:
        raise HTTPException(422, "Нужны mail_from и body.")
    message_id = str(payload.get("message_id") or "").strip() or None
    raw = build_payload(mail_from, rcpt, subject, body, message_id)
    sink.accept(mail_from, [rcpt], raw)
    shown = public_message({
        "mail_from": mail_from, "rcpts": [rcpt], "payload": raw, "message_id": "",
    })
    return {"status": "accepted", "message_id": shown["message_id"]}


@router.post("/email")
def email_is_closed():
    raise HTTPException(404, "Входящая почта принимается только тестовым SMTP.")
