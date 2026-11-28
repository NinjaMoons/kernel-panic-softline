"""Aggregate the retained journal without reading questions, replies or customer identifiers."""
from decimal import Decimal

from .journal import _cost


_MODES = {
    "catalog_rules": "catalog", "catalog_verified_fact": "catalog", "question_hint": "catalog",
    "api_agent": "cloud_model", "open_weight_agent": "local_model", "local_model": "local_model",
    "reviewed_memory": "reviewed", "reviewed_knowledge": "reviewed",
    "model_fallback": "fallback", "api_degraded": "fallback", "open_weight_degraded": "fallback",
}


def pilot_metrics(journal):
    end = journal.clock()
    start = journal._cutoff(end)
    modes = dict.fromkeys((*_MODES.values(), "other"), 0)
    requests = handed_off = replies = priced = 0
    cost = Decimal(0)
    with journal._db() as db:
        rows = db.execute("""
            SELECT json_extract(payload, '$.outcome') AS outcome,
                   json_extract(payload, '$.telemetry.mode') AS mode,
                   json_extract(payload, '$.telemetry.provider_cost_usd') AS cost
            FROM softline_journal WHERE created_at BETWEEN ? AND ?
        """, (start, end))
        for row in rows:
            if row["outcome"] == "manager_reply":
                replies += 1
                continue
            requests += 1
            handed_off += row["outcome"] == "manager_request"
            modes[_MODES.get(row["mode"], "other")] += 1
            if (value := _cost(row["cost"])) is not None:
                cost += Decimal(value)
                priced += 1
    return {
        "from": start, "through": end, "consultations": requests, "manager_requests": handed_off,
        "manager_replies": replies, "modes": modes, "priced_turns": priced, "unknown_cost_turns": requests - priced,
        "known_provider_usd": format(cost, "f") if priced else None,
        "mean_per_priced_turn_usd": format(cost / priced, ".8f") if priced else None,
    }
