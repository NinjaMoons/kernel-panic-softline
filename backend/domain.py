from decimal import Decimal, ROUND_HALF_UP
from hashlib import sha256
import re
from typing import Annotated, Literal

from pydantic import Field, model_validator

from .dataset import Dataset, StrictModel


ConditionName = Literal["discount", "postpay", "priority"]
Decision = Literal["approve", "reject"]
CONDITIONS: dict[str, str] = {
    "discount": "Скидка",
    "postpay": "Постоплата",
    "priority": "Ускоренная активация",
}

CATALOG = {
    "TEAM": {
        "sku": "TEAM",
        "name": "Команда",
        "names": ("Команда",),
        "description": "Для совместной работы сотрудников и общих документов.",
        "aliases": "команд software офис сотрудник совместн продукт лиценз по",
        "price": Decimal("2400.00"),
    },
    "DESK": {
        "sku": "DESK",
        "name": "Сервис-деск",
        "names": ("Сервис-деск", "Сервис деск", "Сервисдеск"),
        "description": "Для обработки обращений и работы службы поддержки.",
        "aliases": "сервис helpdesk тикет служба заявк поддерж обращен",
        "price": Decimal("3600.00"),
    },
}

ARTICLES = [
    {
        "title": "Как подключаются лицензии",
        "body": "Годовые лицензии активируются в течение 3 рабочих дней после оформления.",
        "aliases": "срок актив подключ доступ лиценз",
    },
    {
        "title": "Условия оплаты",
        "body": "Стандартное условие — предоплата. Постоплату рассматривает менеджер.",
        "aliases": "оплат постоплат выстав счет счёт",
    },
    {
        "title": "Скидки и нестандартные условия",
        "body": "Индивидуальные скидки и ускоренную активацию согласует менеджер.",
        "aliases": "скид индивидуаль сроч ускор",
    },
]

BASELINE = Dataset("demo-v1", CATALOG, ARTICLES)

ADMIN_RULES = (
    "Скидка — от 1% до 10%, при запросе без процента — 5%. "
    "Постоплата — 15 календарных дней после активации. "
    "Ускоренная активация — 1 рабочий день после оформления."
)


class Term(StrictModel):
    status: Literal["pending", "approved", "rejected"] = "pending"
    requested_percent: Decimal | None = Field(default=None, strict=False, allow_inf_nan=False)
    requested_days: int | None = None


class Counteroffer(StrictModel):
    id: str
    terms: dict[ConditionName, Term]


Quantity = Annotated[int, Field(ge=1, le=10000)]


class UnresolvedItem(StrictModel):
    label: str = Field(min_length=1, max_length=200)
    quantity: Quantity | None = None


class LineBasis(StrictModel):
    sku: str
    quantity: int | None = None
    pricing_unit: str | None = None
    unit_price: str | None = None


class CommercialBasis(StrictModel):
    """Immutable commercial tuple a manager can approve."""

    catalog_revision: str
    base: str | None = None
    currency: Literal["RUB"] = "RUB"
    policy_revision: str
    lines: list[LineBasis] = Field(default_factory=list)


class Order(StrictModel):
    items: dict[str, Quantity | None] = Field(default_factory=dict)
    unassigned_quantity: Quantity | None = None
    unresolved: list[UnresolvedItem] = Field(default_factory=list)
    payer_id: str | None = None
    period: Literal["annual", "unsupported"] | None = None
    terms: dict[ConditionName, Term] = Field(default_factory=dict)
    support: Literal["pending", "resolved"] | None = None
    counteroffer: Counteroffer | None = None
    commercial_basis: CommercialBasis | None = None

    @model_validator(mode="before")
    @classmethod
    def read_legacy_order(cls, value):
        if not isinstance(value, dict) or "items" in value:
            return value
        data = dict(value)
        sku = data.pop("sku", None)
        quantity = data.pop("quantity", None)
        if sku:
            data["items"] = {sku: quantity}
        elif quantity is not None:
            data["unassigned_quantity"] = quantity
        return data

    @property
    def sku(self) -> str | None:
        return next(iter(self.items)) if len(self.items) == 1 else None

    @property
    def quantity(self) -> int | None:
        if not self.items:
            return self.unassigned_quantity
        return self.items.get(self.sku)


def money(amount: Decimal) -> str:
    return str(amount.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def words(text: str) -> set[str]:
    terms = set(re.findall(r"[а-яa-z0-9]+", text.lower().replace("ё", "е")))
    return terms - {"и", "в", "на", "за", "как", "для", "с", "к", "не", "а", "о", "об", "от", "до", "из"}


def match_score(query: str, candidate: str) -> int:
    candidates = words(candidate)
    return sum(
        term in candidates or (
            len(term) >= 4 and any(term[:4] == other[:4] for other in candidates)
        )
        for term in words(query)
    )


def search_catalog(query: str, dataset: Dataset) -> list[dict]:
    matches = []
    for item in dataset.products.values():
        score = match_score(query, f"{item['name']} {item['aliases']} {item['sku']}")
        if score:
            matches.append((score, {
                "sku": item["sku"],
                "name": item["name"],
                "description": item["description"],
                "unit_price": money(item["price"]) if item["price"] is not None else None,
            }))
    return [item for _, item in sorted(matches, key=lambda row: -row[0])]


def search_knowledge(query: str, published: list[dict], dataset: Dataset) -> list[dict]:
    matches = []
    for article in [*dataset.articles, *published]:
        score = match_score(
            query, f"{article['title']} {article.get('aliases', article['body'])}"
        )
        if score:
            matches.append((score, {"title": article["title"], "body": article["body"]}))
    return [item for _, item in sorted(matches, key=lambda row: -row[0])[:2]]


def condition_description(name: ConditionName, term: Term) -> str:
    if name == "discount":
        percent = term.requested_percent
        return f"Скидка {percent:f}%" if percent is not None else "Скидка 5% по демо-правилу"
    if name == "postpay":
        if term.requested_days is not None and term.requested_days != 15:
            return f"Запрошенная отсрочка (календарные дни): {term.requested_days}"
        return "Постоплата через 15 календарных дней после активации"
    if term.requested_days is not None and term.requested_days != 1:
        return f"Запрошенный срок активации (рабочие дни): {term.requested_days}"
    return "Активация за 1 рабочий день после оформления"


def approval_error(name: ConditionName, term: Term) -> str | None:
    percent = term.requested_percent
    if name == "discount" and percent is not None and not 1 <= percent <= 10:
        return "По демо-правилу можно одобрить скидку от 1% до 10%."
    if name == "postpay" and term.requested_days not in (None, 15):
        return "По демо-правилу можно одобрить постоплату на 15 дней."
    if name == "priority" and term.requested_days not in (None, 1):
        return "По демо-правилу можно одобрить активацию за 1 рабочий день."
    return None


def priced_items(order: Order, dataset: Dataset) -> list[dict]:
    period_matches = (order.period == "annual") if dataset.annual else order.period is None
    if not period_matches:
        return []
    result = []
    for sku, quantity in order.items.items():
        product = dataset.products.get(sku)
        if not product or product["price"] is None or quantity is None:
            return []
        price = product["price"]
        line = {
            "sku": sku, "name": product["name"], "quantity": quantity,
            "unit_price": money(price), "subtotal": money(price * quantity),
        }
        if product.get("pricing_unit"):
            line["pricing_unit"] = product["pricing_unit"]
        result.append(line)
    return result


def standard_estimate(order: Order, dataset: Dataset) -> str | None:
    items = priced_items(order, dataset)
    return money(sum(Decimal(item["subtotal"]) for item in items)) if items else None


def manager_review_pending(order: Order) -> bool:
    return order.support == "pending" or (
        order.counteroffer is None and any(term.status == "pending" for term in order.terms.values())
    )


def resolve_counteroffer(order: Order, accept: bool) -> Order:
    offer = order.counteroffer
    if offer is None:
        raise ValueError("No counteroffer to resolve")
    updated = order.model_copy(deep=True)
    for name, proposed in offer.terms.items():
        if accept:
            updated.terms[name] = proposed.model_copy()
        else:
            updated.terms[name].status = "rejected"
    updated.counteroffer = None
    return updated


def policy_revision() -> str:
    return sha256(ADMIN_RULES.encode()).hexdigest()[:16]


def make_commercial_basis(order: Order, dataset: Dataset) -> CommercialBasis:
    lines = []
    for sku, quantity in order.items.items():
        product = dataset.products.get(sku) or {}
        price = product.get("price")
        lines.append(LineBasis(
            sku=sku,
            quantity=quantity,
            pricing_unit=product.get("pricing_unit"),
            unit_price=money(price) if price is not None else None,
        ))
    return CommercialBasis(
        catalog_revision=dataset.revision,
        base=standard_estimate(order, dataset),
        policy_revision=policy_revision(),
        lines=lines,
    )


def bind_review_basis(before: Order, after: Order, dataset: Dataset) -> Order:
    """Pin the reviewed price only when the pending order itself changes.

    A catalog switch must not rewrite the pin or the saved order by itself.
    """
    updated = after.model_copy(deep=True)
    content_changed = (
        before.items != updated.items
        or before.unresolved != updated.unresolved
        or before.unassigned_quantity != updated.unassigned_quantity
        or before.terms != updated.terms
        or before.support != updated.support
        or before.payer_id != updated.payer_id
        or before.period != updated.period
        or before.counteroffer != updated.counteroffer
    )
    if manager_review_pending(updated):
        if content_changed or updated.commercial_basis is None:
            updated.commercial_basis = make_commercial_basis(updated, dataset)
    elif updated.commercial_basis is not None:
        updated.commercial_basis = None
    return updated


def commercial_context(order: Order, dataset: Dataset) -> dict:
    current = make_commercial_basis(order, dataset)
    pinned = order.commercial_basis
    return {
        "catalog_revision": current.catalog_revision,
        "currency": current.currency,
        "base": current.base,
        "policy_revision": current.policy_revision,
        "lines": [line.model_dump() for line in current.lines],
        "pinned_catalog_revision": None if pinned is None else pinned.catalog_revision,
        "pinned_base": None if pinned is None else pinned.base,
        "stale": bool(manager_review_pending(order) and pinned is not None and pinned != current),
    }


def calculate_quote(order: Order, dataset: Dataset) -> dict | None:
    if order.unresolved or order.counteroffer is not None or manager_review_pending(order):
        return None
    items = priced_items(order, dataset)
    if not items:
        return None
    estimate = money(sum(Decimal(item["subtotal"]) for item in items))
    discount = order.terms.get("discount")
    percent = Decimal(0)
    if discount and discount.status == "approved":
        percent = discount.requested_percent if discount.requested_percent is not None else Decimal(5)
    reduction = Decimal(money(Decimal(estimate) * percent / 100))
    postpay = order.terms.get("postpay")
    priority = order.terms.get("priority")
    single = items[0] if len(items) == 1 else {}
    payer = (dataset.payers or {}).get(order.payer_id)
    return {
        "items": items,
        "product": single.get("name"),
        "sku": single.get("sku"),
        "quantity": single.get("quantity"),
        "period": "12 месяцев" if dataset.annual else "Период в каталоге не указан",
        "unit_price": single.get("unit_price"),
        "payer": {"company": payer.company, "tax_id_demo": payer.tax_id_demo} if payer else None,
        "subtotal": estimate,
        "discount_percent": f"{percent:f}",
        "discount": money(reduction),
        "total": money(Decimal(estimate) - reduction),
        "catalog_revision": dataset.revision,
        "payment": condition_description("postpay", postpay)
        if postpay and postpay.status == "approved" else "Предоплата",
        "delivery": condition_description("priority", priority)
        if priority and priority.status == "approved" else (
            "Активация за 3 рабочих дня после оформления" if dataset.annual else "Срок уточняется"
        ),
    }


def escalate_to_manager(order: Order, support_requested: bool = False) -> list[str]:
    if support_requested:
        order.support = "pending"
    reasons = [
        condition_description(name, term)
        for name, term in order.terms.items()
        if term.status == "pending" and order.counteroffer is None
    ]
    if order.support == "pending":
        reasons.append("Вопрос для менеджера")
    return reasons


def reopen_terms(before: Order, after: Order) -> bool:
    fields = ("items", "unassigned_quantity", "unresolved", "period", "payer_id")
    changed = any(getattr(after, name) != getattr(before, name) for name in fields)
    if changed:
        for term in after.terms.values():
            term.status = "pending"
    return changed


def invalidate_counteroffer(before: Order, after: Order, order_changed: bool) -> bool:
    if before.counteroffer and (order_changed or after.terms != before.terms or after.support != before.support):
        after.counteroffer = None
        return True
    return False


def selection_pattern(item: dict) -> str:
    terms = sorted((item["sku"], *item["names"]), key=len, reverse=True)
    alternatives = "|".join(re.escape(term.casefold().replace("ё", "е")) for term in terms)
    return rf"\b(?:{alternatives})\b"


def mentioned_products(normalized: str, dataset: Dataset) -> list[str]:
    return [
        sku for sku, product in dataset.products.items()
        if re.search(selection_pattern(product), normalized)
    ]


# Generic catalog words are not enough to choose a SKU. A short token such as
# "vpn" counts only when it belongs to exactly one product name.
_GENERIC_CATALOG_TOKENS = frozenset({
    "endpoint", "server", "office", "remote", "access", "mail", "guard", "device",
    "control", "team", "backup", "gateway", "lite", "basic", "pro", "suite", "monitor",
    "windows", "linux", "cloud",
})
_COLLECTIVE_QUANTITIES = {
    "двоих": 2, "троих": 3, "четверых": 4, "пятерых": 5, "шестерых": 6,
    "семерых": 7, "восьмерых": 8, "девятерых": 9, "десятерых": 10,
}
PRIOR_HEADCOUNT = re.compile(
    r"\b(?:как\s+раньше(?:\s+договаривал\w*)?|как\s+договаривал\w*|на\s+тех\s+же|"
    r"столько\s+же|как\s+в\s+прошл\w+)\b"
)


def distinctive_catalog_skus(normalized: str, dataset: Dataset) -> list[str]:
    """SKUs named by a unique Latin token in the catalog name, including «впн» for VPN."""
    tokens = set(re.findall(r"[a-z]{3,}", normalized))
    if re.search(r"\bвпн\b", normalized):
        tokens.add("vpn")
    owners: dict[str, set[str]] = {}
    for sku, product in dataset.products.items():
        blob = " ".join(product.get("names") or (product.get("name") or "",))
        for token in set(re.findall(r"[a-z]{3,}", blob.casefold())):
            if token in _GENERIC_CATALOG_TOKENS or (len(token) < 4 and token != "vpn"):
                continue
            owners.setdefault(token, set()).add(sku)
    unique = {token: next(iter(skus)) for token, skus in owners.items() if len(skus) == 1}
    found = []
    for token in tokens:
        sku = unique.get(token)
        if sku and sku not in found:
            found.append(sku)
    return found


def _collective_quantities(normalized: str) -> list[str]:
    found = []
    for token, value in _COLLECTIVE_QUANTITIES.items():
        if re.search(rf"\b(?:на|по)\s+{token}\b", normalized):
            found.append(str(value))
    return found


NUMBER = r"((?:минус\s+|[-−]\s*)?\d+(?:[.,]\d+)?)"
UNIT = r"(?:сотрудник\w*|лицензи\w*|пользовател\w*|мест\b|шт\b|штук\w*)"
QUANTITY_VALUE = rf"{NUMBER}\b(?![.,]\d|\s*(?:%|₽|руб|копе|день|дн|мес|год|лет))"
QUANTITY_WARNING = "Укажите целое количество от 1 до 10 000."


def quantity_value(values: list[str]) -> int | None:
    quantities = {
        int(value) if len(value) <= 8 and value.isdecimal() else -1
        for value in values
    }
    if len(quantities) == 1 and 1 <= (quantity := quantities.pop()) <= 10000:
        return quantity
    return None


def requested_quantities(normalized: str, product_pattern: str) -> list[str]:
    matches = re.findall(
        rf"(?<![\w.,]){NUMBER}\s*{UNIT}"
        rf"|\b(?:количество|увелич\w*|измен\w*|сократ\w*|теперь|лучше|верни\w*)\s+(?:до\s+|на\s+)?{QUANTITY_VALUE}"
        rf"|\bнужно\s+(?:на\s+)?{QUANTITY_VALUE}"
        rf"|(?<![\w.,]){NUMBER}\s+{product_pattern}"
        rf"|{product_pattern}\s+(?:на|до)\s+{QUANTITY_VALUE}",
        normalized,
    )
    values = [next(filter(None, fields)) for fields in matches]
    values.extend(_collective_quantities(normalized))
    if not values and (bare := re.fullmatch(rf"\s*{NUMBER}[.!]?\s*", normalized)):
        values.append(bare[1])
    if re.search(r"\bминус\s+(?:\w+\s+)?лицензи\w*\b", normalized):
        values.append("-1")
    return values


def _directed_quantity(normalized: str) -> int | None:
    if not re.search(r"\b(?:увелич\w*|уменьш\w*|сокра\w*)\b", normalized):
        return None
    if re.search(r"\b(?:или|либо)\b", normalized):
        return None
    match = re.search(r"\bдо\s+(\d{1,5})\b", normalized)
    if match is None:
        return None
    value = int(match.group(1))
    return value if 1 <= value <= 10000 else None


def _catalog_lines(text: str, dataset: Dataset) -> list[tuple[int, str, str | None]]:
    """Quantity plus a name. A name that is not in the catalog stays unresolved."""
    folded = " ".join(text.casefold().replace("ё", "е").split())
    if not re.search(r"\b(?:закаж\w*|заказ\w*|оформ\w*|оцен\w*|нужн\w*|кп\b|добав\w*)\b", folded):
        return []
    chunks = re.split(r"\s*(?:,|;|\sи\s|вместе\s+с)\s*", text, flags=re.IGNORECASE)
    lines = []
    for chunk in chunks:
        match = re.search(
            r"(?<![\w.,])(\d+)\s*(?:штук\w*|шт\.?|час(?:а|ов)?|лицензи\w*|сотрудник\w*)\s+"
            r"([A-Za-zА-Яа-яЁё][^,.]*)"
            r"|(?<![\w.,])(\d+)\s+([A-Za-zА-Яа-яЁё][^,.]*)",
            chunk.strip(),
            flags=re.IGNORECASE,
        )
        if match is None:
            continue
        raw_quantity = match.group(1) or match.group(3)
        raw_label = match.group(2) or match.group(4) or ""
        quantity = int(raw_quantity)
        label = re.split(
            r"\s+(?:посчита\w*|оцен\w*|нужн\w*|прошу|просим|скидк\w*|оформ\w*)\b",
            raw_label.strip(),
            maxsplit=1,
            flags=re.IGNORECASE,
        )[0].strip(" .")
        if not label or not 1 <= quantity <= 10000:
            continue
        named = mentioned_products(" ".join(label.casefold().replace("ё", "е").split()), dataset)
        lines.append((quantity, label, named[0] if len(named) == 1 else None))
    return lines


def update_items(order: Order, text: str, normalized: str, dataset: Dataset, warnings: list[str]):
    if (
        re.search(r"\b(?:увелич\w*|уменьш\w*|сокра\w*|измен\w*\s+количеств)\b", normalized)
        and re.search(r"\b(?:или|либо)\b", normalized)
    ):
        warnings.append("Уточните одно количество. Заявка не изменена.")
        return
    parsed = _catalog_lines(text, dataset)
    known = [line for line in parsed if line[2] is not None]
    unknown = [line for line in parsed if line[2] is None and len(line[1].split()) >= 2]
    if known and unknown:
        order.items = {sku: quantity for quantity, _label, sku in known}
        order.unresolved = [UnresolvedItem(label=label, quantity=quantity) for quantity, label, _sku in unknown]
        order.unassigned_quantity = None
        warnings.append(
            "В каталоге нет: " + ", ".join(f"{item.quantity} × {item.label}" for item in order.unresolved)
            + ". Итоговое КП по неизвестной части не выпускается."
        )
        return
    if len(known) >= 2 and not unknown and len(known) == len(parsed):
        order.items = {sku: quantity for quantity, _label, sku in known}
        order.unresolved = []
        order.unassigned_quantity = None
        return

    chosen = mentioned_products(normalized, dataset)
    removing = re.search(r"\b(?:удал\w*|убери\w*|убрать|исключ\w*)\b", normalized)
    adding = re.search(r"\b(?:добав\w*|включ\w*)\b", normalized)
    if removing:
        if adding or not chosen or re.match(r"^(?:как|можно\s+ли)\b", normalized):
            warnings.append("Для удаления укажите названия или SKU позиций в отдельном сообщении.")
        else:
            removed = [sku for sku in chosen if sku in order.items]
            if removed:
                for sku in removed:
                    del order.items[sku]
                warnings.append("Удалены позиции: " + ", ".join(removed) + ".")
            else:
                warnings.append("Указанных позиций в заявке нет.")
        return

    if re.search(r"\b(?:оформ\w*|добав\w*|включ\w*|кп\b|счет\w*)\b", normalized):
        for sku in distinctive_catalog_skus(normalized, dataset):
            if sku not in chosen:
                chosen.append(sku)

    if len(chosen) > 1:
        revised = dict(order.items) if adding else {}
        for sku in chosen:
            pattern = selection_pattern(dataset.products[sku])
            counts = re.findall(rf"(?<![\w.,]){NUMBER}\s*(?:{UNIT})?\s+{pattern}", normalized)
            revised[sku] = quantity_value(counts)
        if any(revised[sku] is None for sku in chosen):
            warnings.append("Укажите целое количество перед названием каждого товара.")
            # Incomplete multi-SKU edits must not leave null quantities on the order.
            return
        order.items = revised
        order.unassigned_quantity = None
        return

    if not chosen and not order.items and dataset.annual:
        matches = search_catalog(text, dataset)
        if len(matches) == 1:
            chosen = [matches[0]["sku"]]

    sku = chosen[0] if chosen else order.sku
    directed = _directed_quantity(normalized)
    if directed is not None and sku and len(chosen) <= 1 and (sku in order.items or chosen):
        order.items[sku] = directed
        order.unresolved = []
        order.unassigned_quantity = None
        return
    pattern = selection_pattern(dataset.products[sku]) if sku else r"(?!)"
    counts = requested_quantities(normalized, pattern)
    quantity = quantity_value(counts)
    if (
        sku and adding and sku not in order.items and not counts and PRIOR_HEADCOUNT.search(normalized)
    ):
        agreed = {qty for qty in order.items.values() if isinstance(qty, int) and qty > 0}
        if len(agreed) == 1:
            order.items[sku] = agreed.pop()
            order.unassigned_quantity = None
            return
        if len(agreed) > 1:
            warnings.append("В заявке несколько количеств. Уточните, сколько добавить.")
            return
    if sku:
        if len(order.items) > 1 and sku not in order.items and not adding:
            warnings.append("Чтобы добавить новый товар к заявке, напишите «Добавь» и укажите количество.")
            return
        previous_quantity = order.items.get(sku)
        if sku not in order.items and not adding:
            previous_quantity = order.quantity
            order.items.clear()
        order.items[sku] = quantity if counts else previous_quantity
        order.unassigned_quantity = None
    elif len(order.items) > 1 and counts:
        warnings.append("Укажите SKU позиции, для которой нужно изменить количество.")
        return
    elif counts:
        order.unassigned_quantity = quantity

    if counts and quantity is None:
        warnings.append(QUANTITY_WARNING)


def update_order(order: Order, text: str, dataset: Dataset) -> tuple[Order, list[str]]:
    updated = order.model_copy(deep=True)
    normalized = text.casefold().replace("ё", "е")
    warnings = []
    update_items(updated, text, normalized, dataset, warnings)
    annual_yes = (
        dataset.annual and order.items and all(order.items.values())
        and not order.period and normalized.strip(".! ") == "да"
    )
    unsupported = re.search(
        r"\b(?:не\s+на\s+год\b|на\s+месяц\b|помесяч\w*"
        r"|\d+\s+(?:года|лет)\b|(?<!\d)(?!12\s)\d+\s+месяц\w*)",
        normalized,
    )
    if unsupported:
        updated.period = None
        warnings.append(
            "В каталоге доступен годовой период." if dataset.annual else "Каталог не подтверждает выбранный период."
        )
        if not dataset.annual:
            # Prevent the per-unit estimate from being advertised as a price for a different period.
            updated.period = "unsupported"
    elif annual_yes or re.search(r"\b(?:на\s+год\b|годов\w*|12\s+месяц\w*)", normalized):
        updated.period = "annual"
        if not dataset.annual:
            warnings.append("Каталог не подтверждает цену за год. Уточните период у менеджера.")
    elif not dataset.annual and re.search(r"\b(?:по\s+каталогу|без\s+указания\s+периода)\b", normalized):
        updated.period = None

    if dataset.payers is not None:
        payer_intent = re.search(
            r"\b(?:для\s+ооо\b|юрлицо\b|юридическ\w+\s+лицо\b|плательщик\w*\b|^ооо\b)",
            normalized,
        )
        if payer_intent:
            payers = [
                key for key, payer in dataset.payers.items()
                if re.search(r"\b" + re.escape(payer.company.casefold().replace("ё", "е")) + r"\b", normalized)
            ]
            withheld = re.search(r"\b(?:без\s+плательщика|не\s+укажу|не\s+указывайте)\b", normalized)
            updated.payer_id = payers[0] if len(payers) == 1 and not withheld else None

    order_changed = reopen_terms(order, updated)

    asks_about_terms = bool(re.match(
        r"(?:как\b|что\s+такое\b|каки[ея]\b|есть\s+ли\b|расскажите\b)", normalized,
    )) and not re.search(r"\b(?:хочу|нужн\w*|прошу|добав\w*|оформ\w*)\b", normalized)
    for name, pattern in {
        "discount": r"скидк\w*",
        "postpay": r"постоплат\w*|отсрочк\w*",
        "priority": r"срочн\w*|ускоренн\w*|активац\w*\s+за\s+\d{1,3}\s+(?:рабочи\w*\s+)?(?:день|дня|дней)",
    }.items():
        if re.search(rf"\b(?:без|отменить|отмени|не\s+нужн\w*)\s+(?:{pattern})\b", normalized):
            updated.terms.pop(name, None)
        elif not asks_about_terms and re.search(rf"\b(?:{pattern})\b", normalized) and (
            updated.items or re.search(r"\b(?:нужн\w*|прошу|предостав\w*|хочу)\b", normalized)
        ):
            percent = None
            days = None
            if name == "discount":
                match = re.search(r"\b(\d+(?:[.,]\d{1,4})?)\s*%", normalized)
                if match:
                    percent = Decimal(match[1].replace(",", "."))
            else:
                anchor = r"постоплат\w*|отсрочк\w*" if name == "postpay" else r"активац\w*"
                match = re.search(
                    rf"(?:{anchor})\s+(?:через\s+|на\s+|за\s+)?(\d{{1,3}})"
                    r"\s+(?:(?:календарн|рабоч)\w*\s+)?(?:день|дня|дней)\b",
                    normalized,
                )
                if match:
                    days = int(match[1])
            term = updated.terms.get(name)
            if not term or (
                (percent is not None and term.requested_percent != percent)
                or (days is not None and term.requested_days != days)
            ):
                updated.terms[name] = Term(requested_percent=percent, requested_days=days)

    if re.search(r"\b(?:отменить|отмени)\s+эскалацию\b", normalized):
        updated.support = None
    elif re.search(
        r"\b(?:позов\w*|переда\w*|соедини\w*|нужен)\s+(?:с\s+)?менеджер\w*"
        r"|\b(?:индивидуальн\w*|персональн\w*|нестандартн\w*)\s+(?:цен\w*|услови\w*|срок\w*)",
        normalized,
    ):
        escalate_to_manager(updated, support_requested=True)

    if updated.unresolved and updated.support != "pending":
        escalate_to_manager(updated, support_requested=True)

    if invalidate_counteroffer(order, updated, order_changed):
        warnings.append("Встречное предложение устарело после изменения заявки.")

    return updated, warnings


def _listed_name(dataset: Dataset, sku: str) -> str:
    product = dataset.products.get(sku)
    return product["name"] if product else sku


def public_order(order: Order, dataset: Dataset) -> dict:
    product = None
    if order.sku:
        product = {"sku": order.sku, "name": _listed_name(dataset, order.sku)}
    payer = (dataset.payers or {}).get(order.payer_id)
    offer = None
    if order.counteroffer:
        estimate = calculate_quote(resolve_counteroffer(order, accept=True), dataset)
        offer = {
            "id": order.counteroffer.id,
            "terms": {
                name: condition_description(name, term) for name, term in order.counteroffer.terms.items()
            },
            "total": estimate["total"] if estimate is not None else None,
        }
    return {
        "product": product,
        "counteroffer": offer,
        "items": [
            {
                "sku": sku,
                "name": _listed_name(dataset, sku),
                "quantity": quantity,
                **(
                    {"pricing_unit": dataset.products[sku]["pricing_unit"]}
                    if dataset.products.get(sku, {}).get("pricing_unit") else {}
                ),
            }
            for sku, quantity in order.items.items()
        ],
        **(
            {"unresolved": [item.model_dump() for item in order.unresolved]}
            if order.unresolved else {}
        ),
        "payer": payer.company if payer else None,
        "quantity": order.quantity,
        "period": order.period,
        "support": order.support,
        "terms": {
            name: {"status": term.status, "description": condition_description(name, term)}
            for name, term in order.terms.items()
        },
    }
