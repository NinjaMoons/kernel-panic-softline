"""Deterministic catalogue filtering and bounded bundle enumeration."""

from decimal import Decimal
from hashlib import sha256
from itertools import product
import re

from backend.domain import money

from .catalog import Catalog, CatalogItem, normalize
from .models import Assessment, CandidateSolution, ConstraintViolation, Need, Requirements, SolutionLine, Tradeoff


def supports(requested: str, confirmed: tuple[str, ...]) -> bool:
    target = normalize(requested)
    known = {normalize(value) for value in confirmed}
    if target in known:
        return True
    # Desktop family labels are useful without claiming an exact version or distro.
    return target == "windows" and any(re.fullmatch(r"windows \d+\+", label) for label in known)


def filter_item(need: Need, item: CatalogItem, revision: str) -> list[ConstraintViolation]:
    violations = []
    if item.unit is None:
        violations.append(("unit_unconfirmed", "Единица лицензирования отсутствует.", "Уточнить единицу в прайсе."))
    elif item.unit != need.unit:
        violations.append(("unit_mismatch", f"Единица прайса {item.unit}, требуется {need.unit}.",
                           "Уточнить число лицензируемых объектов."))
    if item.price is None or item.price <= 0:
        violations.append(("price_unavailable", "Нет подтверждённой цены.", "Запросить актуальный прайс."))
    absent = [name for name in need.platforms if not supports(name, item.platforms)]
    if absent:
        violations.append(("platform_unconfirmed", "Не подтверждены платформы " + ", ".join(absent) + ".",
                           "Подтвердить поддержку у менеджера или уточнить требуемую платформу."))
    missing = set(need.required_features) - item.features
    if missing:
        violations.append(("feature_unconfirmed", "Не подтверждены возможности " + ", ".join(sorted(missing)) + ".",
                           "Запросить подтверждение функций или снять ограничение явным решением."))
    field_evidence = {
        "unit_unconfirmed": ("pricing_unit", item.unit or ""),
        "unit_mismatch": ("pricing_unit", item.unit or ""),
        "price_unavailable": ("unit_price", ""),
        "platform_unconfirmed": ("compatibility", ", ".join(item.platforms)),
        "feature_unconfirmed": ("description", item.description),
    }
    return [
        ConstraintViolation(code=code, purpose=need.purpose, sku=item.sku, detail=detail,
                            possible_change=change, evidence=[item.evidence(revision, *field_evidence[code])])
        for code, detail, change in violations
    ]


def make_line(need: Need, item: CatalogItem, revision: str) -> SolutionLine:
    price = item.price
    unit = item.unit
    assert price is not None and unit is not None
    return SolutionLine(
        purpose=need.purpose, sku=item.sku, name=item.name, quantity=need.quantity, pricing_unit=unit,
        unit_price_rub=price, subtotal_rub=Decimal(money(price * need.quantity)),
        platforms=list(item.platforms), confirmed_features=sorted(item.features),
        evidence=[
            item.evidence(revision, "name", item.name),
            item.evidence(revision, "description", item.description),
            item.evidence(revision, "compatibility", ", ".join(item.platforms)),
            item.evidence(revision, "pricing_unit", unit),
            item.evidence(revision, "unit_price", money(price)),
        ],
    )


def solve(requirements: Requirements, catalog: Catalog, *, mode="recommend", compare_skus=()) -> Assessment:
    response = Assessment(
        mode=mode, status="no_feasible", catalog_revision=catalog.revision, requirements=requirements,
    )
    unknown = set(compare_skus) - {item.sku for item in catalog.items}
    if unknown:
        response.violations.append(ConstraintViolation(
            code="unknown_sku", detail="SKU вне действующего каталога " + ", ".join(sorted(unknown)) + ".",
            possible_change="Указать SKU из действующего прайса.",
        ))
        return response
    if requirements.require_product_interoperation and len(requirements.needs) > 1:
        response.violations.append(ConstraintViolation(
            code="interoperation_unconfirmed", detail="Совместная работа продуктов в каталоге не подтверждена.",
            possible_change="Запросить матрицу взаимной совместимости или явно разрешить независимый подбор.",
        ))
        return response

    pools = []
    for need in requirements.needs:
        pool = []
        reasons = []
        for item in catalog.items:
            if need.purpose not in item.purposes or (compare_skus and item.sku not in compare_skus):
                continue
            found = filter_item(need, item, catalog.revision)
            if found:
                reasons.extend(found)
            else:
                pool.append(make_line(need, item, catalog.revision))
        if not pool:
            response.violations.extend(reasons or [ConstraintViolation(
                code="purpose_unconfirmed", purpose=need.purpose,
                detail=f"Каталог не подтверждает подходящие позиции для {need.purpose}.",
                possible_change="Уточнить назначение или запросить дополненный каталог.",
            )])
        pools.append(pool)
    if response.violations:
        return response

    choices = []
    minimum = None
    for lines in product(*pools):
        if len({line.sku for line in lines}) != len(lines):
            continue
        total = sum((line.subtotal_rub for line in lines), Decimal(0))
        minimum = total if minimum is None else min(minimum, total)
        if requirements.budget_rub is not None and total > requirements.budget_rub:
            continue
        preference_matches = sum(
            len(set(need.preferred_features).intersection(line.confirmed_features))
            for need, line in zip(requirements.needs, lines)
        )
        fingerprint = "|".join([catalog.revision, *(f"{line.sku}:{line.quantity}" for line in lines)])
        choices.append(CandidateSolution(
            id="SA-" + sha256(fingerprint.encode()).hexdigest()[:10].upper(),
            lines=list(lines), total_rub=total, preference_matches=preference_matches,
        ))

    response.minimum_rub = minimum
    if not choices:
        if minimum is None:
            response.violations.append(ConstraintViolation(
                code="no_distinct_bundle", detail="Уникальный набор для всех назначений не найден.",
                possible_change="Уточнить назначения и состав комплекта.",
            ))
        else:
            gap = minimum - requirements.budget_rub
            response.violations.append(ConstraintViolation(
                code="budget", detail=f"Минимальный подтверждённый комплект дороже бюджета на {money(gap)} ₽.",
                possible_change=f"Рассмотреть бюджет от {money(minimum)} ₽ или изменить подтверждённое количество.",
            ))
        return response

    cheapest = min(option.total_rub for option in choices)
    if requirements.priority == "preferred_features":
        choices.sort(key=lambda option: (-option.preference_matches, option.total_rub, option.id))
    else:
        choices.sort(key=lambda option: (option.total_rub, -option.preference_matches, option.id))
    for option in choices[:3]:
        option.tradeoffs.append(Tradeoff(
            kind="price_delta", detail="Разница с самым дешёвым допустимым комплектом.",
            amount_rub=option.total_rub - cheapest,
            evidence=[fact for line in option.lines for fact in line.evidence if fact.field == "unit_price"],
        ))
        for need, line in zip(requirements.needs, option.lines):
            matched = set(need.preferred_features).intersection(line.confirmed_features)
            missing = set(need.preferred_features) - matched
            for kind, values in (("confirmed_features", matched), ("preference_gap", missing)):
                if values:
                    option.tradeoffs.append(Tradeoff(
                        kind=kind, detail=f"{line.sku} · " + ", ".join(sorted(values)),
                        evidence=[fact for fact in line.evidence if fact.field == "description"],
                    ))
        if len(option.lines) > 1:
            option.tradeoffs.append(Tradeoff(
                kind="interoperation_unconfirmed",
                detail="Платформы проверены по каждой позиции. Совместная работа продуктов не подтверждена.",
            ))
    response.status = "feasible"
    response.candidates = choices[:3]
    if requirements.commercial.model_dump(exclude_none=True):
        response.notices.append("Особые условия требуют решения менеджера. Суммы рассчитаны по каталогу.")
    return response
