"""Pure capability steps. They return a plan; the worker is the only writer."""

from datetime import datetime, time, timedelta, timezone
from decimal import Decimal, InvalidOperation
import re
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from backend.automation.extract import extract


KNOWN_STATES = frozenset({
    "received",
    "intake_complete",
    "awaiting_clarification",
    "ready_for_manager",
    "closed",
})


def forward(payload: dict, updates: dict) -> dict | None:
    rest = list(payload.get("rest") or [])
    if not rest:
        return None
    capability_id = rest[0]
    merged = {key: value for key, value in payload.items() if key != "rest"}
    merged.update(updates)
    merged["rest"] = rest[1:]
    case_id = merged.get("case_id") or merged.get("subject_id") or "job"
    return {
        "capability_id": capability_id,
        "idempotency_key": f"{case_id}:{capability_id}",
        "payload": merged,
    }


def handle_intake(payload: dict, ctx) -> dict:
    facts = extract(payload["domain"], payload["text"])
    effect = "recorded" if ctx.mode == "AUTO" else "draft"
    follow = forward(payload, {"facts": facts})
    return {
        "actions": ["extract"],
        "model_calls": 0,
        "estimated_cost_usd": "0",
        "case_patch": {"facts": facts, "facts_effect": effect},
        "followups": [follow] if follow else [],
    }


def _money(value) -> Decimal | None:
    try:
        return Decimal(str(value).replace(",", "."))
    except (InvalidOperation, ValueError):
        return None


def inspect(facts: dict, inspection: dict | None) -> list[dict]:
    findings: list[dict] = []
    provenance = (facts or {}).get("provenance") or []
    sources = list((inspection or {}).get("sources") or [])
    if not provenance and not sources:
        findings.append({
            "code": "missing_source",
            "severity": "high",
            "detail": "Нет источника фактов.",
        })
    claimed = None
    for field in (facts or {}).get("fields") or []:
        if field.get("name") == "claimed_price":
            claimed = field.get("value")
    server = (inspection or {}).get("server_total")
    if claimed is not None and server is None:
        findings.append({
            "code": "price_without_server_source",
            "severity": "high",
            "detail": "Сумма есть только в тексте. Серверная цена не передана, заказ не изменён.",
        })
    elif claimed is not None and server is not None:
        left, right = _money(claimed), _money(server)
        if left is None or right is None:
            findings.append({
                "code": "price_unparseable",
                "severity": "high",
                "detail": "Сумму нельзя сравнить. Заказ не изменён.",
            })
        elif left != right:
            findings.append({
                "code": "price_mismatch",
                "severity": "high",
                "detail": "Сумма в тексте не совпала с серверным итогом. Заказ не изменён.",
            })
        else:
            findings.append({
                "code": "price_matches_server",
                "severity": "low",
                "detail": "Сумма совпала с переданным итогом. Документ этим шагом не выписан.",
            })
    approval = (inspection or {}).get("approval_revision")
    current = (inspection or {}).get("current_revision")
    if approval is not None and current is not None and approval != current:
        findings.append({
            "code": "stale_approval",
            "severity": "high",
            "detail": "Согласование относится к другой ревизии и не применено.",
        })
    if "untrusted_instruction" in ((facts or {}).get("notes") or []):
        findings.append({
            "code": "untrusted_instruction",
            "severity": "low",
            "detail": "Инструкция внутри текста проигнорирована.",
        })
    return findings


def handle_quality(payload: dict, ctx) -> dict:
    findings = inspect(payload.get("facts") or {}, payload.get("inspection"))
    review = None
    calls = 0
    cost = "0"
    if (
        ctx.mode == "AUTO"
        and ctx.reviewer is not None
        and ctx.sample_rate > 0
        and _sampled(str(payload.get("case_id") or ""), ctx.sample_rate)
    ):
        review = ctx.reviewer(payload)
        calls = 1
        cost = str((review or {}).get("estimated_cost_usd") or "0")
    effect = "recorded" if ctx.mode == "AUTO" else "draft"
    follow = forward(payload, {"findings": findings})
    return {
        "actions": ["deterministic_check"],
        "model_calls": calls,
        "estimated_cost_usd": cost,
        "case_patch": {
            "quality": {"findings": findings, "review": review, "effect": effect},
        },
        "followups": [follow] if follow else [],
    }


def _sampled(case_id: str, sample_rate: float) -> bool:
    if sample_rate >= 1:
        return True
    bucket = sum(case_id.encode("utf-8")) % 10_000
    return bucket < int(sample_rate * 10_000)


def plan(facts: dict, findings: list[dict]) -> tuple[str, str, str]:
    if any(item.get("severity") == "high" for item in findings):
        return (
            "ready_for_manager",
            "manager_required",
            "Проверка нашла блокирующее расхождение. Заказ, цена и письма не изменены.",
        )
    codes = {item.get("code") for item in findings}
    gaps = []
    for gap in (facts or {}).get("gaps") or []:
        if gap == "price_unverified" and "price_matches_server" in codes:
            continue
        gaps.append(gap)
    if gaps:
        questions = (facts or {}).get("clarifications") or ["Нужно уточнение по тексту обращения."]
        return "awaiting_clarification", "request_clarification", questions[0]
    return (
        "intake_complete",
        "optional_manager_review",
        "Факты собраны из текста. Цена, заказ и внешние отправки не менялись.",
    )


def handle_workflow(payload: dict, ctx) -> dict:
    state = payload.get("state") or "received"
    if state not in KNOWN_STATES:
        return {
            "actions": ["suggest_next"],
            "model_calls": 0,
            "estimated_cost_usd": "0",
            "case_patch": {
                "suggestion": {"next_action": "noop", "reason": "unknown_state", "state": state},
            },
            "followups": [],
        }
    facts = payload.get("facts") or {
        "gaps": ["missing_intake"],
        "clarifications": ["Нет разбора обращения."],
        "fields": [],
        "provenance": [],
    }
    new_state, action, reason = plan(facts, payload.get("findings") or [])
    if ctx.mode == "AUTO":
        patch = {"state": new_state, "next_action": action, "reason": reason}
        actions = ["advance_internal_state"]
    else:
        patch = {"suggestion": {"state": new_state, "next_action": action, "reason": reason}}
        actions = ["suggest_next"]
    follow = forward(payload, {"state": new_state if ctx.mode == "AUTO" else state})
    return {
        "actions": actions,
        "model_calls": 0,
        "estimated_cost_usd": "0",
        "case_patch": patch,
        "followups": [follow] if follow else [],
    }


def _clock_time(value: str) -> time:
    hour, minute = value.split(":", 1)
    return time(int(hour), int(minute))


def _quiet(local: datetime, quiet: dict) -> bool:
    start = _clock_time(quiet["start"])
    end = _clock_time(quiet["end"])
    current = local.timetz().replace(tzinfo=None)
    if start == end:
        return False
    if start < end:
        return start <= current < end
    return current >= start or current < end


_OFFSET = re.compile(r"^([+-])(\d{2}):(\d{2})$")


def _zone(name: str):
    """Fixed offsets always work. IANA names work where the host has a zone database."""
    match = _OFFSET.fullmatch(name or "")
    if match:
        sign, hour, minute = match.groups()
        delta = timedelta(hours=int(hour), minutes=int(minute))
        if sign == "-":
            delta = -delta
        if abs(delta) >= timedelta(hours=24):
            raise ValueError("offset out of range")
        return timezone(delta)
    return ZoneInfo(name)


def evaluate_sla(policy: dict | None, opened_at: datetime, now: datetime) -> dict:
    if not policy:
        return {"status": "unspecified", "deadline": None}
    try:
        zone = _zone(policy["timezone"])
    except (ZoneInfoNotFoundError, KeyError, ValueError):
        return {"status": "invalid", "deadline": None}
    deadline = opened_at + timedelta(hours=int(policy["deadline_hours"]))
    if now < deadline:
        return {"status": "within", "deadline": deadline.isoformat()}
    if _quiet(now.astimezone(zone), policy["quiet_hours"]):
        return {"status": "deferred", "deadline": deadline.isoformat()}
    return {"status": "breach", "deadline": deadline.isoformat()}


def handle_sla(payload: dict, ctx) -> dict:
    opened_raw = payload.get("opened_at")
    opened = datetime.fromisoformat(opened_raw) if opened_raw else ctx.now
    verdict = evaluate_sla(payload.get("sla_policy"), opened, ctx.now)
    effect = "recorded" if ctx.mode == "AUTO" else "draft"
    alert = None
    patch: dict = {"sla": {**verdict, "effect": effect}}
    if verdict["status"] == "breach" and ctx.mode == "AUTO":
        subject = payload.get("subject_id") or payload.get("case_id")
        alert = {
            "subject_id": subject,
            "dedupe_key": f"{subject}:{verdict['deadline']}",
            "body": "Срок по заданной политике SLA вышел. Письмо наружу не отправлялось.",
        }
    elif verdict["status"] == "breach":
        patch["suggestion"] = {
            "sla_draft": "Срок вышел. В режиме ASSIST напоминание только черновик, без отправки.",
            "deadline": verdict["deadline"],
        }
    follow = forward(payload, {})
    return {
        "actions": ["dedupe_alert"],
        "model_calls": 0,
        "estimated_cost_usd": "0",
        "case_patch": patch,
        "alert": alert,
        "followups": [follow] if follow else [],
    }


HANDLERS = {
    "smart_intake": handle_intake,
    "quality_inspector": handle_quality,
    "workflow_autopilot": handle_workflow,
    "sla_watchdog": handle_sla,
}
