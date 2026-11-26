"""Run with python -m backend.support_workflow.demo from the repository root."""

from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from ..support_contract import Result, StepOutcome, SupportBridge, SupportReport
from .models import Clarification, QUESTIONS
from .resolver import SupportResolver


def run_case(resolver: SupportResolver, final_outcome: Result) -> None:
    session = uuid4()
    bridge = SupportBridge(resolver, lambda candidate: candidate == session, resolver.published_sources)
    description = "У нас после обновления перестало работать приложение на части компьютеров."
    case = bridge.open(session, SupportReport(request_id=uuid4(), description=description))
    print(f"\nКлиент: {description}")
    print(f"Resolver [{case.stage}]")
    for field in case.missing:
        print(QUESTIONS[field])

    print("Клиент: DeskPilot Demo 2.4.1 на Windows 11.")
    resolver.clarify(session, case.case_id, Clarification(
        request_id=uuid4(), revision=case.revision,
        product="DeskPilot Demo", platform="Windows 11", version="2.4.1",
    ))
    case = bridge.get(session, case.case_id)

    for result in ("not_resolved", final_outcome):
        assert case.stage == "investigating"
        recommendation = resolver.recommendation(session, case.case_id, revision=case.revision)
        assert recommendation is not None
        source = recommendation.source
        print(f"Resolver [{case.stage}] {source.source_id}@{source.source_revision}")
        print(recommendation.instruction)
        print(f"Синтетический ответ: {result}")
        case = bridge.record(session, case.case_id, StepOutcome(
            request_id=uuid4(), revision=case.revision, step_id=recommendation.step_id, outcome=result,
        ))

    print(f"Resolver [{case.stage}]")
    assert len(case.completed) == 2
    if final_outcome == "resolved":
        draft = resolver.get_knowledge_draft(session, case.case_id)
        assert case.stage == "resolved" and draft is not None and draft.status == "draft"
        print(draft.model_dump_json(indent=2))
    else:
        handoff = resolver.get_handoff(session, case.case_id)
        assert case.stage == "escalated" and handoff is not None and len(handoff.completed) == 2
        assert resolver.get_knowledge_draft(session, case.case_id) is None
        print(handoff.summary)


def main() -> None:
    with TemporaryDirectory() as directory:
        resolver = SupportResolver(Path(directory) / "support.sqlite3")
        run_case(resolver, "resolved")
        run_case(resolver, "not_resolved")


if __name__ == "__main__":
    main()
