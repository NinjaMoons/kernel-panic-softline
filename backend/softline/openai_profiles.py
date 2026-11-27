"""Admission rates (USD per million tokens) for the bounded Standard Responses path."""
from decimal import Decimal
import os
import re

from backend.metrics import INPUT_RATE, OUTPUT_RATE, Rates
from .run_budget import BudgetStop


DEFAULT_OPENAI_MODEL = "gpt-6.2-astra"
PILOT_CONSULT_MODEL = "gpt-6.2-sol"
# Short text only, fixed api.openai.com endpoint. Cover cache writes as well as regular input.
_STANDARD = {
    DEFAULT_OPENAI_MODEL: Rates(Decimal("20"), Decimal("40")),
    PILOT_CONSULT_MODEL: Rates(Decimal("5"), Decimal("10")),
    "gpt-6-luna": Rates(Decimal("0.25"), Decimal("0.50")),
}


def openai_rates(model: str, effort: str) -> Rates:
    if not isinstance(model, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}", model):
        raise BudgetStop("invalid_model")
    if effort not in ("low", "medium", "high"):
        raise BudgetStop("unsupported_reasoning_effort")
    floor = _STANDARD.get(model)
    if not any(name in os.environ for name in (INPUT_RATE, OUTPUT_RATE)):
        if floor is None:
            raise BudgetStop("unknown_rates")
        return floor
    try:
        explicit = Rates.from_env()
    except ValueError:
        raise BudgetStop("invalid_rates") from None
    if explicit is None or not all(0 < rate <= 1_000_000_000 for rate in (explicit.input_usd, explicit.output_usd)):
        raise BudgetStop("invalid_rates")
    if floor and (explicit.input_usd < floor.input_usd or explicit.output_usd < floor.output_usd):
        raise BudgetStop("rates_below_model_bound")
    return explicit
