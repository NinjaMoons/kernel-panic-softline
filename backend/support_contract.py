"""Agent-side contract for the separately owned Support Resolver."""

from collections.abc import Callable, Collection
from typing import Annotated, Literal, Protocol
from uuid import UUID

from pydantic import Field, model_validator

from .dataset import StrictModel


Identifier = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_:@-]{0,119}$")]
Revision = Annotated[int, Field(ge=0)]
StepKind = Literal["check_sku", "check_document_version", "confirm_payer", "verify_platform", "report_observation"]
Missing = Literal["product", "symptom", "platform", "version", "document_version"]
Result = Literal["resolved", "not_resolved", "not_applicable"]
Blocker = Literal["unknown_product", "unknown_version", "no_published_source", "source_conflict", "unsafe_step",
                  "steps_exhausted", "user_requested"]


class Source(StrictModel):
    source_id: Identifier
    source_revision: Identifier


class SupportReport(StrictModel):
    request_id: UUID = Field(strict=False)
    description: str = Field(min_length=4, max_length=1200)


class SupportStep(StrictModel):
    step_id: Identifier
    kind: StepKind
    source: Source


class StepOutcome(StrictModel):
    request_id: UUID = Field(strict=False)
    revision: Revision
    step_id: Identifier
    outcome: Result


class SupportCase(StrictModel):
    session_id: UUID = Field(strict=False)
    case_id: UUID = Field(strict=False)
    stage: Literal["triage", "investigating", "resolved", "escalated"]
    revision: Revision
    missing: list[Missing] = Field(default_factory=list, max_length=5)
    step: SupportStep | None = None
    completed: list[StepOutcome] = Field(default_factory=list, max_length=64)
    handoff_reason: Blocker | None = None

    @model_validator(mode="after")
    def stage_matches_result(self):
        if (self.stage == "triage") != bool(self.missing):
            raise ValueError("Triage returns missing fields")
        if (self.stage == "investigating") != (self.step is not None):
            raise ValueError("Investigation returns exactly one current step")
        if (self.stage == "escalated") != (self.handoff_reason is not None):
            raise ValueError("Escalation needs a typed blocker")
        return self


class ResolverPort(Protocol):
    """All calls are scoped by session; the resolver owns CAS, idempotency and persistence."""

    def open(self, session_id: UUID, report: SupportReport) -> dict: ...

    def get(self, session_id: UUID, case_id: UUID) -> dict: ...

    def record(self, session_id: UUID, case_id: UUID, outcome: StepOutcome) -> dict: ...


class SupportBridge:
    def __init__(
        self,
        resolver: ResolverPort,
        owns_session: Callable[[UUID], bool],
        published_sources: Callable[[], Collection[tuple[str, str]]],
    ):
        self.resolver = resolver
        self.owns_session = owns_session
        self.published_sources = published_sources

    def _authorize(self, session_id: UUID):
        if not self.owns_session(session_id):
            raise PermissionError("Session is unavailable")

    def _read(self, result: dict, session_id: UUID, case_id: UUID | None = None) -> SupportCase:
        case = SupportCase.model_validate(result)
        if case.session_id != session_id or (case_id is not None and case.case_id != case_id):
            raise PermissionError("Resolver returned a different session or case")
        if case.step and (case.step.source.source_id, case.step.source.source_revision) not in self.published_sources():
            raise ValueError("Step has no matching published source revision")
        return case

    def open(self, session_id: UUID, report: SupportReport) -> SupportCase:
        self._authorize(session_id)
        return self._read(self.resolver.open(session_id, report), session_id)

    def get(self, session_id: UUID, case_id: UUID) -> SupportCase:
        self._authorize(session_id)
        return self._read(self.resolver.get(session_id, case_id), session_id, case_id)

    def record(self, session_id: UUID, case_id: UUID, outcome: StepOutcome) -> SupportCase:
        self._authorize(session_id)
        return self._read(self.resolver.record(session_id, case_id, outcome), session_id, case_id)
