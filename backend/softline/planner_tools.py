"""Typed read-only tools. The model may propose a call; the server runs it once.

No external provider is required. Identical repeats stop as no progress.
"""

import json


TOOLS = (
    "search_catalog",
    "read_source",
    "propose_fact",
    "check_composition",
    "ask_clarification",
)
MODE = "provider-neutral"


def run_tool(name: str, args: dict, catalog=None) -> dict:
    if name not in TOOLS:
        return {"ok": False, "mode": MODE, "reason": "unknown_tool"}
    args = args if isinstance(args, dict) else {}
    if name == "search_catalog":
        query = str(args.get("query") or "")[:200]
        rows = catalog.search(query, limit=3) if catalog is not None and query else []
        return {"ok": True, "mode": MODE, "observation": [
            {"offer_id": row.get("offer_id"), "price": row.get("price")} for row in rows
        ], "empty_means_absent": False}
    if name == "read_source":
        return {"ok": True, "mode": MODE, "observation": {
            "url": args.get("url"), "revision": args.get("revision"),
        }, "missing_source_proves_no_right": False}
    if name == "propose_fact":
        return {"ok": False, "mode": MODE, "reason": "server_must_confirm", "accepted": False}
    if name == "check_composition":
        required = [item for item in args.get("required") or [] if isinstance(item, str)]
        present = set(item for item in args.get("present") or [] if isinstance(item, str))
        missing = [item for item in required if item not in present]
        return {
            "ok": True, "mode": MODE,
            "verdict": "unknown" if missing else "feasible",
            "missing": missing,
            "missing_means_incompatible": False,
            "unknown_is_infeasible": False,
        }
    return {"ok": True, "mode": MODE, "question": str(args.get("question") or "")[:300]}


def run_tools(calls: list, catalog=None, limit: int = 3) -> list:
    seen = set()
    output = []
    for call in calls:
        if len(output) >= limit:
            break
        name = call.get("name") if isinstance(call, dict) else None
        args = call.get("args") if isinstance(call, dict) else {}
        key = (name, json.dumps(args, ensure_ascii=False, sort_keys=True, default=str))
        if key in seen:
            output.append({"name": name, "mode": MODE, "stopped": "no_progress"})
            break
        seen.add(key)
        output.append({"name": name, **run_tool(name, args, catalog)})
    return output
