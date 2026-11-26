"""Event-driven resolver implementing the Agent Core ResolverPort."""

from collections.abc import Callable
from hashlib import sha256
from pathlib import Path
from uuid import UUID, uuid4

from ..support_contract import Blocker, Source, StepOutcome, SupportCase, SupportReport, SupportStep
from .catalog import Catalog, CONTEXT_FIELDS, Playbook, Rule
from .journal import CaseUnavailable, Journal
from .models import (
    CaseCommand, CaseSnapshot, Clarification, CompletedStep, Evidence, Facts,
    Handoff, KnowledgeDraft, OperatorCommand, QUESTIONS, Recommendation, Stage, VerifiedStep,
)


class InvalidTransition(ValueError):
    """The command does not apply to the current stage or pending step."""


class RevisionConflict(InvalidTransition):
    """Reload the case before confirming a step or changing the case."""


class CaseCancelled(InvalidTransition):
    """The bridge projection is unavailable for a cancelled case."""


class RecommendationUnavailable(InvalidTransition):
    """The pending instruction lost its published source or applicability."""

    def __init__(self, case: CaseSnapshot):
        super().__init__("Pending instruction is no longer available")
        self.case_id = case.case_id
        self.revision = case.revision


BOT_STAGES = (Stage.TRIAGE, Stage.INVESTIGATING, Stage.BOT_ACTIVE)
MANUAL_STAGES = (Stage.ESCALATED, Stage.OPERATOR_ACTIVE)


class SupportResolver:
    """Call from the server with an authenticated session ID."""

    def __init__(self, database: Path, catalog: Catalog | None = None):
        self._catalog = catalog if catalog is not None else Catalog()
        self._journal = Journal(database)

    def published_sources(self) -> frozenset[tuple[str, str]]:
        return self._catalog.published_sources()

    def bind(self, connection):
        return self._journal.bind(connection)

    def open(self, session_id: UUID, report: SupportReport, *, handoff: bool = False) -> dict:
        report = SupportReport.model_validate(report.model_dump())
        event = "open_handoff" if handoff else "open"
        fingerprint = self._fingerprint(event, None, report.model_dump_json())
        with self._journal.write() as connection:
            existing = self._journal.replay(connection, session_id, report.request_id, fingerprint)
            if existing is not None:
                case = self._journal.latest(connection, session_id, existing)
            else:
                facts, evidence, unknown_version = self._catalog.extract(report.description)
                case = CaseSnapshot(
                    case_id=uuid4(), session_id=session_id, facts=facts, evidence=evidence,
                )
                if handoff:
                    case = self._escalate(case, "user_requested")
                elif self._catalog.foreign_product_name(report.description):
                    case = self._escalate(case, "unknown_product")
                elif unknown_version:
                    case = self._escalate(case, "unknown_version")
                else:
                    case = self._triage(case)
                self._journal.append(connection, case, report.request_id, fingerprint, event)
        return self._project(case)

    def get(self, session_id: UUID, case_id: UUID) -> dict:
        return self._project(self._journal.read(session_id, case_id))

    def latest_cases(self) -> list[CaseSnapshot]:
        return self._journal.latest_cases()

    def last_for_session(self, session_id: UUID) -> CaseSnapshot | None:
        return self._journal.last_for_session(session_id)

    def snapshot(self, session_id: UUID, case_id: UUID) -> CaseSnapshot:
        return self._journal.read(session_id, case_id)

    def active_for_session(self, session_id: UUID) -> CaseSnapshot | None:
        case = self.last_for_session(session_id)
        return case if case is not None and case.stage in BOT_STAGES else None

    def recommendation(
        self, session_id: UUID, case_id: UUID, *, revision: int,
    ) -> Recommendation | None:
        case = self._journal.read(session_id, case_id)
        self._require_visible(case)
        if case.revision != revision:
            raise RevisionConflict("Support case revision changed")
        return case.recommendation

    def clarify(self, session_id: UUID, case_id: UUID, answer: Clarification) -> dict:
        answer = Clarification.model_validate(answer.model_dump(exclude_unset=True))

        def apply(case: CaseSnapshot) -> CaseSnapshot:
            if case.stage != Stage.TRIAGE:
                raise InvalidTransition("Clarifications require a case in triage")
            facts = case.facts.model_dump()
            evidence = list(case.evidence)
            blockers: list[Blocker] = []
            for field, blocker in (
                ("product", "unknown_product"), ("version", "unknown_version"),
                ("symptom", "no_published_source"), ("platform", "no_published_source"),
            ):
                if field not in answer.model_fields_set:
                    continue
                value = getattr(answer, field)
                canonical = self._catalog.normalize(field, value) if value is not None else None
                facts[field] = canonical
                if canonical is None:
                    blockers.append(blocker)
                else:
                    evidence.append(Evidence(field=field, value=canonical, from_clarification=True))
            case = case.model_copy(update={
                "facts": self._catalog.classify(Facts(**facts)), "evidence": tuple(evidence),
            })
            return self._escalate(case, blockers[0]) if blockers else self._triage(case)

        return self._project(self._change(session_id, case_id, answer, "clarify", apply))

    def record(self, session_id: UUID, case_id: UUID, outcome: StepOutcome) -> dict:
        outcome = StepOutcome.model_validate(outcome.model_dump())

        def apply(case: CaseSnapshot) -> CaseSnapshot:
            pending = case.recommendation
            if pending is None or case.stage != Stage.INVESTIGATING or outcome.step_id != pending.step_id:
                raise InvalidTransition("Confirm the current step before advancing")
            playbook, blocker, sources = self._active_playbook(case)
            if blocker is not None:
                return self._escalate(case, blocker, sources)
            assert playbook is not None
            rule = playbook.rule(pending.step_id)
            if outcome.outcome == "resolved" and not rule.can_resolve:
                raise InvalidTransition("The current observation cannot confirm resolution")
            case = case.model_copy(update={
                "history": (*case.history, CompletedStep(recommendation=pending, result=outcome)),
            })
            if outcome.outcome == "resolved":
                draft = KnowledgeDraft(
                    title=f"Восстановление работы — {playbook.title}",
                    applicability=case.facts,
                    completed=tuple(
                        VerifiedStep(recommendation=item.recommendation, outcome=item.result.outcome)
                        for item in case.history
                    ),
                    sources=(playbook.source,),
                )
                return case.model_copy(update={
                    "stage": Stage.RESOLVED, "draft": draft, "recommendation": None,
                })
            branch = rule.on_not_applicable if outcome.outcome == "not_applicable" else rule.on_not_resolved
            case = case.model_copy(update={"recommendation": None})
            if branch is None:
                return self._escalate(case, "steps_exhausted", (playbook.source,))
            return self._offer(case, playbook, playbook.rule(branch))

        return self._project(self._change(session_id, case_id, outcome, "record", apply))

    def request_handoff(self, session_id: UUID, case_id: UUID, command: CaseCommand) -> dict:
        return self._project(self._change(
            session_id, case_id, command, "request_handoff",
            lambda case: self._escalate(case, "user_requested"),
        ))

    def handoff_unavailable(
        self, session_id: UUID, case_id: UUID, command: CaseCommand,
    ) -> dict:
        def apply(case: CaseSnapshot) -> CaseSnapshot:
            _, blocker, sources = self._active_playbook(case)
            return self._escalate(case, blocker or "no_published_source", sources)

        return self._project(self._change(session_id, case_id, command, "source_unavailable", apply))

    def hold(self, session_id: UUID, case_id: UUID, command: CaseCommand) -> CaseSnapshot:
        return self._change(
            session_id, case_id, command, "customer_waiting", lambda case: case,
            allowed=MANUAL_STAGES,
        )

    def operator(self, session_id: UUID, case_id: UUID, command: OperatorCommand) -> CaseSnapshot:
        def apply(case: CaseSnapshot) -> CaseSnapshot:
            latest = self.last_for_session(session_id)
            if latest is None or latest.case_id != case_id:
                raise CaseUnavailable("Support case is unavailable")
            if command.action == "claim":
                return case.model_copy(update={"stage": Stage.OPERATOR_ACTIVE})
            if command.action == "resolve":
                return case.model_copy(update={
                    "stage": Stage.RESOLVED, "operator_resolution": command.text,
                })
            if command.action == "return":
                return case.model_copy(update={"stage": Stage.BOT_ACTIVE})
            return case

        allowed = (Stage.ESCALATED,) if command.action == "claim" else (Stage.OPERATOR_ACTIVE,)
        return self._change(
            session_id, case_id, command, f"operator_{command.action}", apply, allowed=allowed,
        )

    def resume(self, session_id: UUID, case_id: UUID, report: SupportReport, revision: int) -> dict:
        def apply(case: CaseSnapshot) -> CaseSnapshot:
            facts, evidence, unknown_version = self._catalog.extract(report.description)
            new_facts = {
                field: value for field, value in facts.model_dump().items()
                if value is not None and value != "unknown"
            }
            base = case.facts
            if facts.product and facts.product != base.product:
                base = Facts()
            updated = case.model_copy(update={
                "stage": Stage.TRIAGE,
                "facts": self._catalog.classify(base.model_copy(update=new_facts)),
                "evidence": (*case.evidence, *evidence),
            })
            if self._catalog.foreign_product_name(report.description):
                return self._escalate(updated, "unknown_product")
            if unknown_version:
                return self._escalate(updated, "unknown_version")
            if case.handoff and case.handoff.reason == "steps_exhausted" and updated.facts == case.facts:
                return self._escalate(updated, "steps_exhausted")
            return self._triage(updated)

        return self._project(self._change(
            session_id, case_id, report, "resume", apply,
            allowed=(Stage.BOT_ACTIVE,), revision=revision,
        ))

    def cancel(self, session_id: UUID, case_id: UUID, command: CaseCommand) -> int:
        """Return the terminal cancellation revision."""
        case = self._change(
            session_id, case_id, command, "cancel",
            lambda current: current.model_copy(
                update={"stage": Stage.CANCELLED, "recommendation": None},
            ),
        )
        return case.revision

    def get_handoff(self, session_id: UUID, case_id: UUID) -> Handoff | None:
        """Read from an authenticated operator entry point."""
        return self._journal.read(session_id, case_id).handoff

    def get_knowledge_draft(self, session_id: UUID, case_id: UUID) -> KnowledgeDraft | None:
        """Read from an authenticated operator entry point."""
        return self._journal.read(session_id, case_id).draft

    @staticmethod
    def _fingerprint(event: str, case_id: UUID | None, payload: str) -> str:
        return sha256(f"{event}:{case_id}:{payload}".encode()).hexdigest()

    def _change(
        self,
        session_id: UUID,
        case_id: UUID,
        command: CaseCommand | StepOutcome | SupportReport,
        event: str,
        apply: Callable[[CaseSnapshot], CaseSnapshot],
        *,
        allowed: tuple[Stage, ...] = BOT_STAGES,
        revision: int | None = None,
    ) -> CaseSnapshot:
        expected_revision = revision if isinstance(command, SupportReport) else command.revision
        payload = command.model_dump_json(exclude_unset=True)
        if isinstance(command, SupportReport):
            payload = f"{expected_revision}:{payload}"
        fingerprint = self._fingerprint(event, case_id, payload)
        with self._journal.write() as connection:
            current = self._journal.latest(connection, session_id, case_id)
            if self._journal.replay(connection, session_id, command.request_id, fingerprint) is not None:
                return current
            if current.stage == Stage.CANCELLED:
                raise CaseCancelled("Support case was cancelled")
            if current.revision != expected_revision:
                raise RevisionConflict("Support case revision changed")
            if current.stage not in allowed:
                raise InvalidTransition("Action does not apply to the current support case stage")
            updated = apply(current).model_copy(update={"revision": current.revision + 1})
            self._journal.append(connection, updated, command.request_id, fingerprint, event)
        return updated

    @staticmethod
    def _missing(facts: Facts) -> list:
        return [field for field in CONTEXT_FIELDS if getattr(facts, field) is None]

    def _triage(self, case: CaseSnapshot) -> CaseSnapshot:
        if self._missing(case.facts):
            return case
        matches, blocker = self._catalog.match(case.facts)
        if blocker is not None:
            return self._escalate(case, blocker, tuple(p.source for p in matches))
        playbook = matches[0]
        return self._offer(case, playbook, playbook.steps[0])

    def _offer(self, case: CaseSnapshot, playbook: Playbook, rule: Rule) -> CaseSnapshot:
        recommendation = playbook.recommendation(rule)
        if recommendation is None:
            return self._escalate(case, "unsafe_step", (playbook.source,))
        return case.model_copy(update={
            "stage": Stage.INVESTIGATING,
            "recommendation": recommendation,
            "playbook_digest": playbook.digest,
        })

    def _active_playbook(
        self, case: CaseSnapshot,
    ) -> tuple[Playbook | None, Blocker | None, tuple[Source, ...]]:
        matches, blocker = self._catalog.match(case.facts)
        sources = tuple(p.source for p in matches)
        if blocker is not None:
            return None, blocker, sources
        if matches[0].digest != case.playbook_digest:
            return None, "no_published_source", sources
        return matches[0], None, sources

    def _require_visible(self, case: CaseSnapshot) -> None:
        if case.stage == Stage.CANCELLED:
            raise CaseCancelled("Support case was cancelled")
        if case.recommendation is not None and self._active_playbook(case)[0] is None:
            raise RecommendationUnavailable(case)

    def _project(self, case: CaseSnapshot) -> dict:
        self._require_visible(case)
        pending = case.recommendation
        stage = {
            Stage.OPERATOR_ACTIVE: Stage.ESCALATED,
            Stage.BOT_ACTIVE: Stage.TRIAGE,
        }.get(case.stage, case.stage)
        return SupportCase(
            case_id=case.case_id,
            session_id=case.session_id,
            stage=stage.value,
            revision=case.revision,
            missing=(self._missing(case.facts) or ["symptom"]) if stage == Stage.TRIAGE else [],
            step=SupportStep(
                step_id=pending.step_id, kind=pending.kind, source=pending.source,
            ) if pending is not None else None,
            completed=[item.result for item in case.history],
            handoff_reason=case.handoff.reason if stage == Stage.ESCALATED and case.handoff else None,
        ).model_dump()

    def _escalate(
        self, case: CaseSnapshot, reason: Blocker, candidates: tuple[Source, ...] = (),
    ) -> CaseSnapshot:
        pending = case.recommendation
        sources = (
            *(step.recommendation.source for step in case.history),
            *((pending.source,) if pending is not None else ()),
            *candidates,
        )
        unique = {(source.source_id, source.source_revision): source for source in sources}
        facts = case.facts
        summary = (
            f"SKU {facts.product or 'не указан'}, симптом {facts.symptom or 'не уточнён'}, "
            f"версия {facts.version or 'не указана'}, ОС {facts.platform or 'не уточнена'}. "
            f"Причина передачи {reason}. Выполнено проверок {len(case.history)}."
        )
        handoff = Handoff(
            case_id=case.case_id, reason=reason, summary=summary, facts=facts, evidence=case.evidence,
            completed=case.history, sources=tuple(unique.values()),
            unanswered=tuple(QUESTIONS[field] for field in self._missing(facts)),
            pending_step_id=pending.step_id if pending is not None else None,
        )
        return case.model_copy(update={
            "stage": Stage.ESCALATED, "handoff": handoff, "recommendation": None,
        })
