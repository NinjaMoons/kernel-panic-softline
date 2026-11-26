from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from math import ceil
import os
import re
from time import perf_counter


INPUT_RATE = "IK5_LLM_INPUT_USD_PER_MILLION"
OUTPUT_RATE = "IK5_LLM_OUTPUT_USD_PER_MILLION"
WINDOW = 1000


@dataclass(frozen=True)
class Usage:
    prompt_tokens: int
    completion_tokens: int

    @classmethod
    def from_response(cls, value):
        if not isinstance(value, dict):
            return None
        prompt = _usage_count(value, "prompt_tokens", "input_tokens")
        completion = _usage_count(value, "completion_tokens", "output_tokens")
        if all(type(count) is int and 0 <= count < 2**63 for count in (prompt, completion)):
            return cls(prompt, completion)
        return None


def _usage_count(payload: dict, *keys: str):
    for key in keys:
        if key in payload and payload[key] is not None:
            return payload[key]
    return None


@dataclass(frozen=True)
class Rates:
    input_usd: Decimal
    output_usd: Decimal

    @classmethod
    def from_env(cls):
        supplied = (os.getenv(INPUT_RATE), os.getenv(OUTPUT_RATE))
        if not all(supplied):
            return None
        try:
            if all(re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", rate.strip()) for rate in supplied):
                return cls(*(Decimal(rate) for rate in supplied))
        except InvalidOperation:
            pass
        raise ValueError(f"{INPUT_RATE} and {OUTPUT_RATE} must be nonnegative USD amounts")

    def estimate(self, usage: Usage) -> str:
        amount = (
            usage.prompt_tokens * self.input_usd + usage.completion_tokens * self.output_usd
        ) / 1_000_000
        return f"{amount:f}"


@dataclass(frozen=True)
class ProviderMeasurement:
    elapsed_ms: float
    succeeded: bool
    usage: Usage | None = None
    estimated_cost_usd: str | None = None


def combine_measurements(first: ProviderMeasurement | None, second: ProviderMeasurement | None):
    if first is None or second is None:
        return first or second
    usage = None
    if first.usage is not None and second.usage is not None:
        usage = Usage(first.usage.prompt_tokens + second.usage.prompt_tokens,
                      first.usage.completion_tokens + second.usage.completion_tokens)
    cost = None
    if first.estimated_cost_usd is not None and second.estimated_cost_usd is not None:
        cost = format(Decimal(first.estimated_cost_usd) + Decimal(second.estimated_cost_usd), "f")
    return ProviderMeasurement(first.elapsed_ms + second.elapsed_ms, first.succeeded and second.succeeded, usage, cost)


def elapsed_ms(start: float) -> float:
    return round((perf_counter() - start) * 1000, 3)


def timing(values: list[float]) -> dict:
    if not values:
        return {"p50_ms": None, "p95_ms": None}
    ordered = sorted(values)
    count = len(ordered)
    return {
        "p50_ms": ordered[ceil(count * 0.5) - 1],
        "p95_ms": ordered[ceil(count * 0.95) - 1],
    }


def summarize(rows: list) -> dict:
    attempts = [row for row in rows if row["provider_ms"] is not None]
    usage = [row for row in attempts if row["prompt_tokens"] is not None]
    estimates = [
        Decimal(row["estimated_cost_usd"]) for row in usage if row["estimated_cost_usd"] is not None
    ]
    return {
        "window": WINDOW,
        "turns": len(rows),
        "demo_turns": sum(row["mode"] == "demo" for row in rows),
        "llm_turns": sum(row["mode"] == "llm" for row in rows),
        "agent": timing([row["agent_ms"] for row in rows]),
        "provider": {
            "attempts": len(attempts),
            "failed_attempts": sum(row["provider_succeeded"] == 0 for row in attempts),
            **timing([row["provider_ms"] for row in attempts]),
        },
        "usage": {
            "reported_turns": len(usage),
            "prompt_tokens": sum(row["prompt_tokens"] for row in usage) if usage else None,
            "completion_tokens": sum(row["completion_tokens"] for row in usage) if usage else None,
            "estimated_turns": len(estimates),
            "estimated_cost_usd": f"{sum(estimates):f}" if estimates else None,
        },
    }
