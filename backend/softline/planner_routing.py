"""Select the loopback structured planner only after a hosted egress refusal before inference."""
from hashlib import sha256
import json

from .enrichment_contract import content_digest


def policy_stamp(agent):
    """A receipt is reusable by this hosted profile only under the same outbound policy."""
    policy = agent.policy
    scope = {"provider": agent.provider_name, "revision": policy.revision,
             "question_hashes": sorted(set(policy.question_hashes)), "offer_ids": sorted(set(policy.offer_ids)),
             "fields": sorted(set(policy.fields))}
    return sha256(json.dumps(scope, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def exportable_fact(policy, message, revision, result):
    """A locally revalidated single card can seed a later hosted turn only if it was in export scope."""
    sources = result.get("sources") or []
    if result.get("status") != "answered" or len(sources) != 1 or not policy.approves(message, revision):
        return False
    source = sources[0]
    sku = source.get("offer_id")
    value = source.get("value")
    state = result.get("state") or {}
    return (sku in policy.offer_ids and source.get("locator") in policy.fields and source.get("revision") == revision
            and isinstance(value, str) and content_digest(value) == source.get("content_sha256")
            and state.get("candidate_ids") == [sku]
            and state.get("selected_offer_id") == sku)


def cloud_history(previous, stamp):
    if not previous:
        return previous, True
    whole = (previous.get("telemetry") or {}).get("hosted_context_policy") == stamp
    context = dict(previous) if whole else {
        key: previous[key] for key in ("support_topic", "_open_support_case") if key in previous
    }
    # An approved question can establish an exportable requirement even when a native
    # draft is refused. Its locally found offers and quote state have separate provenance.
    context.pop("agent_requirements", None)
    projection = previous.get("hosted_requirements") or {}
    if projection.get("policy") == stamp:
        context["agent_requirements"] = projection["values"]
    elif whole and "hosted_requirements" not in previous:
        # Native receipts written before separate projections held only the approved context.
        context["agent_requirements"] = previous.get("agent_requirements", {})
    return context, whole


def hosted_did_not_call(trace):
    return (trace.get("provider") in {"openai", "gemini"} and trace.get("mode") == "api_degraded"
            and trace.get("model_status") == "outbound_blocked" and trace.get("model_applied") is False
            and type(trace.get("model_calls")) is int and trace["model_calls"] == 0)


def after_denial(planner, catalog, message, state, selected, baseline, check_active, *, gate):
    if check_active:
        check_active()
    try:
        result, local = planner.refine(catalog, message, state, selected, baseline)
    except Exception:
        # Unclassified local failures may occur after dispatch; never invent counts or retry.
        result, local = baseline, {"mode": "model_fallback", "provider": "ollama", "model_status": "failed",
                                   "model_calls": None, "input_tokens": None, "output_tokens": None}
    if check_active:
        check_active()
    if local.get("mode") in {"local_model", "model_fallback"}:
        local = {**local, "hosted_gate": gate, "hosted_model_calls": 0}
    return result, {"model_applied": False, "model_status": "outbound_blocked", **local}
