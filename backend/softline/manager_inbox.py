"""Page through retained customer handoffs, oldest unanswered request first."""


def pending_handoffs(journal, after: int, limit: int = 20) -> dict:
    with journal._db() as db:
        rows = db.execute("""
            SELECT j.number, j.event_id, j.created_at,
                   substr(json_extract(j.payload, '$.question'), 1, 180) AS question
            FROM softline_journal j
            LEFT JOIN softline_manager_cases c ON c.case_id=j.event_id
            WHERE j.number > ? AND j.created_at >= ?
              AND json_extract(j.payload, '$.outcome')='manager_request'
              AND c.reply_request_id IS NULL
            ORDER BY j.number LIMIT ?
        """, (after, journal._cutoff(journal.clock()), limit + 1)).fetchall()
    return {
        "cases": [{"event_id": r["event_id"], "created_at": r["created_at"], "question": r["question"]}
                  for r in rows[:limit]],
        "next_after": rows[limit - 1]["number"] if len(rows) > limit else None,
    }
