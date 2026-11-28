"""Aggregates of repeated buyer needs for a manager.

Reads the protected consultation journal, including its retention window, and
groups only demands that share one known task family and the same stated
constraints. Customer wording, owner identifiers and offer ids stay in the
journal. The report contains counts and canonical constraints.

The shared contest router is intentionally not modified. Inside
``if quote_enabled:``, immediately after the retained-metrics route, add:

    from .demand_groups import mount_demand_groups
    mount_demand_groups(app, journal, access)
"""

from collections import defaultdict
from decimal import Decimal
import re

from fastapi import Depends, Query, Response

from backend.intent import fold

from . import license_devices
from .budget import BUDGET, _currency_key, budget_amount, unresolved_price_cap
from .consultation import (
    ANTIVIRUS, BACKUP, COUNT, DOCUMENTS, LICENSE_REQUESTS, NEGATED_COUNT, PROTECTION, WORD,
    _DESKTOP_DEVICE_SCOPE, _NON_DESKTOP_DEVICE_SCOPE, _license_request,
)
from .discovery_goals import _GOAL, _GOALS, _NEGATED
from .purpose import _HOST_EDITION
from .references import PLATFORM, SKU_REFERENCE


_LABELS = {
    "endpoint_protection": "Антивирус для рабочих станций",
    "backup": _GOALS["backup"][0],
    "mail": _GOALS["mail"][0],
    "photo": _GOALS["photo"][0],
}
# Number words become digits only so the existing seat and device counters can
# read them. A compound numeral such as "двадцать пять" is rejected.
_NUMBER_WORDS = {
    "один": 1, "одна": 1, "одно": 1, "одного": 1, "одной": 1, "одну": 1,
    "два": 2, "две": 2, "двух": 2, "три": 3, "трех": 3, "четыре": 4, "четырех": 4,
    "пять": 5, "пяти": 5, "шесть": 6, "шести": 6, "семь": 7, "семи": 7,
    "восемь": 8, "восьми": 8, "девять": 9, "девяти": 9, "десять": 10, "десяти": 10,
    "одиннадцать": 11, "одиннадцати": 11, "двенадцать": 12, "двенадцати": 12,
    "тринадцать": 13, "тринадцати": 13, "четырнадцать": 14, "четырнадцати": 14,
    "пятнадцать": 15, "пятнадцати": 15, "шестнадцать": 16, "шестнадцати": 16,
    "семнадцать": 17, "семнадцати": 17, "восемнадцать": 18, "восемнадцати": 18,
    "девятнадцать": 19, "девятнадцати": 19, "двадцать": 20, "двадцати": 20,
    "тридцать": 30, "тридцати": 30, "сорок": 40, "сорока": 40,
    "пятьдесят": 50, "пятидесяти": 50, "шестьдесят": 60, "шестидесяти": 60,
    "семьдесят": 70, "семидесяти": 70, "восемьдесят": 80, "восьмидесяти": 80,
    "девяносто": 90, "девяноста": 90, "сто": 100, "ста": 100,
}
_NUMBER_WORD = re.compile(r"\b(" + "|".join(sorted(_NUMBER_WORDS, key=len, reverse=True)) + r")\b")
_UNIT_HEAD = re.compile(
    r"\s+(?:(?:мобильн\w*|рабоч\w*)\s+)?"
    r"(?:устройств\w*|компьютер\w*|пк|сотрудник\w*|пользовател\w*|рабоч\w+\s+мест\w*)\b"
)
# "Рабочая станция" is the workstation noun already recognized as a desktop
# scope; the device counter itself only knows устройств/компьютер/пк.
_STATION = re.compile(r"\b(рабоч\w+)\s+станци\w*\b")
_DEVICE_SCOPE = re.compile(_DESKTOP_DEVICE_SCOPE.pattern + r"|\bустройств\w*\b")
_SEAT_SCOPE = re.compile(r"\b(?:сотрудник\w*|пользовател\w*|рабоч\w+\s+мест\w*)\b")
_MAILISH = re.compile(r"\b(?:почт\w*|e-?mail)\b")
_BARE_NEGATION = re.compile(r"(?:не|без|кроме|исключая)\s+(?:для\s+|под\s+|на\s+)?$")
_ALTERNATIVE = re.compile(r"\b(?:или|либо)\b")
_REDACTION = re.compile(r"\[(?:email|phone|credential|number|url)\]|https?://|@")
_EDITION = re.compile(rf"\b{_HOST_EDITION}\b")
_STOP = frozenset(
    "а и у в к с по на для под мне нам нужен нужна нужно нужны надо хочу хотим пожалуйста".split()
)
_LICENSE_LABELS = {"new": "Первичная лицензия", "renewal": "Продление лицензии"}
_UNIT_LABELS = {"devices": "Устройства", "seats": "Рабочие места"}
_PAGE = 20
_PAGE_MAX = 50
# Retention is the condition. The cursor returns the owner and the question only.
_QUESTIONS = """
    SELECT owner_hash, json_extract(payload, '$.question') AS question
    FROM softline_journal
    WHERE created_at >= ?
      AND json_valid(payload)
      AND json_type(payload, '$.question') = 'text'
      AND IFNULL(json_extract(payload, '$.outcome'), '') != 'manager_reply'
      AND IFNULL(json_extract(payload, '$.actor_role'), '') != 'manager'
"""


def mount_demand_groups(app, journal, access):
    """Attach the manager aggregate route without publishing knowledge."""

    @app.get(
        "/api/softline/journal/manager/demand-groups",
        dependencies=[Depends(access.require_manager)],
    )
    def demand_groups(
        response: Response,
        offset: int = Query(0, ge=0),
        limit: int = Query(_PAGE, ge=1, le=_PAGE_MAX),
    ):
        response.headers["Cache-Control"] = "no-store"
        return report(journal, offset=offset, limit=limit)

    return demand_groups


def report(journal, *, offset=0, limit=_PAGE) -> dict:
    """Return one stable page of groups and the total number of groups.

    Rows are read one at a time. Answer text and other payload fields stay in
    the database. Owner hashes are counted and then dropped.
    """
    if type(offset) is not int or offset < 0:
        raise ValueError("Demand group offset must be a non-negative integer")
    if type(limit) is not int or not 1 <= limit <= _PAGE_MAX:
        raise ValueError("Demand group page must contain between 1 and 50 groups")
    cutoff = journal._cutoff(journal.clock())
    buckets = defaultdict(lambda: {"owners": set(), "mentions": 0})
    with journal._db() as db:
        cursor = db.execute(_QUESTIONS, (cutoff,))
        for row in cursor:
            key = _signature(row["question"])
            if key is None:
                continue
            bucket = buckets[key]
            bucket["owners"].add(row["owner_hash"])
            bucket["mentions"] += 1
    groups = []
    for key, bucket in buckets.items():
        owners = len(bucket["owners"])
        if owners < 2:
            continue
        family, unit, quantity, license_kind, platform, edition, budget = key
        constraints = {}
        if unit is not None:
            constraints["unit"] = unit
            constraints["quantity"] = quantity
            constraints["unit_label"] = _UNIT_LABELS[unit]
        if license_kind:
            constraints["license"] = license_kind
            constraints["license_label"] = _LICENSE_LABELS[license_kind]
        if platform:
            constraints["platform"] = platform
        if edition:
            constraints["edition"] = edition
        if budget:
            constraints["budget"] = {"currency": budget[0], "amount": budget[1]}
        groups.append({
            "family": family,
            "label": _LABELS[family],
            "owners": owners,
            "mentions": bucket["mentions"],
            "constraints": constraints,
        })
    del buckets
    groups.sort(key=_order)
    total = len(groups)
    return {
        "groups": groups[offset:offset + limit],
        "total": total,
        "offset": offset,
        "limit": limit,
    }


def _order(item):
    constraints = item["constraints"]
    budget = constraints.get("budget") or {}
    quantity = constraints["quantity"] if "quantity" in constraints else -1
    amount = Decimal(budget["amount"]) if budget.get("amount") else Decimal(-1)
    return (
        -item["owners"],
        -item["mentions"],
        item["family"],
        constraints.get("unit") or "",
        quantity,
        constraints.get("license") or "",
        constraints.get("platform") or "",
        constraints.get("edition") or "",
        budget.get("currency") or "",
        amount,
    )


def _signature(question):
    if not isinstance(question, str) or not question.strip():
        return None
    text = fold(question)
    if _ALTERNATIVE.search(text) or SKU_REFERENCE.search(text) or _REDACTION.search(text):
        return None
    prepared = _prepare(text)
    if prepared is None:
        return None
    family, family_spans = _family(prepared)
    if family is None:
        return None
    devices, device_spans, ambiguous_devices = _devices(prepared)
    if ambiguous_devices:
        return None
    seats, seat_spans = _seats(prepared)
    if seats is False:
        return None
    if devices is not None and seats is not None:
        return None
    if _DEVICE_SCOPE.search(prepared) and devices is None:
        return None
    if _SEAT_SCOPE.search(prepared) and seats is None:
        return None
    unit = "devices" if devices is not None else "seats" if seats is not None else None
    quantity = devices if devices is not None else seats
    _, license_kind = _license_request(prepared)
    if license_kind == "ambiguous":
        return None
    license_spans = _license_spans(prepared) if license_kind else []
    platforms = list(PLATFORM.finditer(prepared))
    if any(_negated(prepared[:match.start()]) for match in platforms):
        return None
    platform_values = {fold(match.group(0)) for match in platforms}
    if len(platform_values) > 1:
        return None
    editions = _editions(prepared)
    if editions is False:
        return None
    if unresolved_price_cap(prepared):
        return None
    budgets = list(BUDGET.finditer(prepared))
    if len(budgets) > 1:
        return None
    budget = _budget(budgets[0]) if budgets else None
    spans = [
        *family_spans, *device_spans, *seat_spans, *license_spans,
        *(match.span() for match in platforms),
        *(match.span() for match in _EDITION.finditer(prepared)),
        *(match.span() for match in budgets),
    ]
    if _residue(prepared, spans):
        return None
    return (family, unit, quantity, license_kind, next(iter(platform_values), None), editions, budget)


def _prepare(text: str):
    prepared = _STATION.sub(r"\1 устройств", text)
    words = list(_NUMBER_WORD.finditer(prepared))
    if len(words) > 1:
        return None
    if not words:
        return prepared
    word = words[0]
    if not _UNIT_HEAD.match(prepared, word.end()):
        return None
    return prepared[:word.start()] + str(_NUMBER_WORDS[word.group(1)]) + prepared[word.end():]


def _family(text: str):
    goals = list(_GOAL.finditer(text))
    if any(_negated(text[:match.start()]) for match in goals):
        return None, []
    kinds = {match.lastgroup for match in goals}
    protection = list(PROTECTION.finditer(text))
    if any(_negated(text[:match.start()]) for match in protection):
        return None, []
    if kinds == {"antivirus"}:
        if BACKUP.search(text) or DOCUMENTS.search(text) or _MAILISH.search(text) or _NON_DESKTOP_DEVICE_SCOPE.search(text):
            return None, []
        return "endpoint_protection", [match.span() for match in (*goals, *protection)]
    if kinds == {"backup"}:
        if ANTIVIRUS.search(text) or protection or DOCUMENTS.search(text) or _MAILISH.search(text) or _NON_DESKTOP_DEVICE_SCOPE.search(text):
            return None, []
        return "backup", [match.span() for match in goals]
    if kinds == {"mail"}:
        if ANTIVIRUS.search(text) or protection or BACKUP.search(text) or DOCUMENTS.search(text):
            return None, []
        return "mail", [match.span() for match in goals]
    if kinds == {"photo"}:
        if (
            ANTIVIRUS.search(text) or protection or BACKUP.search(text) or DOCUMENTS.search(text)
            or _MAILISH.search(text) or _NON_DESKTOP_DEVICE_SCOPE.search(text)
        ):
            return None, []
        return "photo", [match.span() for match in goals]
    if kinds:
        return None, []
    if protection and _DEVICE_SCOPE.search(text) and not (
        BACKUP.search(text) or DOCUMENTS.search(text) or _MAILISH.search(text)
        or _NON_DESKTOP_DEVICE_SCOPE.search(text)
    ):
        return "endpoint_protection", [match.span() for match in protection]
    return None, []


def _devices(text: str):
    count, ambiguous = license_devices.requested_devices(text)
    spans = [match.span() for match in license_devices.DEVICE_COUNT.finditer(text)]
    return count, spans, ambiguous


def _seats(text: str):
    matches = list(COUNT.finditer(text))
    if NEGATED_COUNT.search(text) or any(license_devices._NON_EXACT.search(text, 0, match.start()) for match in matches):
        return False, []
    counts = {int(match.group(1)) for match in matches}
    if len(counts) > 1:
        return False, []
    if not counts:
        return None, []
    return next(iter(counts)), [match.span() for match in matches]


def _license_spans(text: str):
    from .consultation import EXISTING_LICENSE_CONTEXT
    spans = []
    for pattern in (*LICENSE_REQUESTS.values(), EXISTING_LICENSE_CONTEXT):
        spans.extend(match.span() for match in pattern.finditer(text))
    return spans


def _editions(text: str):
    found = {_edition(match.group(0)) for match in _EDITION.finditer(text)}
    if len(found) > 1:
        return False
    return next(iter(found), None)


def _edition(token: str) -> str:
    value = fold(token)
    if value.startswith("pro") or value.startswith("профессионал"):
        return "pro"
    if value.startswith("home") or value.startswith("домашн"):
        return "home"
    if value.startswith("enterprise") or value.startswith("корпоратив"):
        return "enterprise"
    return "education"


def _budget(match):
    amount = budget_amount(match[1])
    if not isinstance(amount, Decimal):
        return None
    rendered = format(amount, "f")
    if "." in rendered:
        rendered = rendered.rstrip("0").rstrip(".")
    return (_currency_key(match[2]), rendered)


def _negated(prefix: str) -> bool:
    return _NEGATED.search(prefix) is not None or _BARE_NEGATION.search(prefix) is not None


def _residue(text: str, spans) -> bool:
    covered = bytearray(len(text))
    for start, end in spans:
        covered[start:end] = b"\1" * (end - start)
    for match in WORD.finditer(text):
        if match.group(0) in _STOP:
            continue
        if not all(covered[index] for index in range(match.start(), match.end())):
            return True
    return False
