"""Challenge delivery that never returns the secret to the browser.

The held mailbox is the test double for a future SMTP handoff. The plaintext
token stays in this process. The database stores only its hash.
"""


class HeldMailbox:
    def __init__(self):
        self._tokens: dict[str, str] = {}

    def deliver_challenge(self, address: str, token: str, challenge_id: str) -> None:
        self._tokens[address] = token

    def delivered_token(self, address: str) -> str | None:
        return self._tokens.get(address)


class Ingress:
    """In-process adapter. HTTP handlers do not construct it and do not hold its grant."""

    def __init__(self, service):
        self._service = service

    def submit(self, message_id: str, mailbox: str, subject: str, body: str, challenge_token: str | None = None) -> dict:
        return self._service.accept_verified(
            self._service.ingress_grant, message_id, mailbox, subject, body, challenge_token,
        )
