"""Bounded idle summaries in the protected Softline journal database."""

import argparse
import asyncio
from collections import Counter
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
import json
import logging
from pathlib import Path
import sqlite3
from uuid import uuid4

from .feedback import _help_topic
from .journal import ConsultationJournal, JournalConflict, _OUTCOMES, _PATHS, _json, _scope
from .memory_layers import harvest_turns


_MAX_ATTEMPTS = 3
_MAX_TURNS = 40
_LEASE_SECONDS = 30
_RETRY_SECONDS = 30
_SUMMARY_VERSION = 1
_LOGGER = logging.getLogger(__name__)
_SCHEMA = """
CREATE TABLE IF NOT EXISTS softline_session_memory (
    owner_hash TEXT NOT NULL,
    session_id TEXT NOT NULL,
    watermark_event_id TEXT NOT NULL,
    ready_at TEXT NOT NULL,
    state TEXT NOT NULL CHECK(state IN ('pending','running','done','failed')),
    attempts INTEGER NOT NULL DEFAULT 0,
    lease_token TEXT,
    lease_until TEXT,
    summary TEXT,
    summary_first_at TEXT,
    PRIMARY KEY(owner_hash, session_id)
);
CREATE INDEX IF NOT EXISTS softline_session_memory_ready ON softline_session_memory(state, ready_at);
CREATE TRIGGER IF NOT EXISTS softline_session_memory_invalidate_insert
AFTER INSERT ON softline_journal BEGIN
    DELETE FROM softline_session_memory WHERE owner_hash=NEW.owner_hash AND session_id=NEW.session_id;
END;
CREATE TRIGGER IF NOT EXISTS softline_session_memory_invalidate_delete
AFTER DELETE ON softline_journal BEGIN
    DELETE FROM softline_session_memory WHERE owner_hash=OLD.owner_hash AND session_id=OLD.session_id;
END;
"""


def _after(timestamp, seconds):
    return (datetime.fromisoformat(timestamp) + timedelta(seconds=seconds)).isoformat()


def _public_status(row, timestamp):
    if row is None:
        return None
    state = row["state"]
    if state == "running" and row["lease_until"] <= timestamp:
        state = "failed" if row["attempts"] >= _MAX_ATTEMPTS else "pending"
    return {
        "state": state, "watermark_event_id": row["watermark_event_id"],
        "summary": json.loads(row["summary"]) if state == "done" else None,
    }


def _summarize(events):
    paths = Counter()
    outcomes = Counter()
    topics = {}
    for row in events:
        payload = json.loads(row["payload"])
        path, outcome = payload.get("path"), payload.get("outcome")
        if isinstance(path, str) and path in _PATHS:
            paths[path] += 1
        if isinstance(outcome, str) and outcome in _OUTCOMES:
            outcomes[outcome] += 1
        question = payload.get("question")
        if outcome in {"manager_request", "answered"} and isinstance(question, str):
            topic = _help_topic(question)
            if topic is not None and topic.source_id not in topics:
                topics[topic.source_id] = row["event_id"] if outcome == "manager_request" else None
    return {
        "version": _SUMMARY_VERSION,
        "turn_count": len(events),
        "paths": dict(paths),
        "outcomes": dict(outcomes),
        "pending_topics": [
            {"source_id": source_id, "event_id": event_id}
            for source_id, event_id in sorted(topics.items()) if event_id is not None
        ],
    }


class SessionMemory:
    """Persist private summaries of bounded, retained input after idle."""

    def __init__(self, journal: ConsultationJournal, *, idle_seconds=300):
        if type(idle_seconds) is not int or not 1 <= idle_seconds <= 86_400:
            raise ValueError("Session memory idle period must be between 1 and 86400 seconds")
        self.journal = journal
        self.idle_seconds = idle_seconds
        with self.journal._db() as db:
            db.executescript(_SCHEMA)

    def enqueue(self, db, owner_hash, session_id, event_id, timestamp):
        """Called in the journal transaction after insertion and retention trimming."""
        db.execute("""
            INSERT INTO softline_session_memory(owner_hash,session_id,watermark_event_id,ready_at,state)
            VALUES (?,?,?,?,'pending')
        """, (owner_hash, session_id, event_id, _after(timestamp, self.idle_seconds)))

    def finish(self, owner, session_id, watermark_event_id):
        """Make the caller's retained snapshot eligible for the next worker run."""
        owner_hash, session_id = _scope(owner, session_id)
        with self.journal._db(write=True) as db:
            timestamp = self.journal.clock()
            cutoff = self.journal._cutoff(timestamp)
            key = (owner_hash, session_id)
            latest = db.execute("""
                SELECT event_id FROM softline_journal
                WHERE owner_hash=? AND session_id=? AND created_at>=?
                ORDER BY number DESC LIMIT 1
            """, (*key, cutoff)).fetchone()
            if latest is None:
                return None
            if latest["event_id"] != str(watermark_event_id):
                raise JournalConflict("Session has a newer retained turn")
            # Expired input invalidates a prior summary before queuing the remaining turns.
            db.execute("""
                DELETE FROM softline_journal WHERE owner_hash=? AND session_id=? AND created_at<?
            """, (*key, cutoff))
            db.execute("""
                INSERT INTO softline_session_memory(owner_hash,session_id,watermark_event_id,ready_at,state)
                VALUES (?,?,?,?,'pending')
                ON CONFLICT(owner_hash,session_id) DO UPDATE SET ready_at=excluded.ready_at
                WHERE softline_session_memory.watermark_event_id=excluded.watermark_event_id
                  AND softline_session_memory.state='pending' AND softline_session_memory.attempts=0
                  AND softline_session_memory.ready_at>excluded.ready_at
            """, (*key, latest["event_id"], timestamp))
            row = db.execute("""
                SELECT * FROM softline_session_memory
                WHERE owner_hash=? AND session_id=? AND watermark_event_id=?
            """, (*key, latest["event_id"])).fetchone()
        return _public_status(row, timestamp)

    def status(self, owner, session_id):
        owner_hash, session_id = _scope(owner, session_id)
        timestamp = self.journal.clock()
        cutoff = self.journal._cutoff(timestamp)
        with self.journal._db() as db:
            row = db.execute("""
                SELECT m.* FROM softline_session_memory m JOIN softline_journal j
                ON j.event_id=m.watermark_event_id AND j.owner_hash=m.owner_hash AND j.session_id=m.session_id
                WHERE m.owner_hash=? AND m.session_id=? AND j.created_at>=?
                  AND (m.summary_first_at IS NULL OR m.summary_first_at>=?)
            """, (owner_hash, session_id, cutoff, cutoff)).fetchone()
        return _public_status(row, timestamp)

    def _claim(self):
        token = str(uuid4())
        with self.journal._db(write=True) as db:
            timestamp = self.journal.clock()
            db.execute("""
                UPDATE softline_session_memory
                SET state='failed',lease_token=NULL,lease_until=NULL
                WHERE state='running' AND lease_until<=? AND attempts>=?
            """, (timestamp, _MAX_ATTEMPTS))
            return db.execute("""
                UPDATE softline_session_memory
                SET state='running',attempts=attempts+1,lease_token=?,lease_until=?
                WHERE rowid = (
                    SELECT rowid FROM softline_session_memory
                    WHERE attempts<? AND (
                        (state='pending' AND ready_at<=?) OR (state='running' AND lease_until<=?)
                    )
                    ORDER BY ready_at, owner_hash, session_id LIMIT 1
                )
                RETURNING owner_hash,session_id,watermark_event_id,lease_token,attempts
            """, (token, _after(timestamp, _LEASE_SECONDS), _MAX_ATTEMPTS, timestamp, timestamp)).fetchone()

    def _inputs(self, job):
        with self.journal._db() as db:
            return db.execute("""
                SELECT j.event_id,j.created_at,j.payload FROM softline_journal j
                JOIN softline_journal w ON w.event_id=? AND w.owner_hash=j.owner_hash
                  AND w.session_id=j.session_id AND j.number<=w.number
                WHERE j.owner_hash=? AND j.session_id=? AND j.created_at>=?
                ORDER BY j.number DESC LIMIT ?
            """, (job["watermark_event_id"], job["owner_hash"], job["session_id"],
                  self.journal._cutoff(self.journal.clock()), _MAX_TURNS)).fetchall()

    def _finish(self, job, summary, first_at):
        with self.journal._db(write=True) as db:
            timestamp = self.journal.clock()
            if summary is not None and first_at >= self.journal._cutoff(timestamp):
                state = "done"
            else:
                state = "pending" if job["attempts"] < _MAX_ATTEMPTS else "failed"
                summary, first_at = None, None
            count = db.execute("""
                UPDATE softline_session_memory
                SET state=?,ready_at=?,lease_token=NULL,lease_until=NULL,summary=?,summary_first_at=?
                WHERE owner_hash=? AND session_id=? AND watermark_event_id=?
                  AND lease_token=? AND state='running' AND lease_until>?
            """, (state, _after(timestamp, _RETRY_SECONDS),
                  _json(summary) if summary is not None else None, first_at,
                  job["owner_hash"], job["session_id"], job["watermark_event_id"],
                  job["lease_token"], timestamp)).rowcount
        return state if count else "discarded"

    def drain(self, *, limit=8):
        """Run one bounded batch outside the consultation request path."""
        if type(limit) is not int or not 1 <= limit <= 20:
            raise ValueError("Session memory batch limit must be between 1 and 20")
        self.journal.purge()
        stats = {"done": 0, "pending": 0, "failed": 0, "discarded": 0}
        for _ in range(limit):
            job = self._claim()
            if job is None:
                break
            events = ()
            summary, first_at = None, None
            try:
                events = self._inputs(job) or ()
                if events:
                    summary = _summarize(events)
                    first_at = min(row["created_at"] for row in events)
            except (ValueError, TypeError, AttributeError, sqlite3.Error):
                pass
            state = self._finish(job, summary, first_at)
            stats[state] += 1
            if state == "done" and events:
                try:
                    with self.journal._db(write=True) as db:
                        live = db.execute("""
                            SELECT 1 FROM softline_journal
                            WHERE owner_hash=? AND session_id=? AND event_id=?
                        """, (job["owner_hash"], job["session_id"], job["watermark_event_id"])).fetchone()
                        if live is not None:
                            harvest_turns(
                                db, events, owner_hash=job["owner_hash"], session_id=job["session_id"],
                            )
                except (ValueError, TypeError, AttributeError, sqlite3.Error, json.JSONDecodeError):
                    pass
        return stats

    @asynccontextmanager
    async def background_worker(self, interval: int):
        """Process bounded batches in a thread while the app is running."""
        stop = asyncio.Event()

        async def run():
            while not stop.is_set():
                try:
                    await asyncio.to_thread(self.drain)
                except sqlite3.Error as error:
                    _LOGGER.warning("Softline summary worker database error (%s)", type(error).__name__)
                try:
                    await asyncio.wait_for(stop.wait(), timeout=interval)
                except TimeoutError:
                    continue

        task = asyncio.create_task(run())
        try:
            yield
        finally:
            stop.set()
            await task


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("journal", type=Path)
    parser.add_argument("--retention-days", type=int, default=7)
    parser.add_argument("--max-entries", type=int, default=5000)
    parser.add_argument("--limit", type=int, default=8)
    args = parser.parse_args()
    if not args.journal.is_file():
        parser.error("Provide an existing journal SQLite file")
    journal = ConsultationJournal(args.journal, retention_days=args.retention_days, max_entries=args.max_entries)
    print(_json(SessionMemory(journal).drain(limit=args.limit)))


if __name__ == "__main__":
    main()
