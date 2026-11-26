"""SQLite persistence for session-scoped, append-only support events."""

from collections.abc import Iterator
from contextlib import closing, contextmanager
from contextvars import ContextVar
from pathlib import Path
import sqlite3
from uuid import UUID

from .models import CaseSnapshot


class CaseUnavailable(LookupError):
    """The case is absent or belongs to a different session."""


class RequestConflict(ValueError):
    """A request ID was reused for a different operation or body."""


class Journal:
    def __init__(self, path: Path):
        self.path = path
        self._connection: ContextVar[sqlite3.Connection | None] = ContextVar(
            "support_journal_connection", default=None,
        )
        with closing(self.connect()) as connection:
            connection.execute("""
                CREATE TABLE IF NOT EXISTS support_events (
                    session_id TEXT NOT NULL,
                    case_id TEXT NOT NULL,
                    revision INTEGER NOT NULL,
                    request_id TEXT NOT NULL,
                    fingerprint TEXT NOT NULL,
                    event TEXT NOT NULL,
                    snapshot TEXT NOT NULL,
                    PRIMARY KEY (session_id, case_id, revision),
                    UNIQUE (session_id, request_id)
                )
            """)

    def connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self.path, isolation_level=None, timeout=5)

    @contextmanager
    def bind(self, connection: sqlite3.Connection) -> Iterator[None]:
        token = self._connection.set(connection)
        try:
            yield
        finally:
            self._connection.reset(token)

    @contextmanager
    def reading(self) -> Iterator[sqlite3.Connection]:
        active = self._connection.get()
        if active is not None:
            yield active
            return
        with closing(self.connect()) as connection:
            yield connection

    @contextmanager
    def write(self) -> Iterator[sqlite3.Connection]:
        active = self._connection.get()
        if active is not None:
            yield active
            return
        with closing(self.connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            yield connection

    def latest_cases(self) -> list[CaseSnapshot]:
        with self.reading() as connection:
            rows = connection.execute("""
                SELECT snapshot FROM support_events
                WHERE rowid IN (
                    SELECT MAX(rowid) FROM support_events GROUP BY session_id, case_id
                )
                ORDER BY rowid DESC
            """).fetchall()
        return [CaseSnapshot.model_validate_json(row[0]) for row in rows]

    def read(self, session_id: UUID, case_id: UUID) -> CaseSnapshot:
        with self.reading() as connection:
            return self.latest(connection, session_id, case_id)

    def last_for_session(self, session_id: UUID) -> CaseSnapshot | None:
        with self.reading() as connection:
            row = connection.execute("""
                SELECT snapshot FROM support_events
                WHERE session_id = ? ORDER BY rowid DESC LIMIT 1
            """, (str(session_id),)).fetchone()
        return CaseSnapshot.model_validate_json(row[0]) if row is not None else None

    @staticmethod
    def latest(connection: sqlite3.Connection, session_id: UUID, case_id: UUID) -> CaseSnapshot:
        row = connection.execute("""
            SELECT snapshot FROM support_events
            WHERE session_id = ? AND case_id = ?
            ORDER BY revision DESC LIMIT 1
        """, (str(session_id), str(case_id))).fetchone()
        if row is None:
            raise CaseUnavailable("Support case is unavailable")
        return CaseSnapshot.model_validate_json(row[0])

    @staticmethod
    def replay(
        connection: sqlite3.Connection, session_id: UUID, request_id: UUID, fingerprint: str,
    ) -> UUID | None:
        row = connection.execute("""
            SELECT case_id, fingerprint FROM support_events
            WHERE session_id = ? AND request_id = ?
        """, (str(session_id), str(request_id))).fetchone()
        if row is None:
            return None
        if row[1] != fingerprint:
            raise RequestConflict("Request ID already used with a different payload")
        return UUID(row[0])

    @staticmethod
    def append(
        connection: sqlite3.Connection,
        case: CaseSnapshot,
        request_id: UUID,
        fingerprint: str,
        event: str,
    ) -> None:
        connection.execute("""
            INSERT INTO support_events
            (session_id, case_id, revision, request_id, fingerprint, event, snapshot)
            VALUES (?, ?, ?, ?, ?, ?, ?)
        """, (
            str(case.session_id), str(case.case_id), case.revision, str(request_id),
            fingerprint, event, case.model_dump_json(),
        ))
