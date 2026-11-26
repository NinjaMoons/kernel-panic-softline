"""Loopback SMTP is a labelled test sink, never a production mailbox."""

import os


_PRODUCTION = {"production", "prod"}
_ENABLED = {"1", "true", "yes", "on", "local"}


def deployment() -> str:
    value = os.getenv("IK5_ENV", os.getenv("IK5_DEPLOYMENT", "local")).strip().lower()
    return value or "local"


def production() -> bool:
    return deployment() in _PRODUCTION


def env_requests_local_smtp() -> bool:
    return os.getenv("IK5_LOCAL_SMTP", "").strip().lower() in _ENABLED


def local_smtp_enabled(explicit: bool | None) -> bool:
    """`None` follows IK5_LOCAL_SMTP. Production never opens the test sink."""

    requested = env_requests_local_smtp() if explicit is None else bool(explicit)
    if production() and requested:
        raise RuntimeError(
            "Local SMTP is a loopback test sink and is refused when IK5_ENV=production. "
            "Connect a trusted provider adapter instead."
        )
    if production():
        return False
    return requested
