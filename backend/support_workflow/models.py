"""Resolver-owned models. The bridge DTOs live in backend.support_contract."""

from enum import StrEnum
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, StringConstraints, model_validator

from ..dataset import StrictModel
from ..support_contract import (
    Blocker, Identifier, Missing, Result, Revision, Source, StepOutcome, SupportStep,
)


class Stage(StrEnum):
    TRIAGE = "triage"
    INVESTIGATING = "investigating"
    RESOLVED = "resolved"
    ESCALATED = "escalated"
    OPERATOR_ACTIVE = "operator_active"
    BOT_ACTIVE = "bot_active"
    CANCELLED = "cancelled"


ContextField = Literal["product", "symptom", "platform", "version"]
Severity = Literal["partial", "outage", "unknown"]
InputValue = Annotated[str, Field(min_length=1, max_length=120)]
EvidenceField = ContextField | Literal["severity"]

QUESTIONS: dict[Missing, str] = {
    "product": "Как называется приложение или какой у него SKU?",
    "symptom": "Что именно происходит при использовании приложения?",
    "platform": "Какая ОС и её версия на затронутых компьютерах?",
    "version": "Какая версия приложения установлена на затронутых компьютерах?",
    "document_version": "Какая версия документа указана в интерфейсе?",
}


class CaseCommand(StrictModel):
    request_id: UUID = Field(strict=False)
    revision: Revision


class OperatorCommand(CaseCommand):
    action: Literal["claim", "reply", "resolve", "return"]
    text: Annotated[str, StringConstraints(min_length=1, max_length=1200, strip_whitespace=True)] | None = None

    @model_validator(mode="after")
    def validate_text(self):
        if self.action in ("reply", "resolve") and not self.text:
            raise ValueError("A reply or resolution requires text")
        if self.action == "claim" and self.text is not None:
            raise ValueError("A claim only changes the case stage")
        return self


class Clarification(CaseCommand):
    product: InputValue | None = None
    symptom: InputValue | None = None
    platform: InputValue | None = None
    version: InputValue | None = None

    @model_validator(mode="after")
    def has_answer(self):
        if not (self.model_fields_set & {"product", "symptom", "platform", "version"}):
            raise ValueError("Include at least one answer. Use null for an unavailable value.")
        return self


class Facts(StrictModel):
    product: Identifier | None = None
    issue_type: Identifier | None = None
    symptom: Identifier | None = None
    platform: Identifier | None = None
    version: str | None = None
    severity: Severity = "unknown"


class Evidence(StrictModel):
    field: EvidenceField
    value: str
    from_clarification: bool = False


class Recommendation(SupportStep):
    instruction: str


class CompletedStep(StrictModel):
    recommendation: Recommendation
    result: StepOutcome


class Handoff(StrictModel):
    case_id: UUID = Field(strict=False)
    reason: Blocker
    summary: str
    facts: Facts
    evidence: tuple[Evidence, ...]
    completed: tuple[CompletedStep, ...]
    sources: tuple[Source, ...]
    unanswered: tuple[str, ...]
    pending_step_id: Identifier | None = None


class VerifiedStep(StrictModel):
    recommendation: Recommendation
    outcome: Result


class KnowledgeDraft(StrictModel):
    status: Literal["draft"] = "draft"
    title: str
    applicability: Facts
    completed: tuple[VerifiedStep, ...]
    sources: tuple[Source, ...]


class CaseSnapshot(StrictModel):
    session_id: UUID = Field(strict=False)
    case_id: UUID = Field(strict=False)
    revision: Revision = 0
    stage: Stage = Stage.TRIAGE
    facts: Facts = Field(default_factory=Facts)
    evidence: tuple[Evidence, ...] = ()
    history: tuple[CompletedStep, ...] = ()
    recommendation: Recommendation | None = None
    playbook_digest: str | None = None
    handoff: Handoff | None = None
    draft: KnowledgeDraft | None = None
    operator_resolution: str | None = None
