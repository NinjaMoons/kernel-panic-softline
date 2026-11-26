"""Bounded offline intake for explicit catalogue requirements in the synthetic demo."""

import re

from backend.intent import fold, join_thousands

from .catalog import FEATURE_MARKERS
from .models import Need, Requirements
from .planner import (
    PLATFORM, PURPOSE_WORDS, UNIT_WORDS, IntakePlan, NeedEvidence,
    UnconfirmedRequirements, amounts, merge_headcounts, verify_requirements,
)


def offline_plan(text, previous):
    normalized = fold(text)
    budgets = amounts(normalized)
    if len(budgets) > 1:
        raise UnconfirmedRequirements("budget")
    budget = next(iter(budgets), None)
    if previous and budget and re.fullmatch(
        r"(?:общий\s+)?(?:бюджет|лимит)\s+(?:до\s+)?[\d.,\s]+(?:тыс\w*\.?)?\s*(?:руб\w*|₽)?[.!]?",
        normalized,
    ):
        requirements = previous.model_copy(update={"budget_rub": budget})
        plan = IntakePlan(action="recommend", requirements=requirements, need_evidence=[])
        verify_requirements(plan, text, previous)
        return plan

    # "Как раньше договаривались, бюджет теперь N" keeps the confirmed needs and
    # replaces only the budget the customer restated. Any other residue still clarifies.
    if previous and len(budgets) == 1 and re.search(
        r"\b(?:как\s+раньше(?:\s+договаривал\w*)?|как\s+договаривал\w*|"
        r"остальн\w*\s+(?:как\s+раньше|без\s+изменен\w*)|прежн\w+\s+(?:комплект\w*|услови\w*))\b",
        normalized,
    ):
        residue = re.sub(
            r"\b(?:как\s+раньше(?:\s+договаривал\w*)?|как\s+договаривал\w*|"
            r"остальн\w*\s+(?:как\s+раньше|без\s+изменен\w*)|прежн\w+\s+(?:комплект\w*|услови\w*)|"
            r"бюджет\w*|лимит\w*|теперь|поменя\w*|смен\w*|оставь\w*|оставим|руб\w*|только)\b",
            " ", normalized,
        )
        residue = re.sub(r"[^a-zа-я]+", " ", residue)
        if not re.search(r"[a-zа-я]", residue):
            requirements = previous.model_copy(update={"budget_rub": budget})
            plan = IntakePlan(action="recommend", requirements=requirements, need_evidence=[])
            verify_requirements(plan, text, previous)
            return plan

    # Unrecognized qualifiers, exclusions and negotiated terms need an explicit clarification.
    residue = join_thousands(normalized)
    residue = PLATFORM.sub(" ", residue)
    # Remove complete neutral procurement phrases; unknown qualifiers still stop intake.
    residue = re.sub(r"\b(?:в пределах|для (?:одного |нашего )?отдела|что подойдет|"
                     r"какие варианты (?:есть|подойдут)|почтовых(?=\s+ящик)|при(?=\s+бюджет)|"
                     r"выделено|требуется|требуются)\b", " ", residue)
    for phrases in FEATURE_MARKERS.values():
        for phrase in phrases:
            residue = residue.replace(phrase, " ")
    for pattern in (*PURPOSE_WORDS.values(), *UNIT_WORDS.values()):
        residue = re.sub(rf"\b(?:{pattern})\b", " ", residue)
    residue = re.sub(r"\b(?:подбери\w*|подбор\w*|комплект\w*|нуж\w*|рабоч\w*|станци\w*|мест\w*|"
                     r"покаж\w*|вариант\w*|общ\w*|бюджет\w*|лимит\w*|тыс\w*|руб\w*|для|до|и|на|по|с|"
                     r"еще|ещё|также|тех|того|тем|же|самых|столько)\b", " ", residue)
    residue = re.sub(r"(?<![\w.,+-])\d+(?:[.,]\d+)?", " ", residue)
    if re.search(r"[а-яa-z]|[-+/<>]", residue):
        raise UnconfirmedRequirements("features", "terms")

    needs, evidence = [], []
    segments = re.split(r"(?<!\d)[.;!?]|\.(?=\s+[^\d])", normalized)
    independent = [part for part in segments if not any(
        re.search(rf"\b(?:{marker})\b", part) for marker in PURPOSE_WORDS.values()
    )]
    shared_counts = []
    for part in independent:
        worded = [(int(n), unit) for unit, marker in UNIT_WORDS.items()
                  for n in re.findall(rf"(?<![\d.,+-])(\d+)\s+(?:{marker})\b", part)]
        shared_counts.extend(merge_headcounts(worded, part))
    shared_platforms = [label for part in independent for label in PLATFORM.findall(part)]
    for segment in segments:
        purposes = [name for name, marker in PURPOSE_WORDS.items() if re.search(rf"\b(?:{marker})\b", segment)]
        if "server_protection" in purposes and "endpoint_protection" in purposes:
            purposes.remove("endpoint_protection")
        for purpose in purposes:
            worded = [(int(n), unit) for unit, marker in UNIT_WORDS.items()
                      for n in re.findall(rf"(?<![\d.,+-])(\d+)\s+(?:почтов\w*\s+)?(?:{marker})\b", segment)]
            counts = merge_headcounts(worded, segment)
            proof = segment.strip()
            if shared_counts or shared_platforms:
                proof = normalized
            counts += shared_counts
            if len(set(counts)) != 1:
                raise UnconfirmedRequirements("quantity", "unit")
            quantity, unit = counts[0]
            platforms = list(dict.fromkeys([*PLATFORM.findall(segment), *shared_platforms]))
            features = [key for key, phrases in FEATURE_MARKERS.items()
                        if any(phrase in segment for phrase in phrases)]
            if features and len(purposes) > 1:
                raise UnconfirmedRequirements("features")
            needs.append(Need(purpose=purpose, quantity=quantity, unit=unit, platforms=platforms,
                              required_features=features))
            evidence.append(NeedEvidence(purpose=purpose, text=proof))
    if not needs:
        raise UnconfirmedRequirements("purpose")
    plan = IntakePlan(action="recommend", requirements=Requirements(needs=needs, budget_rub=budget),
                      need_evidence=evidence)
    verify_requirements(plan, text, previous)
    return plan
