"""Loopback-only helpers for the synthetic SMTP stand. Not a production mail API."""

from email import message_from_bytes
from email.message import EmailMessage
from email.policy import default
from uuid import uuid4

from fastapi import HTTPException, Request


def require_loopback(request: Request) -> None:
    host = (request.client.host if request.client else "") or ""
    if host not in {"127.0.0.1", "::1", "testclient"}:
        raise HTTPException(403, "Локальный SMTP-стенд доступен только с loopback.")


def active_sink(request: Request):
    sink = getattr(request.app.state, "smtp", None)
    if sink is None or getattr(sink, "port", 0) <= 0:
        raise HTTPException(404, "Локальный SMTP не включён.")
    if getattr(sink, "host", "") != "127.0.0.1":
        raise HTTPException(403, "Локальный SMTP должен слушать только 127.0.0.1.")
    return sink


def public_message(item: dict) -> dict:
    parsed = message_from_bytes(item["payload"], policy=default)
    body = parsed.get_body(preferencelist=("plain",))
    text = body.get_content() if body is not None else ""
    if not isinstance(text, str):
        text = ""
    return {
        "message_id": item.get("message_id") or "",
        "mail_from": item["mail_from"],
        "rcpts": list(item["rcpts"]),
        "subject": str(parsed.get("Subject") or ""),
        "body": text,
    }


def build_payload(mail_from: str, rcpt: str, subject: str, body: str, message_id: str | None) -> bytes:
    message = EmailMessage()
    message["From"] = mail_from
    message["To"] = rcpt
    message["Subject"] = subject
    message["Message-ID"] = message_id or f"<{uuid4()}@example.test>"
    message.set_content(body)
    return message.as_bytes()
