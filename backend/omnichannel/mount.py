"""Attach one mail gateway to the shared customer-context service and commercial store."""

from backend.customer_context.service import ContextError

from .gateway import EmailGateway
from .smtp_policy import local_smtp_enabled
from .smtp_sink import InactiveSmtpSink, LocalSmtpSink


def attach_gateway(context, store, *, local_smtp: bool | None):
    enabled = local_smtp_enabled(local_smtp)
    sink = LocalSmtpSink() if enabled else InactiveSmtpSink()
    if enabled and sink.host != "127.0.0.1":
        sink.close()
        raise RuntimeError("Local SMTP must bind to 127.0.0.1.")
    try:
        gateway = EmailGateway(context, sink)
    except Exception:
        sink.close()
        raise
    if enabled:
        remember = sink.accept

        def accept(mail_from, rcpts, payload):
            remember(mail_from, rcpts, payload)
            try:
                result = gateway.receive_smtp(mail_from, rcpts, payload)
            except ContextError:
                return
            bind_email_proposal(store, result)

        sink.accept = accept
    return gateway, sink


def bind_email_proposal(store, result: dict | None) -> None:
    """Remember a proposed commercial change. The order itself changes only on owner confirm."""

    if not isinstance(result, dict) or result.get("status") != "accepted":
        return
    proposal = result.get("proposal") or {}
    proposal_id = proposal.get("id")
    if proposal.get("status") != "proposed" or not proposal_id or not result.get("case_id"):
        return
    with store.transaction(write=True) as db:
        session = db.execute(
            """SELECT s.id AS id, s.revision AS revision
               FROM sessions s
               JOIN cc_session_links l ON l.session_id = s.id
               WHERE l.case_id=?
               ORDER BY l.created_at DESC LIMIT 1""",
            (result["case_id"],),
        ).fetchone()
        if session is None:
            return
        db.execute(
            """INSERT OR IGNORE INTO cc_bound_offers(proposal_id, session_id, revision)
               VALUES (?,?,?)""",
            (proposal_id, session["id"], session["revision"]),
        )
