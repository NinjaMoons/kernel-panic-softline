"""Outbound mail. `sent` means SMTP accepted the message. `delivered` is decided later."""

from dataclasses import dataclass
from email.message import EmailMessage
import json
import smtplib
from typing import Protocol
from urllib.request import urlopen


DESK = "desk@example.test"


@dataclass(frozen=True)
class Outbound:
    sender: str
    recipient: str
    message_id: str
    subject: str
    body: str
    in_reply_to: str | None = None
    references: tuple[str, ...] = ()


@dataclass(frozen=True)
class TransportResult:
    status: str
    detail: str = ""


def render(message: Outbound) -> bytes:
    email = EmailMessage()
    email["From"] = message.sender
    email["To"] = message.recipient
    email["Subject"] = message.subject
    email["Message-ID"] = message.message_id
    if message.in_reply_to:
        email["In-Reply-To"] = message.in_reply_to
        email["References"] = " ".join((*message.references, message.in_reply_to))
    email.set_content(message.body)
    return email.as_bytes()


class TransportAdapter(Protocol):
    def send(self, message: Outbound) -> TransportResult: ...


class SmtpTransport:
    def __init__(self, host: str, port: int, timeout: float = 5):
        self.host = host
        self.port = port
        self.timeout = timeout

    def send(self, message: Outbound) -> TransportResult:
        try:
            with smtplib.SMTP(self.host, self.port, timeout=self.timeout) as smtp:
                smtp.sendmail(message.sender, [message.recipient], render(message))
        except (OSError, smtplib.SMTPException) as error:
            return TransportResult("failed", str(error)[:240])
        return TransportResult("sent")


class MailpitInbox:
    """Reads Mailpit's HTTP API. Absence of Mailpit is a failed lookup, not a delivery."""

    def __init__(self, base_url: str):
        self.base_url = base_url.rstrip("/")

    def locate(self, message_id: str) -> dict | None:
        try:
            with urlopen(self.base_url + "/api/v1/messages", timeout=2) as response:
                payload = json.loads(response.read().decode())
        except (OSError, ValueError):
            return None
        messages = payload.get("messages") if isinstance(payload, dict) else None
        if not isinstance(messages, list):
            return None
        for item in messages:
            if not isinstance(item, dict):
                continue
            if str(item.get("MessageID") or "") == message_id:
                return {"message_id": message_id, "mailpit_id": item.get("ID")}
        return None
