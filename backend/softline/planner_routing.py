"""Select the loopback structured planner only after a hosted egress refusal before inference."""
from hashlib import sha256


def policy_stamp(agent):
    """A receipt is reusable by this hosted profile only under the same outbound policy."""
    return sha256((agent.provider_name + "\n" + agent.policy.model_dump_json()).encode()).hexdigest()


def cloud_history(previous, stamp):
    if not previous or (previous.get("telemetry") or {}).get("hosted_context_policy") == stamp:
        return previous, True
    # These two pointers are used by the server-side support lookup only. Never forward
    # quantities, pending quotes or candidate IDs derived from a locally handled turn.
    return {key: previous[key] for key in ("support_topic", "_open_support_case") if key in previous}, False


def hosted_did_not_call(trace):
    return (trace.get("provider") in {"openai", "gemini"} and trace.get("mode") == "api_degraded"
            and trace.get("model_status") == "outbound_blocked" and trace.get("model_applied") is False
            and type(trace.get("model_calls")) is int and trace["model_calls"] == 0)


def after_denial(planner, catalog, message, state, selected, baseline, check_active):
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
    return result, {"model_applied": False, "model_status": "outbound_blocked", **local}
