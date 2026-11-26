"""One application: commercial core, customer context, and the local mail gateway.

`backend/main.py` is not edited. Agent Core v2 and Solution Architect are not imported.
"""

from pathlib import Path

from backend.access import Access
from backend.agent import Agent
from backend.customer_context.runtime import create_support_app
from backend.customer_context.service import ContextError

from .api import router
from .gateway import EmailGateway
from .smtp_policy import local_smtp_enabled, production
from .smtp_sink import InactiveSmtpSink, LocalSmtpSink


def serve():
    import os

    root = Path(__file__).resolve().parents[2]
    path = Path(os.environ.get("IK5_OMNI_DB", root / "data" / "omni.sqlite3"))
    path.parent.mkdir(parents=True, exist_ok=True)
    return create_omni_app(path)


def create_omni_app(
    db_path: Path, agent: Agent | None = None, access: Access | None = None, sink: LocalSmtpSink | None = None,
    *, local_smtp: bool = True,
):
    """Local harness for the gateway tests. The product process is backend.unified:create_unified_app."""

    if production():
        raise RuntimeError(
            "The standalone omnichannel factory is local-only. "
            "Run backend.unified:create_unified_app and a trusted mail adapter."
        )
    access = access if access is not None else Access.from_env()
    app = create_support_app(db_path, agent or Agent(), access)
    if local_smtp_enabled(local_smtp):
        box = sink or LocalSmtpSink()
        if box.host != "127.0.0.1":
            box.close()
            raise RuntimeError("Local SMTP must bind to 127.0.0.1.")
    else:
        box = InactiveSmtpSink()
    gateway = EmailGateway(app.state.context, box)
    store = box.accept

    def accept(mail_from, rcpts, payload):
        store(mail_from, rcpts, payload)
        try:
            gateway.receive_smtp(mail_from, rcpts, payload)
        except ContextError:
            return

    box.accept = accept
    app.state.omni = gateway
    app.state.smtp = box
    app.include_router(router)
    return app
