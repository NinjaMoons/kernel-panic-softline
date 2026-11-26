"""Proof that a commercial session belongs to a server principal.

A lease is a read of the commercial core. It is not a client-supplied revision.
"""


class DenyGate:
    def lease(self, session_id: str, owner_hash: str) -> dict | None:
        return None


class MemoryGate:
    """Test double. Production uses the session_owners table through StoreGate."""

    def __init__(self):
        self._rows: dict[tuple[str, str], dict] = {}

    def grant(self, session_id: str, owner_hash: str, revision: int = 1, quote_version: int | None = None) -> None:
        self._rows[(session_id, owner_hash)] = {
            "revision": revision,
            "quote_version": quote_version,
            "owner_hash": owner_hash,
        }

    def lease(self, session_id: str, owner_hash: str) -> dict | None:
        row = self._rows.get((session_id, owner_hash))
        return None if row is None else dict(row)
