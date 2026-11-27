"""Owner-only history derived from the same retained journal rows as chat restore."""

from base64 import b64decode, urlsafe_b64encode
from datetime import datetime, timezone
import hmac

from fastapi import HTTPException, Query, Request, Response

from .journal import ConsultationJournal, _owner_hash


_TITLES = {"A": "Выбор версии и лицензии", "B": "Подбор решения", "C": "Вопрос консультанту"}
_NO_STORE = {"Cache-Control": "no-store"}


def _encode_cursor(owner_hash, stamp, session_id):
    payload = f"{stamp}|{session_id}".encode("ascii")
    signature = hmac.digest(bytes.fromhex(owner_hash), b"history-v1:" + payload, "sha256")
    return urlsafe_b64encode(signature + payload).rstrip(b"=").decode("ascii")


def _decode_cursor(owner_hash, cursor):
    try:
        blob = b64decode(cursor + "=" * (-len(cursor) % 4), altchars=b"-_", validate=True)
        signature, payload = blob[:32], blob[32:]
        expected = hmac.digest(bytes.fromhex(owner_hash), b"history-v1:" + payload, "sha256")
        if not hmac.compare_digest(signature, expected):
            raise ValueError("Invalid cursor")
        stamp, session_id = payload.decode("ascii").split("|")
    except ValueError as error:
        raise HTTPException(422, "Недействительный указатель страницы.", headers=_NO_STORE) from error
    return stamp, session_id


def _history_page(journal: ConsultationJournal, owner, limit, cursor):
    owner_hash = _owner_hash(owner)
    cutoff = journal._cutoff(journal.clock())
    anchor = _decode_cursor(owner_hash, cursor) if cursor is not None else None
    with journal._db() as db:
        # Journal rows can contain both speakers, or just one (e.g. an operator reply).
        rows = db.execute("""
            WITH sessions AS (
                SELECT session_id, MIN(number) AS first_number, MAX(created_at) AS updated_at,
                       SUM((COALESCE(json_extract(payload, '$.outcome'), '') != 'manager_reply'
                            AND trim(COALESCE(json_extract(payload, '$.question'), '')) != '')
                           + (trim(COALESCE(json_extract(payload, '$.answer'), '')) != ''))
                           AS message_count
                FROM softline_journal WHERE owner_hash = :owner AND created_at >= :cutoff
                GROUP BY session_id
            )
            SELECT s.session_id, s.updated_at, s.message_count, json_extract(j.payload, '$.path') AS path
            FROM sessions s JOIN softline_journal j ON j.number = s.first_number
            WHERE :stamp IS NULL OR s.updated_at < :stamp OR (s.updated_at = :stamp AND s.session_id > :id)
            ORDER BY s.updated_at DESC, s.session_id ASC LIMIT :limit
        """, {"owner": owner_hash, "cutoff": cutoff, "stamp": anchor[0] if anchor else None,
              "id": anchor[1] if anchor else None, "limit": limit + 1}).fetchall()
    items = [
        {"session_id": row["session_id"], "title": _TITLES.get(row["path"], "Консультация Softline"),
         "updated_at": datetime.fromisoformat(row["updated_at"]).astimezone(timezone.utc).isoformat().replace("+00:00", "Z"),
         "message_count": row["message_count"]}
        for row in rows[:limit]
    ]
    next_cursor = None
    if len(rows) > limit:
        last = rows[limit - 1]
        next_cursor = _encode_cursor(owner_hash, last["updated_at"], last["session_id"])
    return {"items": items, "next_cursor": next_cursor}


def mount_chat_history(app, journal: ConsultationJournal, journal_owner):
    @app.get("/api/softline/journal/sessions")
    def sessions(request: Request, response: Response, limit: int = Query(20, ge=1, le=50),
                 cursor: str | None = Query(None, min_length=1, max_length=200)):
        response.headers.update(_NO_STORE)
        return _history_page(journal, journal_owner(request), limit, cursor)
