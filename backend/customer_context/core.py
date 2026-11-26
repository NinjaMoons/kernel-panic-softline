"""Boundary to the existing commercial core. This package does not price or issue documents."""

from dataclasses import dataclass
from typing import Callable, Literal, Protocol


@dataclass(frozen=True)
class OrderCommand:
    case_id: str
    session_id: str
    text: str
    idempotency_key: str
    expected_quote_version: int | None
    expected_order_revision: int | None = None
    owner_hash: str = ""


@dataclass(frozen=True)
class CoreResult:
    status: Literal["applied", "conflict", "rejected", "unbound"]
    order_revision: int | None = None
    quote_version: int | None = None
    superseded_quote_version: int | None = None
    detail: str = ""


class CommercialCorePort(Protocol):
    def apply(self, command: OrderCommand) -> CoreResult: ...

    def lookup(self, command: OrderCommand) -> CoreResult | None: ...


class UnboundCore:
    """Used until Codex mounts the real session executor. Never invents a quote."""

    def apply(self, command: OrderCommand) -> CoreResult:
        return CoreResult("unbound", detail="commercial core is not mounted")

    def lookup(self, command: OrderCommand) -> CoreResult | None:
        return None


class GuardedSessionCore:
    """Read the live session as its server owner, then post one instruction with CAS.

    `read_session` returns {revision, quote_version, owner_hash} or None.
    `post_message` receives the expected order revision and returns
    {status, revision, quote_version, detail}. It must not write when the
    revision it observes differs from that value.
    """

    def __init__(
        self,
        read_session: Callable[[str], dict | None],
        post_message: Callable[[str, str, str, int | None], dict],
        read_applied: Callable[[str, str], dict | None] | None = None,
    ):
        self.read_session = read_session
        self.post_message = post_message
        self.read_applied = read_applied

    def lookup(self, command: OrderCommand) -> CoreResult | None:
        if self.read_applied is None:
            return None
        found = self.read_applied(command.session_id, command.idempotency_key)
        if not found:
            return None
        return CoreResult(
            "applied",
            order_revision=found.get("revision"),
            quote_version=found.get("quote_version"),
            superseded_quote_version=command.expected_quote_version,
            detail="already_applied",
        )

    def apply(self, command: OrderCommand) -> CoreResult:
        already = self.lookup(command)
        if already is not None:
            return already
        current = self.read_session(command.session_id)
        if current is None or current.get("owner_hash") != command.owner_hash or not command.owner_hash:
            return CoreResult("rejected", detail="session_not_owned")
        expected = command.expected_quote_version
        if expected is not None and current.get("quote_version") != expected:
            return CoreResult(
                "conflict", order_revision=current.get("revision"),
                quote_version=current.get("quote_version"), detail="stale_quote",
            )
        if command.expected_order_revision is not None and current.get("revision") != command.expected_order_revision:
            return CoreResult(
                "conflict", order_revision=current.get("revision"),
                quote_version=current.get("quote_version"), detail="stale_revision",
            )
        posted = self.post_message(
            command.session_id, command.text, command.idempotency_key, command.expected_order_revision,
        )
        status = int(posted.get("status", 0))
        if status == 409:
            return CoreResult("conflict", detail=str(posted.get("detail") or "core_conflict"))
        if status != 200:
            return CoreResult("rejected", detail=f"http_{status}")
        return CoreResult(
            "applied",
            order_revision=posted.get("revision"),
            quote_version=posted.get("quote_version"),
            superseded_quote_version=expected,
            detail="applied_by_core",
        )
