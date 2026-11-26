"""Provider profiles and the limits around ModelGateway.

The business tools stay in Agent Core. This module only decides where a completion
call goes, how many times it may be attempted, and when to stop spending.
"""

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
import json
import logging
import os
import re
from time import perf_counter, sleep

import httpx

from .agent_core import ChatCompletions, ModelOutput, OllamaStructured
from .metrics import Rates, elapsed_ms


log = logging.getLogger("ik5.model_gateway")
ENV_NAME = re.compile(r"[A-Z_][A-Z0-9_]*")
PROFILES = {"local", "api"}


class GatewayLimit(ValueError):
    """Fail closed before another provider call. The message is a stable kind, not a secret."""

    def __init__(self, kind: str):
        self.kind = kind
        super().__init__(kind)


@dataclass(frozen=True)
class CallRecord:
    tool: str
    status: str
    attempts: int
    elapsed_ms: float


class GuardedGateway:
    """Retry only the HTTP round-trip. The order is still unchanged at this point."""

    def __init__(
        self, inner, *, max_calls: int = 32, max_retries: int = 1,
        retry_cap_seconds: float = 0.25, max_cost_usd: Decimal | None = None,
        rates: Rates | None = None, sleeper=sleep,
    ):
        if max_calls < 1 or max_retries < 0 or retry_cap_seconds < 0:
            raise ValueError("Gateway limits must be nonnegative")
        self.inner = inner
        self.max_calls = max_calls
        self.max_retries = max_retries
        self.retry_cap_seconds = retry_cap_seconds
        self.max_cost_usd = max_cost_usd
        self.rates = rates
        self._sleep = sleeper
        self.attempts = 0
        self.spent = Decimal(0)
        self.trace: list[CallRecord] = []
        self.render_verified_facts = bool(getattr(inner, "render_verified_facts", False))
        self.profile = getattr(inner, "profile", "custom")
        self.model = getattr(inner, "model", "")

    def request(self, name: str, prompt: str, data: dict, schema: dict) -> ModelOutput:
        if self.max_cost_usd is not None and self.spent >= self.max_cost_usd:
            self._record(name, "cost_limit", 0, 0)
            raise GatewayLimit("cost_limit")
        started = perf_counter()
        attempt = 0
        while True:
            if self.attempts >= self.max_calls:
                self._record(name, "call_limit", attempt, elapsed_ms(started))
                raise GatewayLimit("call_limit")
            self.attempts += 1
            attempt += 1
            try:
                output = self.inner.request(name, prompt, data, schema)
            except httpx.TimeoutException as error:
                if attempt <= self.max_retries:
                    continue
                self._record(name, "timeout", attempt, elapsed_ms(started))
                raise error
            except httpx.HTTPStatusError as error:
                code = error.response.status_code
                status = "rate_limit" if code == 429 else "http_status"
                if status == "rate_limit" or 500 <= code <= 599:
                    if attempt <= self.max_retries:
                        self._sleep(_retry_delay(error.response, self.retry_cap_seconds))
                        continue
                self._record(name, status, attempt, elapsed_ms(started))
                raise error
            except httpx.HTTPError as error:
                if attempt <= self.max_retries:
                    continue
                self._record(name, "transport", attempt, elapsed_ms(started))
                raise error
            status = _argument_status(output)
            if output.usage is not None and self.rates is not None:
                self.spent += Decimal(self.rates.estimate(output.usage))
            self._record(name, status, attempt, elapsed_ms(started))
            return output

    def _record(self, tool: str, status: str, attempts: int, elapsed: float):
        self.trace.append(CallRecord(tool, status, attempts, elapsed))
        log.info(
            "provider_call profile=%s model=%s tool=%s status=%s attempts=%s",
            self.profile, self.model, tool, status, attempts,
        )


def _argument_status(output: ModelOutput) -> str:
    if not isinstance(output.arguments, str):
        return "malformed"
    try:
        parsed = json.loads(output.arguments)
    except json.JSONDecodeError:
        return "malformed"
    return "ok" if isinstance(parsed, dict) else "malformed"


def _retry_delay(response, cap: float) -> float:
    raw = (response.headers.get("retry-after") or "").strip()
    if re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", raw):
        return min(float(raw), cap)
    return 0.0


def _bounded_int(name: str, default: int, low: int, high: int) -> int:
    raw = os.getenv(name)
    if raw is None or raw == "":
        return default
    if not re.fullmatch(r"[0-9]+", raw):
        raise ValueError(f"{name} must be an integer")
    value = int(raw)
    if not low <= value <= high:
        raise ValueError(f"{name} must be between {low} and {high}")
    return value


def _optional_cost() -> Decimal | None:
    raw = os.getenv("IK5_LLM_MAX_COST_USD", "").strip()
    if not raw:
        return None
    if not re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", raw):
        raise ValueError("IK5_LLM_MAX_COST_USD must be a nonnegative USD amount")
    try:
        return Decimal(raw)
    except InvalidOperation as error:
        raise ValueError("IK5_LLM_MAX_COST_USD must be a nonnegative USD amount") from error


def resolve_profile() -> str:
    """`IK5_LLM_PROFILE` wins. Without it, the historical provider name selects a profile."""
    profile = os.getenv("IK5_LLM_PROFILE", "").strip().lower()
    provider = os.getenv("IK5_LLM_PROVIDER", "openai").strip().lower()
    if profile:
        if profile not in PROFILES:
            raise ValueError("IK5_LLM_PROFILE must be local or api")
        return profile
    if provider == "ollama":
        return "local"
    if provider == "openai":
        return "api"
    raise ValueError("IK5_LLM_PROVIDER must be openai or ollama")


def gateway_from_env(timeout: float, rates: Rates | None = None) -> GuardedGateway | None:
    profile = resolve_profile()
    model = os.getenv("OPENAI_MODEL", "").strip()
    base = (os.getenv("OPENAI_BASE_URL") or "").strip()
    if not model:
        return None
    if profile == "local":
        inner = OllamaStructured(model, base or "http://127.0.0.1:11434", timeout)
    else:
        key_env = os.getenv("IK5_LLM_API_KEY_ENV", "OPENAI_API_KEY").strip()
        if not ENV_NAME.fullmatch(key_env):
            raise ValueError("IK5_LLM_API_KEY_ENV must name an environment variable")
        key = os.getenv(key_env, "")
        if not key:
            return None
        inner = ChatCompletions(key, model, (base or "https://api.openai.com/v1").rstrip("/"), timeout)
    inner.profile = profile
    return GuardedGateway(
        inner,
        max_calls=_bounded_int("IK5_LLM_MAX_CALLS", 32, 1, 500),
        max_retries=_bounded_int("IK5_LLM_MAX_RETRIES", 1, 0, 2),
        retry_cap_seconds=0.25,
        max_cost_usd=_optional_cost(),
        rates=rates,
    )
