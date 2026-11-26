"""Declarative capability manifests. Default mode is OFF."""

from dataclasses import asdict, dataclass


@dataclass(frozen=True)
class Capability:
    id: str
    version: str
    category: str
    dependencies: tuple[str, ...]
    permissions: tuple[str, ...]
    triggers: tuple[str, ...]
    allowed_actions: tuple[str, ...]
    risk_tier: str
    default_mode: str
    estimated_cost_usd: str
    outcomes: tuple[str, ...]

    def public(self) -> dict:
        payload = asdict(self)
        for key, value in list(payload.items()):
            if isinstance(value, tuple):
                payload[key] = list(value)
        return payload


CAPABILITIES: tuple[Capability, ...] = (
    Capability(
        id="smart_intake",
        version="1.0.0",
        category="intake",
        dependencies=(),
        permissions=("read_request",),
        triggers=("case.submitted",),
        allowed_actions=("extract",),
        risk_tier="low",
        default_mode="OFF",
        estimated_cost_usd="0",
        outcomes=("facts", "gaps", "clarifications"),
    ),
    Capability(
        id="quality_inspector",
        version="1.0.0",
        category="quality",
        dependencies=("smart_intake",),
        permissions=("read_request", "read_server_totals"),
        triggers=("intake.completed",),
        allowed_actions=("deterministic_check",),
        risk_tier="low",
        default_mode="OFF",
        estimated_cost_usd="0",
        outcomes=("findings",),
    ),
    Capability(
        id="workflow_autopilot",
        version="1.0.0",
        category="workflow",
        dependencies=("smart_intake",),
        permissions=("read_case",),
        triggers=("intake.completed", "quality.completed"),
        allowed_actions=("suggest_next", "advance_internal_state"),
        risk_tier="low",
        default_mode="OFF",
        estimated_cost_usd="0",
        outcomes=("state", "next_action"),
    ),
    Capability(
        id="sla_watchdog",
        version="1.0.0",
        category="sla",
        dependencies=(),
        permissions=("read_sla_policy",),
        triggers=("sla.watch",),
        allowed_actions=("dedupe_alert",),
        risk_tier="low",
        default_mode="OFF",
        estimated_cost_usd="0",
        outcomes=("sla_status", "manager_alert"),
    ),
)

BY_ID = {item.id: item for item in CAPABILITIES}

# These effects stay on the commercial core and the existing approval services.
FORBIDDEN_ACTIONS = frozenset({
    "send_email",
    "crm_write",
    "publish",
    "mutate_order",
    "mutate_price",
    "approve_terms",
    "issue_document",
})


def allowed_actions(capability_id: str) -> frozenset[str]:
    item = BY_ID.get(capability_id)
    if item is None:
        return frozenset()
    return frozenset(item.allowed_actions)
