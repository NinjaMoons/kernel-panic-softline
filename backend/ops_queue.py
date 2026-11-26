"""Unified manager action queue across commerce, support and omnichannel."""

from fastapi import APIRouter, HTTPException, Request
import sqlite3

from backend.store import snapshot


SUPPORT_QUEUE_ACTIONS = {
    "triage": (2, "monitor_diagnosis"),
    "investigating": (2, "monitor_diagnosis"),
    "escalated": (1, "review_handoff"),
    "operator_active": (1, "continue_support"),
}


def build_router(store, access, support_desk=None) -> APIRouter:
    router = APIRouter(prefix="/api/manager/ops")

    def require_manager(request: Request):
        if not access.manager_authenticated(request):
            raise HTTPException(401, "Войдите как менеджер.")

    @router.get("/queue")
    def queue(request: Request):
        require_manager(request)
        items = []
        with store.transaction() as db:
            for row in db.execute(
                "SELECT * FROM sessions ORDER BY updated_at DESC LIMIT 80"
            ):
                current = snapshot(db, row, store.dataset)
                status = current["status"]
                if status in {"review", "offer"}:
                    order = current["order"]
                    items.append({
                        "id": f"commerce:{row['id']}",
                        "kind": "commerce",
                        "source": "session",
                        "session_id": row["id"],
                        "organization": None,
                        "status": status,
                        "priority": 2 if status == "review" else 3,
                        "required_action": "decide_terms" if status == "review" else "await_client",
                        "basis": (
                            "Особые условия ждут решения менеджера."
                            if status == "review"
                            else "Клиенту отправлено встречное предложение."
                        ),
                        "updated_at": row["updated_at"],
                        "documents": bool(current.get("quote")),
                        "product": (order.get("product") or {}).get("name")
                        or (", ".join(item.get("sku", "") for item in order.get("items") or []) or None),
                    })
        desk = support_desk or getattr(request.app.state, "support", None)
        if desk is not None:
            for case in desk.resolver.latest_cases():
                stage = case.stage.value if hasattr(case.stage, "value") else str(case.stage)
                queue_action = SUPPORT_QUEUE_ACTIONS.get(stage)
                if queue_action is None:
                    continue
                priority, required_action = queue_action
                reason = case.handoff.reason if case.handoff is not None else None
                basis = (
                    "Оператор взял обращение."
                    if stage == "operator_active"
                    else reason or "Диагностика по опубликованному регламенту."
                )
                items.append({
                    "id": f"support:{case.session_id}:{case.case_id}",
                    "kind": "support",
                    "source": "support_events",
                    "session_id": str(case.session_id),
                    "case_id": str(case.case_id),
                    "organization": None,
                    "status": stage,
                    "priority": priority,
                    "required_action": required_action,
                    "basis": basis,
                    "updated_at": None,
                    "product": case.facts.product,
                    "documents": False,
                })
        gateway = getattr(request.app.state, "omni", None)
        context = getattr(request.app.state, "context", None)
        if gateway is not None and context is not None:
            grant = context.manager_grant
            try:
                for card in gateway.list_cases(grant):
                    case_id = card["id"]
                    detail = gateway.timeline(case_id, grant)
                    action = (detail.get("next_action") or {}).get("action")
                    basis = (detail.get("next_action") or {}).get("basis")
                    interesting = (
                        action in {
                            "await_customer_confirmation", "confirm_option", "confirm_quantity",
                            "resolve_conflict", "answer_open_question",
                        }
                        or detail.get("proposed")
                        or detail.get("conflicts")
                    )
                    if not interesting:
                        continue
                    items.append({
                        "id": f"omni:{case_id}",
                        "kind": "omnichannel",
                        "source": "customer_context",
                        "case_id": case_id,
                        "session_id": (detail.get("sessions") or [None])[0],
                        "organization": detail.get("organization"),
                        "status": detail.get("stage") or card.get("stage"),
                        "priority": 1 if detail.get("conflicts") else 2,
                        "required_action": action or "review_journey",
                        "basis": basis or "Есть предложенные факты или открытые вопросы по обращению.",
                        "updated_at": None,
                        "documents": bool(detail.get("orders")),
                        "product": None,
                    })
            except Exception:
                pass
        try:
            with store.transaction() as db:
                rows = db.execute(
                    """SELECT tenant_id, case_id, idempotency_key, state, next_action, reason, updated_at
                       FROM automation_cases
                       WHERE state='ready_for_manager' AND next_action='manager_required'
                       ORDER BY updated_at""",
                ).fetchall()
        except sqlite3.OperationalError:
            rows = []
        for row in rows:
            session_id = None
            parts = (row["idempotency_key"] or "").split(":")
            if len(parts) == 3 and parts[0] == "chat":
                session_id = parts[1]
            items.append({
                "id": f"automation:{row['case_id']}",
                "kind": "automation",
                "source": "automation_center",
                "session_id": session_id,
                "case_id": row["case_id"],
                "organization": None,
                "status": row["state"],
                "priority": 1,
                "required_action": row["next_action"],
                "basis": row["reason"] or "Автономный разбор просит менеджера. Заказ не изменён.",
                "updated_at": row["updated_at"],
                "documents": False,
                "product": None,
            })
        items.sort(key=lambda row: (row.get("priority") or 9, row.get("updated_at") or "", row["id"]))
        return {"items": items, "count": len(items)}

    return router
