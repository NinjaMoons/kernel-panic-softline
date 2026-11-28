"""Aggregate the retained journal without reading questions, replies or customer identifiers."""
from decimal import Decimal

from .journal import _cost


_MODES = {
    "catalog_rules": "catalog", "catalog_verified_fact": "catalog", "question_hint": "catalog",
    "api_agent": "cloud_model", "open_weight_agent": "local_model", "local_model": "local_model",
    "open_weight_schema_agent": "local_model", "open_weight_schema_degraded": "fallback",
    "reviewed_memory": "reviewed", "reviewed_knowledge": "reviewed",
    "model_fallback": "fallback", "api_degraded": "fallback", "open_weight_degraded": "fallback",
}


def pilot_metrics(journal):
    end = journal.clock()
    start = journal._cutoff(end)
    modes = dict.fromkeys((*_MODES.values(), "other"), 0)
    requests = handed_off = replies = priced = 0
    local_schema_calls = 0
    cost = Decimal(0)
    with journal._db() as db:
        # Both totals describe one read snapshot if a manager replies while this report loads.
        db.execute("BEGIN")
        rows = db.execute("""
            SELECT json_extract(payload, '$.outcome') AS outcome,
                   json_extract(payload, '$.telemetry.mode') AS mode,
                   json_extract(payload, '$.telemetry.provider') AS provider,
                   json_extract(payload, '$.telemetry.model_calls') AS calls,
                   json_extract(payload, '$.telemetry.model_applied') AS applied,
                   json_extract(payload, '$.telemetry.provider_cost_usd') AS cost
            FROM softline_journal WHERE created_at BETWEEN ? AND ?
        """, (start, end))
        for row in rows:
            if row["outcome"] == "manager_reply":
                replies += 1
                continue
            requests += 1
            handed_off += row["outcome"] == "manager_request"
            mode = row["mode"]
            category = _MODES.get(mode, "other")
            if mode in {"open_weight_schema_agent", "open_weight_schema_degraded"}:
                if row["provider"] == "ollama" and isinstance(row["calls"], int) and row["calls"] >= 0:
                    local_schema_calls += row["calls"]
                    if mode == "open_weight_schema_agent" and (not row["calls"] or not row["applied"]):
                        category = "other"
                else:
                    category = "other"
            modes[category] += 1
            if (value := _cost(row["cost"])) is not None:
                cost += Decimal(value)
                priced += 1
        timed = 0
        active = first_wait = None
        first_count = 0
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='softline_manager_reply_timing'").fetchone():
            timed, active, first_count, first_wait = db.execute("""
                SELECT COUNT(t.active_seconds), SUM(t.active_seconds),
                       COUNT(CASE WHEN t.action_number=1 THEN 1 END),
                       AVG(CASE WHEN t.action_number=1 THEN t.waiting_seconds END)
                FROM softline_manager_reply_timing t
                JOIN softline_journal reply ON reply.event_id=t.event_id
                JOIN softline_journal handoff ON handoff.event_id=t.case_id
                WHERE reply.created_at BETWEEN ? AND ? AND handoff.created_at BETWEEN ? AND ?
            """, (start, end, start, end)).fetchone()
    return {
        "from": start, "through": end, "consultations": requests, "manager_requests": handed_off,
        "manager_replies": replies, "modes": modes, "local_schema_model_calls": local_schema_calls,
        "priced_turns": priced, "unknown_cost_turns": requests - priced,
        "manager_effort": {
            "timed_replies": timed, "untimed_replies": replies - timed, "observed_active_seconds": active,
            "first_replies_with_wait": first_count,
            "mean_wait_to_first_reply_seconds": round(first_wait, 1) if first_wait is not None else None,
        },
        "known_provider_usd": format(cost, "f") if priced else None,
        "mean_per_priced_turn_usd": format(cost / priced, ".8f") if priced else None,
    }
