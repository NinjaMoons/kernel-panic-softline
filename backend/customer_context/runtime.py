"""One application: the published support API plus customer context.

Agent Core v2 and Solution Architect stay on their own branches. This module
does not import them. Commercial writes go through the existing order service
and are refused unless session_owners matches the server principal.
"""

from hashlib import sha256
import os
from pathlib import Path

from backend.access import Access
from backend.agent import Agent
from backend.domain import Order
from backend.main import create_app
from backend.store import Store, event, message, rows, write_order

from .core import CoreResult, OrderCommand
from .mailbox import HeldMailbox
from .service import ContextService


def _scope(session_id: str) -> str:
    return f"context-apply:{session_id}"


def _marker(revision: int, quote_version: int | None) -> str:
    return f"{revision}:{'none' if quote_version is None else quote_version}"


def _decode(marker: str, command: OrderCommand) -> CoreResult:
    revision, quote = marker.split(":", 1)
    return CoreResult(
        "applied",
        order_revision=int(revision),
        quote_version=None if quote == "none" else int(quote),
        superseded_quote_version=command.expected_quote_version,
        detail="already_applied",
    )


class StoreGate:
    def __init__(self, store: Store):
        self.store = store

    def lease(self, session_id: str, owner_hash: str) -> dict | None:
        with self.store.transaction() as db:
            row = db.execute(
                """SELECT s.revision, s.quote_version
                   FROM sessions s
                   JOIN session_owners o ON o.session_id = s.id
                   WHERE s.id=? AND o.owner_hash=?""",
                (session_id, owner_hash),
            ).fetchone()
        if row is None:
            return None
        return {
            "revision": row["revision"],
            "quote_version": row["quote_version"],
            "owner_hash": owner_hash,
        }


class StoreCore:
    """Apply one instruction inside the commercial database.

    The idempotency row is written in the same transaction as the order.
    A crash before that commit leaves no business effect. A crash after it
    is visible to lookup, so Customer Context must not post the instruction again.
    """

    def __init__(self, store: Store, agent: Agent):
        self.store = store
        self.agent = agent

    def lookup(self, command: OrderCommand) -> CoreResult | None:
        with self.store.transaction() as db:
            row = self._request(db, command)
        if row is None:
            return None
        if row["fingerprint"] != self._fingerprint(command):
            return CoreResult("conflict", detail="idempotency_mismatch")
        return _decode(row["result_id"], command)

    def apply(self, command: OrderCommand) -> CoreResult:
        existing = self.lookup(command)
        if existing is not None:
            return existing
        with self.store.transaction() as db:
            owned = self._owned(db, command)
            if owned is None:
                return CoreResult("rejected", detail="session_not_owned")
            mismatch = self._mismatch(owned, command)
            if mismatch is not None:
                return mismatch
            current = Order.model_validate_json(owned["order_state"])
            published = rows(db, "SELECT title, body FROM kb_drafts WHERE status='published' ORDER BY id")
        turn = self.agent.run(command.text, current, published)
        with self.store.transaction(write=True) as db:
            owned = self._owned(db, command)
            if owned is None:
                return CoreResult("rejected", detail="session_not_owned")
            mismatch = self._mismatch(owned, command)
            if mismatch is not None:
                return mismatch
            prior = self._request(db, command)
            if prior is not None:
                if prior["fingerprint"] != self._fingerprint(command):
                    return CoreResult("conflict", detail="idempotency_mismatch")
                return _decode(prior["result_id"], command)
            before = Order.model_validate_json(owned["order_state"])
            message(db, command.session_id, "customer", command.text)
            message(db, command.session_id, "assistant", turn.text)
            event(db, command.session_id, "agent_turn", "context_apply")
            write_order(db, owned, before, turn.order, turn.mode, self.store.dataset)
            fresh = db.execute("SELECT revision, quote_version FROM sessions WHERE id=?", (command.session_id,)).fetchone()
            db.execute(
                "INSERT INTO requests VALUES (?,?,?,?)",
                (_scope(command.session_id), command.idempotency_key, self._fingerprint(command),
                 _marker(fresh["revision"], fresh["quote_version"])),
            )
            return CoreResult(
                "applied",
                order_revision=fresh["revision"],
                quote_version=fresh["quote_version"],
                superseded_quote_version=command.expected_quote_version,
                detail="applied_by_core",
            )

    def _owned(self, db, command: OrderCommand):
        if not command.owner_hash:
            return None
        return db.execute(
            """SELECT s.* FROM sessions s
               JOIN session_owners o ON o.session_id = s.id
               WHERE s.id=? AND o.owner_hash=?""",
            (command.session_id, command.owner_hash),
        ).fetchone()

    def _mismatch(self, owned, command: OrderCommand) -> CoreResult | None:
        if owned["revision"] != command.expected_order_revision or command.expected_order_revision is None:
            return CoreResult(
                "conflict", order_revision=owned["revision"],
                quote_version=owned["quote_version"], detail="stale_revision",
            )
        if owned["quote_version"] != command.expected_quote_version:
            return CoreResult(
                "conflict", order_revision=owned["revision"],
                quote_version=owned["quote_version"], detail="stale_quote",
            )
        return None

    def _request(self, db, command: OrderCommand):
        return db.execute(
            "SELECT fingerprint, result_id FROM requests WHERE scope=? AND id=?",
            (_scope(command.session_id), command.idempotency_key),
        ).fetchone()

    @staticmethod
    def _fingerprint(command: OrderCommand) -> str:
        return sha256(command.text.encode()).hexdigest()


def create_support_app(db_path: Path, agent: Agent | None = None, access: Access | None = None):
    agent = agent or Agent()
    access = access if access is not None else Access("protected", os.environ.get("IK5_MANAGER_PASSWORD", ""))
    app = create_app(db_path, agent, access)
    store = Store(db_path, agent.dataset, access.mode)
    app.state.access = access
    app.state.context = ContextService(
        db_path, core=StoreCore(store, agent), gate=StoreGate(store), mailbox=HeldMailbox(),
    )
    from .api import router
    app.include_router(router)
    return app
