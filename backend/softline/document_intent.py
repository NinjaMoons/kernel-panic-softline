"""Document intent belongs to the main consumer and runs before any anchor is chosen.

The vocabulary is the checked candidate softline-document-intent/0. ``answerable``
only names which packaged excerpt may be re-read. It is not the fact.
"""

import re
from dataclasses import dataclass
from typing import Literal

from .document_sources import anchor_for
from .enrichment_sources import resolve_anchor


INTENT_VERSION = "softline-document-intent/0"
Plan = Literal["commercial", "trial"]
Subject = Literal["activation", "access_email"]
Reason = Literal[
    "platform_missing", "plan_missing", "plan_ambiguous", "subject_missing",
    "subject_ambiguous", "unsupported_subject", "private_state", "failed_flow",
]

_PLATFORM = re.compile(r"softline\s+подписк")
_COMMERCIAL_PLATFORM = re.compile(r"коммерческ\w*(?:\s+верси\w*)?\s+подписк\w*\s+softline")
_TRIAL_PLATFORM = re.compile(r"пробн\w*(?:\s+верси\w*)?\s+подписк\w*")
_COMMERCIAL = re.compile(r"коммерческ|платн|после\s+оплат|оплат")
_TRIAL = re.compile(r"пробн|демоверси|\btrial\b")
_ACTIVATION = re.compile(r"активир|включа")
_EMAIL = re.compile(r"письм|почт|логин|парол|инструкц|данные\s+для\s+доступа|\bключ")
_PRIVATE = re.compile(
    r"\b(?:мо(?:й|я|ю|его|ей)|наш(?:а|у|его|ей)?)\s+(?:заказ|платеж|ключ|лицензи)"
    r"|заказ\w*\s*(?:№|#|номер)"
    r"|\bне\s+(?:приш|поступ)"
)
_FAILED = re.compile(r"не\s+(?:активир|сработ)|почему\s+не")
_UNSUPPORTED = re.compile(r"цен[аыу]|стоимость|возврат|продлен|совместим|отмен|скидк")


@dataclass(frozen=True)
class DocumentIntent:
    version: str
    disposition: Literal["answerable", "abstain"]
    plan: Plan | None
    subject: Subject | None
    reason: Reason | None
    platform_mentioned: bool


def _abstain(reason: Reason, *, platform: bool, plan: Plan | None = None, subject: Subject | None = None) -> DocumentIntent:
    return DocumentIntent(INTENT_VERSION, "abstain", plan, subject, reason, platform)


def classify_document_intent(query: str) -> DocumentIntent:
    """Classify one already-normalized utterance. Search results cannot override this."""
    platform = bool(
        _PLATFORM.search(query)
        or _COMMERCIAL_PLATFORM.search(query)
        or (_TRIAL_PLATFORM.search(query) and "softline" in query)
    )
    if not platform:
        return _abstain("platform_missing", platform=False)
    if _PRIVATE.search(query):
        return _abstain("private_state", platform=True)
    if _FAILED.search(query):
        return _abstain("failed_flow", platform=True)
    if _UNSUPPORTED.search(query):
        return _abstain("unsupported_subject", platform=True)
    plans = [name for name, pattern in (("commercial", _COMMERCIAL), ("trial", _TRIAL)) if pattern.search(query)]
    if len(plans) != 1:
        return _abstain("plan_ambiguous" if plans else "plan_missing", platform=True)
    subjects = [name for name, pattern in (("activation", _ACTIVATION), ("access_email", _EMAIL)) if pattern.search(query)]
    if len(subjects) != 1:
        return _abstain(
            "subject_ambiguous" if subjects else "subject_missing",
            platform=True, plan=plans[0],
        )
    return DocumentIntent(INTENT_VERSION, "answerable", plans[0], subjects[0], None, True)


def subscription_document(query: str) -> dict | None:
    """Answer from one re-read anchor, or abstain inside the subscriptions platform."""
    intent = classify_document_intent(query)
    if not intent.platform_mentioned:
        return None
    if intent.disposition != "answerable" or intent.plan is None or intent.subject is None:
        if intent.reason == "private_state":
            return None
        if intent.reason == "failed_flow":
            answer = "Общая справка об обычной активации не подтверждает, что произошло с этим обращением."
        else:
            answer = (
                "Справка «Softline Подписки» не даёт один ответ на эту формулировку. "
                "Нужны тип подписки, коммерческая или пробная, и один предмет: активация или письмо с доступом."
            )
        return {"answer": answer, "path": "C", "status": "unknown", "offers": [], "sources": []}
    anchor = anchor_for(intent.plan, intent.subject)
    if anchor is None:
        return {"answer": "Подтверждённый фрагмент справки сейчас недоступен.", "path": "C", "status": "unknown", "offers": [], "sources": []}
    excerpt = resolve_anchor(anchor.evidence, None)
    if excerpt != anchor.value or anchor.evidence.scope.offer_id is not None:
        return {"answer": "Подтверждённый фрагмент справки сейчас недоступен.", "path": "C", "status": "unknown", "offers": [], "sources": []}
    return {
        "answer": excerpt,
        "path": "C",
        "status": "answered",
        "offers": [],
        "sources": [{
            "offer_id": None,
            "url": anchor.evidence.url,
            "revision": anchor.evidence.revision,
            "locator": anchor.evidence.locator,
        }],
    }
