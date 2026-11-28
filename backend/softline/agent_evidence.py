"""Read-only, turn-scoped evidence for an explicitly approved catalog snapshot."""

import re
import sqlite3
from typing import NamedTuple

from pydantic import ValidationError

from .enrichment_contract import CatalogScope, EvidenceRef, SourceAnchor, content_digest
from .enrichment_sources import _ALLOWED, _store_url, build_anchor
from .journal import _catalog_card_url, _redact, _source_url
from .license_facts import license_lifecycle
from .local_discovery import LocalDiscovery
from .references import PLATFORM, SKU_REFERENCE
from .windows_family import desktop_windows_conflicts


_IDENTIFIER = re.compile(r"[\w][\w.+:/-]{0,119}", re.UNICODE)
_OS = "/attrs/Операционная система"
_SEATS = "/attrs/К-во пользователей"
_SEAT_LIMIT = "/attrs/К-во пользователей до"
_LICENSE = "/attrs/Тип лицензии"
_EXTRA = {"/price", "/currency", "/available", "/offer_id", "/vendor_code"}
PUBLIC_CATALOG_FIELDS = tuple(sorted(set(_ALLOWED) | _EXTRA))

_MONEY_TERM = r"(?:цен[аыеу]|стоимост[ьи]|прайс\w*)"
_PRICE_REQUEST = re.compile(rf"\b{_MONEY_TERM}\b|\bсколько\s+(?:он[аои]?\s+)?(?:стоит|стоят|будет\s+стоить)\b")
_SKIP_MONEY = r"(?:нуж\w*|важ\w*|интерес\w*|требу\w*|надо|указыва\w*|называ\w*|показыва\w*|сообща\w*|уточня\w*)"
_DECLINED_PRICE = re.compile(
    rf"\bбез\s+(?:(?:указания|отображения|учета)\s+)?{_MONEY_TERM}\b|\bне\s+{_SKIP_MONEY}\s+(?:\w+\s+)?{_MONEY_TERM}\b"
    rf"|\b{_MONEY_TERM}\s+(?:\w+\s+){{0,2}}не\s+{_SKIP_MONEY}\b"
    r"|\bтолько\s+(?:о\s+)?наличи\w*\b")
_STOCK_REQUEST = re.compile(r"\b(?:наличи[еяию]|остат(?:ок|ки|ка)|доступност[ьи]|доступен|доступн[аоы]|"
                           r"в\s+продаже|на\s+складе|есть\s+ли\s+(?:он[аои]?\s+)?у\s+вас)\b")
_DELIVERY = re.compile(r"\b(?:поставк\w*|доставк\w*|достав(?:ят|ить|ите)|постав(?:ят|ить|ите))\b")
_DATES = re.compile(r"\b(?:когда|срок\w*|дат[ауы]|успе\w*|сегодня|завтра)\b")
_FREIGHT_COST = re.compile(rf"\b(?:{_MONEY_TERM}|сколько\s+стоит)\s+доставк\w*\b")
_PRODUCT_CODE = re.compile(r"(?<![\w-])[A-Z0-9]+(?:[-_][A-Z0-9]+)+(?![\w-])")


class _StockInquiry(NamedTuple):
    price: bool
    stock: bool
    delivery: bool
    freight: bool
    indicative_supply: bool


def _stock_inquiry(message):
    """Requested commercial facts; catalog availability cannot verify a delivery commitment."""
    text = message.casefold().replace("ё", "е")
    freight = bool(_FREIGHT_COST.search(text))
    supply = bool(_DELIVERY.search(text))
    delivery = supply and bool(_DATES.search(text) or re.search(r"подтвержд\w*|подтверд\w*|гаранти\w*", text))
    stock = bool(_STOCK_REQUEST.search(text))
    indicative_supply = supply and not (stock or delivery or freight)
    stock = stock or supply
    if not freight and not stock:
        return None
    price = bool(_PRICE_REQUEST.search(_FREIGHT_COST.sub(" ", text)) and not _DECLINED_PRICE.search(text))
    return _StockInquiry(price, stock, delivery, freight, indicative_supply)
_WINDOWS_EDITION = re.compile(
    r"(?:только )?(windows (?:server )?\d+(?:\.\d+)*)(?: (?:pro|professional|home|enterprise|education|"
    r"standard|datacenter|ltsc|ltsb|x64|x86|домашняя|профессиональная|корпоративная))*"
)


def _safe_row(row, revision, allowed):
    offer_id = row.get("offer_id")
    if (not isinstance(offer_id, str) or offer_id not in allowed
            or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", offer_id)
            or _redact(offer_id, 129) != offer_id or row.get("source_revision") != revision):
        return False
    url = row.get("url")
    if isinstance(allowed, LocalDiscovery):
        return allowed.permits_store_url(url, offer_id)
    return _store_url(url) and _source_url(url) == url


def _anchor(row, field):
    if field in {_OS, "/version"} and desktop_windows_conflicts(row):
        return None
    if field not in _EXTRA:
        anchor = build_anchor(row, field)
        return anchor if anchor and _redact(anchor.value, 321) == anchor.value else None
    value = row.get(field[1:])
    if field == "/available":
        if type(value) is not bool:
            return None
        value = "true" if value else "false"
    if not isinstance(value, str) or not value or len(value) > 120 or not value.isprintable():
        return None
    if _redact(value, 121) != value:
        return None
    if field in {"/price", "/currency"}:
        # Quote validation controls eligibility; the source receipt still signs the catalog's literal value.
        from .quote import catalog_price_parts
        amount, currency = catalog_price_parts(row)
        if (field == "/price" and amount is None) or (field == "/currency" and currency is None):
            return None
    try:
        scope = CatalogScope(offer_id=row["offer_id"])
        return SourceAnchor(value=value, evidence=EvidenceRef(
            source_id=f"catalog:{scope.offer_id}", scope=scope, revision=row["source_revision"],
            url=row["url"], locator=field, content_sha256=content_digest(value), status="verified"))
    except ValidationError:
        return None


def _observation(anchor):
    source = anchor.evidence
    return {"status": "verified", "ref": source.source_id, "field": source.locator, "value": anchor.value,
            "source": {"url": source.url, "revision": source.revision, "locator": source.locator,
                       "content_sha256": source.content_sha256}}


def _platform(value, requested, row):
    if not isinstance(requested, str) or not requested.strip() or desktop_windows_conflicts(row):
        return "unknown"
    target = requested.strip().casefold()
    if not re.fullmatch(r"(?:windows(?: (?:server )?[0-9.]+)?|linux|macos|android|ios)", target):
        return "unknown"
    parts = [part.strip().casefold() for part in re.split(r"[,;/]", value)]
    for part in parts:
        if part == target or part == "только " + target:
            return "supported"
        windows = _WINDOWS_EDITION.fullmatch(part)
        if windows and target in {"windows", windows[1]}:
            return "supported"
    if len(parts) == 1 and parts[0].startswith("только "):
        allowed_family = parts[0][len("только "):].split(" ")[0]
        if allowed_family in {"windows", "linux", "macos", "android", "ios"} and target.split(" ")[0] != allowed_family:
            return "contradicted"
    return "unknown"


_NUMERIC_FIELDS = {"seats": _SEATS, "devices": "/attrs/К-во устройств", "term_months": "/attrs/Срок действия"}
_COUNT = r"[1-9][0-9]{0,5}"
_COUNT_SUFFIXES = {"seats": r"пользовател(?:ь|я|ей)|чел\.?|users?|seats?",
                   "devices": r"устройств(?:о|а)?|компьютер(?:а|ов)?|пк|devices?|pcs?"}
_SERVICE_PERIOD = re.compile(
    r"\b(?:техподдержк\w*|поддержк\w*|гаранти\w*|maintenance|support|warranty)\b"
    r"|\bподписк\w*\s+на\s+обновлен\w*|\b(?:updates?\s+subscription|subscription\s+(?:to|for)\s+updates?)\b", re.I)
_SOFTWARE_TERM = re.compile(
    r"\b(?:лицензи\w*|подписк\w*|licen[cs]\w*|subscription)\b|\bправ\w*\s+(?:на\s+)?использован\w*", re.I)


def _quantity_range(value, key):
    text = re.sub(rf"\s+(?:{_COUNT_SUFFIXES[key]})$", "", value.casefold().strip())
    if re.fullmatch(_COUNT, text):
        return int(text), int(text)
    interval = re.fullmatch(rf"(?:от\s+)?({_COUNT})\s*(?:[-–—]|до)\s*({_COUNT})", text)
    if interval and int(interval[1]) <= int(interval[2]):
        return int(interval[1]), int(interval[2])
    maximum = re.fullmatch(rf"(?:до|не более|up to)\s+({_COUNT})", text)
    return (1, int(maximum[1])) if maximum else None


def _title_device_range(title):
    from .license_devices import _LICENSE, _PACKAGE

    text = title.casefold()
    matches = list(_PACKAGE.finditer(text))
    if len(matches) != 1 or not _LICENSE.search(text):
        return None
    match = matches[0]
    prefix = text[:match.start()]
    if (re.search(r"\b(?:не(?:\s+[а-я]+)?|от|около|примерно|не менее|не более)\s*$", prefix)
            or re.search(rf"\b(?:или|либо)\s+(?:на\s+|до\s+)?{_COUNT}\b", text)):
        return None
    limit = int(match[1])
    if tier := re.search(rf"\bот\s+({_COUNT})\s+$", prefix):
        lower = int(tier[1])
        return (lower, limit) if match[0].startswith("до") and lower <= limit else None
    return 1, limit


def _numeric_condition(key, target, anchor, title, row, license_kind=None):
    if type(target) is not int or not 1 <= target <= (120 if key == "term_months" else 999999):
        return "unknown"
    if key == "seats":
        attrs = row.get("attrs") or {}
        ceiling = str(attrs.get("К-во пользователей до") or "").strip()
        if ceiling:
            if not re.fullmatch(_COUNT, ceiling):
                return "unknown"
            maximum = int(ceiling)
            minimum = str(attrs.get("К-во пользователей от") or "").strip()
            if minimum and (not re.fullmatch(_COUNT, minimum) or int(minimum) > maximum):
                return "unknown"
            if anchor.evidence.locator == _SEAT_LIMIT:
                # An upper limit proves overflow. Smaller quantities may have undisclosed tiers.
                return "contradicted" if target > maximum else "unknown"
            bounds = _quantity_range(anchor.value, "seats")
            if not bounds or bounds[1] != maximum or (minimum and int(minimum) != bounds[0]):
                return "unknown"
    if key == "term_months":
        from .scientific import _DURATION_FIELD, _duration_phrases, _duration_value, requested_license_duration

        attrs = row.get("attrs") or {}
        scope = " ".join(str(attrs.get(k) or "") for k in ("Тип лицензии", "Тип продукта"))
        if title is None or _SERVICE_PERIOD.search(title.value + " " + scope):
            return "unknown"
        typed_license = license_kind and (
            license_kind.value.casefold() == "полная версия" or _SOFTWARE_TERM.search(license_kind.value))
        if not (_SOFTWARE_TERM.search(title.value) or typed_license):
            return "unknown"
        match = _DURATION_FIELD.fullmatch(anchor.value.casefold().strip())
        if not match:
            return "unknown"
        months = _duration_value(match["value"])
        named = requested_license_duration(title.value)
        if type(months) is not int or (named != months and any(_duration_phrases(title.value.casefold()))):
            return "unknown"
        return "supported" if months == target else "contradicted"
    title_range = _title_device_range(title.value) if title and key == "devices" else None
    if title and key == "devices" and not title_range:
        from .license_devices import _LICENSE, _PACKAGE

        if _LICENSE.search(title.value.casefold()) and _PACKAGE.search(title.value.casefold()):
            return "unknown"
    bounds = title_range if anchor.evidence.locator == "/name" else _quantity_range(anchor.value, key)
    if bounds is None or (title_range and bounds[1] != title_range[1]):
        return "unknown"
    if title_range and (bounds[0] <= target <= bounds[1]) != (title_range[0] <= target <= title_range[1]):
        return "unknown"
    return "supported" if bounds[0] <= target <= bounds[1] else "contradicted"


class EvidenceTools:
    def __init__(self, catalog, *, revision: str, allowed_fields: frozenset[str],
                 requirements: dict, allowed_offer_ids):
        self.catalog = catalog
        self.revision = revision
        self.allowed_fields = frozenset(allowed_fields)
        self.local_scope = allowed_offer_ids if isinstance(allowed_offer_ids, LocalDiscovery) else None
        if self.local_scope is not None:
            if allowed_offer_ids.revision != revision or not self.allowed_fields.issubset(PUBLIC_CATALOG_FIELDS):
                raise ValueError("Local catalog evidence scope does not match the approved snapshot/fields")
            self.allowed_ids = allowed_offer_ids
        else:
            self.allowed_ids = frozenset(allowed_offer_ids)
        self.requirements = dict(requirements)
        self.rows = {}
        self.discovery_refs = set()
        self._reads = {}
        self._checked = set()

    def _anchor(self, row, field):
        anchor = _anchor(row, field)
        if anchor and self.local_scope is not None and not self.local_scope.approves(anchor.value, self.revision):
            return None
        return anchor

    def search(self, query: str, exact: bool) -> dict:
        if not isinstance(query, str) or not 1 <= len(query.strip()) <= 400 or type(exact) is not bool:
            return {"status": "invalid_query", "items": []}
        query = query.strip()
        if self.local_scope is not None and not self.local_scope.approves(query, self.revision):
            return {"status": "restricted", "items": []}
        try:
            if self.catalog.manifest()["revision"] != self.revision:
                return {"status": "search_failed", "items": []}
            if exact:
                namespace = next((key for key in ("offer_id", "vendor_code") if query.startswith(key + ":")), None)
                term = query.removeprefix(namespace + ":").strip() if namespace else query
                if not _IDENTIFIER.fullmatch(term) or "://" in term:
                    return {"status": "invalid_query", "items": []}
                revision, rows = self.catalog.exact_identifier(term, namespace)
                if revision != self.revision:
                    return {"status": "search_failed", "items": []}
                if not rows:
                    return {"status": "exact_not_found_in_snapshot", "revision": revision, "items": []}
                if any(not _safe_row(row, revision, self.allowed_ids) for row in rows):
                    return {"status": "restricted", "items": []}
                fields = (namespace,) if namespace else ("offer_id", "vendor_code")
                if len(rows) != 1 or not any(term.casefold() == str(rows[0].get(k) or "").casefold() for k in fields):
                    return {"status": "ambiguous", "items": []}
            else:
                def allowed(row):
                    return _safe_row(row, self.revision, self.allowed_ids)

                rows = self.catalog.search(query, limit=5, accepts=allowed)
                if not rows:
                    recovered = self.catalog.recover(query, limit=5, accepts=allowed)
                    rows = recovered.offers if recovered and not recovered.requires_name_confirmation else []
                if self.catalog.manifest()["revision"] != self.revision:
                    return {"status": "search_failed", "items": []}
            items = []
            for row in rows:
                ref = "catalog:" + row["offer_id"]
                self.rows[ref] = row
                if not exact:
                    self.discovery_refs.add(ref)
                item = {"ref": ref}
                if "/name" in self.allowed_fields and (name := self._anchor(row, "/name")):
                    item["name"] = name.value
                items.append(item)
            status = "exact_found" if exact else ("results" if items else "no_relevant_results")
            return {"status": status, "revision": self.revision, "items": items}
        except (sqlite3.Error, OSError, ValueError):
            return {"status": "search_failed", "items": []}

    def _current(self, ref):
        if not isinstance(ref, str) or ref not in self.rows:
            return None
        try:
            row = self.catalog.get(self.rows[ref]["offer_id"])
        except (sqlite3.Error, OSError, ValueError):
            return None
        if not row or not _safe_row(row, self.revision, self.allowed_ids):
            return None
        self.rows[ref] = row
        return row

    def read(self, ref: str, field: str) -> dict:
        row = self._current(ref)
        if row is None or not isinstance(field, str) or field not in self.allowed_fields:
            return {"status": "restricted"}
        anchor = self._anchor(row, field)
        if anchor is None:
            return {"status": "unknown"}
        self._reads[ref, field] = anchor
        self._checked.discard(ref)
        result = _observation(anchor)
        if field == "/price":
            related = {}
            for sibling in ("/currency", "/available"):
                self._reads.pop((ref, sibling), None)
                if sibling in self.allowed_fields and (fact := self._anchor(row, sibling)):
                    self._reads[ref, sibling] = fact
                    related[sibling] = _observation(fact)
            if related:
                result["related"] = related
        return result

    def _license_condition(self, row, target):
        condition = {"key": "license_kind", "status": "unknown"}
        if target not in ("new", "renewal"):
            return condition
        title = self._anchor(row, "/name") if "/name" in self.allowed_fields else None
        typed = self._anchor(row, _LICENSE) if _LICENSE in self.allowed_fields else None
        # A hidden title cannot supply the required license context for a "Full" attribute.
        # A contradictory unexportable field can veto, but can never prove or disclose a type.
        fact = license_lifecycle({"name": title.value if title else "",
                                  "attrs": {"Тип лицензии": typed.value} if typed else {}})
        if fact.kind != license_lifecycle(row).kind:
            return condition
        anchor = {"name": title, "attrs.Тип лицензии": typed}.get(fact.locator)
        if anchor:
            condition.update(field=anchor.evidence.locator, content_sha256=anchor.evidence.content_sha256)
            if fact.kind in ("new", "renewal"):
                condition["status"] = "supported" if fact.kind == target else "contradicted"
        return condition

    def check(self, ref: str) -> dict:
        row = self._current(ref)
        reads = {field: anchor for (key, field), anchor in self._reads.items() if key == ref}
        if row is None or not reads or any(self._anchor(row, field) != anchor for field, anchor in reads.items()):
            self._checked.discard(ref)
            return {"status": "unverified", "verdict": "unknown", "conditions": []}
        conditions = []
        for key, target in self.requirements.items():
            if target is None:
                continue
            if key == "license_kind":
                conditions.append(self._license_condition(row, target))
                continue
            locator = _OS if key == "platform" else _NUMERIC_FIELDS.get(key)
            anchor = self._anchor(row, locator) if locator in self.allowed_fields else None
            if key == "seats" and anchor is None and not (row.get("attrs") or {}).get("К-во пользователей"):
                anchor = self._anchor(row, _SEAT_LIMIT) if _SEAT_LIMIT in self.allowed_fields else None
            title = self._anchor(row, "/name") if key in {"devices", "term_months"} and "/name" in self.allowed_fields else None
            if (key == "devices" and anchor is None and title and _title_device_range(title.value)
                    and not (row.get("attrs") or {}).get("К-во устройств")):
                anchor = title
            status = "unknown"
            if anchor:
                if key == "platform":
                    status = _platform(anchor.value, target, row)
                else:
                    license_kind = self._anchor(row, "/attrs/Тип лицензии") if (
                        key == "term_months" and "/attrs/Тип лицензии" in self.allowed_fields) else None
                    status = _numeric_condition(key, target, anchor, title, row, license_kind)
            condition = {"key": key if locator else "other", "status": status}
            if anchor:
                condition["field"] = anchor.evidence.locator
                condition["content_sha256"] = anchor.evidence.content_sha256
            conditions.append(condition)
        statuses = {condition["status"] for condition in conditions}
        verdict = "contradicted" if "contradicted" in statuses else "unknown" if "unknown" in statuses else "supported"
        self._checked.add(ref)
        return {"status": "checked", "ref": ref, "verdict": verdict, "revision": self.revision,
                "conditions": conditions}

    def condition_sources(self, ref, assessment):
        row = self._current(ref)
        if row is None or assessment.get("ref") != ref:
            return []
        result = []
        for condition in assessment["conditions"]:
            field = condition.get("field")
            if field not in self.allowed_fields:
                continue
            anchor = self._anchor(row, field)
            if anchor and anchor.evidence.content_sha256 == condition.get("content_sha256"):
                result.append({"offer_id": row["offer_id"], **_observation(anchor)["source"], "value": anchor.value})
        return result

    def verified(self, ref: str, field: str, value: str) -> bool:
        if not isinstance(ref, str) or not isinstance(field, str) or ref not in self._checked:
            return False
        anchor = self._reads.get((ref, field))
        return bool(anchor and value == anchor.value and self.check(ref)["status"] == "checked")

    def rendered_fact(self, ref: str, field: str, value: str, *, question: str = "") -> dict | None:
        """Render only the same verified anchors the provider was permitted to observe."""
        if not self.verified(ref, field, value):
            return None
        inquiry = _stock_inquiry(question) if question else None
        if inquiry is not None and (field in {"/available", "/price", "/currency"} or inquiry.price):
            codes = {m[1].rstrip(".").casefold() for m in SKU_REFERENCE.finditer(question.casefold())}
            codes.update(m[0].casefold() for m in _PRODUCT_CODE.finditer(question.upper()) if any(ch.isalpha() for ch in m[0]))
            if len(codes) > 3 or any((row := _exact_offer(self.catalog, code)) is None
                                     or "catalog:" + row["offer_id"] != ref for code in codes):
                return {"status": "clarify", "answer": "Уточните артикул позиции, цену или наличие которой нужно проверить.",
                        "sources": []}
            if inquiry.indicative_supply and inquiry.price and (price := self._reads.get((ref, "/price"))):
                # A general supply enquiry can receive an indicative price and the feed's
                # availability. A date, freight price or guaranteed delivery requires follow-up.
                field, value = "/price", price.value
            else:
                return self._render_stock_inquiry(ref, inquiry)
        facts = [self._reads[ref, field]]
        status = "answered"
        if field == "/price":
            currency, available = (self._reads.get((ref, key)) for key in ("/currency", "/available"))
            facts.extend(item for item in (currency, available) if item)
            if currency:
                answer = f"Цена по каталогу — {value} {currency.value}."
            else:
                status = "unknown"
                answer = "Валюта цены по каталогу не подтверждена. Стоимость нужно уточнить у менеджера."
            if available is None:
                answer += " Наличие также требует уточнения."
            elif available.value == "false":
                answer += " В каталоге позиция отмечена как недоступная. Возможность поставки подтвердит менеджер."
            else:
                answer += " В каталоге позиция отмечена как доступная."
        else:
            key = field.rsplit("/", 1)[-1].replace("~1", "/").replace("~0", "~")
            label = {"version": "Версия", "name": "Название", "vendor": "Производитель",
                     "currency": "Валюта", "available": "Доступность по каталогу",
                     "offer_id": "Артикул каталога", "vendor_code": "Артикул производителя"}.get(key, key)
            display = {"true": "да", "false": "нет"}.get(value, value) if field == "/available" else value
            answer = f"{label}: {display}."
            if field == "/version":
                from .version_term import version_term_note
                if note := version_term_note(self.rows[ref], value, question):
                    answer += " " + note
        sources = [{"offer_id": item.evidence.scope.offer_id, **_observation(item)["source"], "value": item.value}
                   for item in facts]
        result = {"answer": answer, "status": status, "sources": sources}
        if status == "unknown" and field == "/price":
            result["missing_fields"] = ["валюта"]
        return result

    def _render_stock_inquiry(self, ref, inquiry):
        # verified() has rechecked every read against the same current offer and snapshot.
        # Never look up a sibling under another ref or expose currency-less amounts.
        price, currency, stock = (self._reads.get((ref, key)) for key in ("/price", "/currency", "/available"))
        facts, phrases, missing = [], [], []
        if inquiry.price:
            if price and currency:
                facts.extend((price, currency))
                phrases.append(f"Цена по каталогу — {price.value} {currency.value}.")
            else:
                missing.append("цена" if not price else "валюта")
                phrases.append("Цена по карточке товара не подтверждена." if not price
                               else "Валюта указанной в карточке цены не подтверждена.")
        if inquiry.stock and stock:
            facts.append(stock)
            availability = "доступная" if stock.value == "true" else "недоступная"
            phrases.append(f"В каталоге позиция отмечена как {availability}.")
        elif inquiry.stock:
            phrases.append("Наличие по каталогу не подтверждено.")
            missing.append("наличие")
        if inquiry.delivery:
            phrases.append("Возможность и срок поставки не подтверждены.")
            missing.append("поставка")
        if inquiry.freight:
            phrases.append("Стоимость доставки не подтверждена.")
            if "поставка" not in missing:
                missing.append("поставка")
        if missing:
            phrases.append("Передаю вопрос менеджеру. Ответ появится здесь.")
        sources = [{"offer_id": anchor.evidence.scope.offer_id, **_observation(anchor)["source"], "value": anchor.value}
                   for anchor in facts]
        return {"answer": " ".join(phrases), "status": "unknown" if missing else "answered",
                "sources": sources, "missing_fields": missing}


def assess_rules_selection(catalog, result, needs):
    """Check a rules answer locally when it actually selected one displayed offer."""
    if not needs or (result.get("assessment") or {}).get("status") == "checked":
        return
    rejected = result.get("evaluated_offer_id") if result.get("status") == "unknown" else None
    offer_id = rejected or (result.get("state") or {}).get("selected_offer_id")
    if not rejected:
        rows = result.get("offers") or []
        if result.get("status") not in {"answered", "results"} or len(rows) != 1 or rows[0].get("offer_id") != offer_id:
            return
    if not isinstance(offer_id, str):
        return
    revision = catalog.manifest()["revision"]
    evidence = EvidenceTools(catalog, revision=revision, allowed_fields=PUBLIC_CATALOG_FIELDS,
                             requirements=needs, allowed_offer_ids={offer_id})
    ref = "catalog:" + offer_id
    assessment = {"status": "unverified", "ref": ref, "revision": revision, "verdict": "unknown",
                  "conditions": [{"key": key, "status": "unknown"} for key in needs]}
    if evidence.search("offer_id:" + offer_id, True)["status"] == "exact_found":
        if evidence.read(ref, "/name")["status"] == "verified":
            assessment = evidence.check(ref)
    if rejected and assessment["verdict"] == "supported":
        # The rules also check requirements outside the typed seat/OS/term model.
        assessment["verdict"] = "unknown"
        assessment["conditions"].append({"key": "other", "status": "unknown"})
    result["assessment"] = assessment
    checked = evidence.condition_sources(ref, assessment)
    result.setdefault("sources", []).extend(checked)
    labels = {"seats": "число пользователей", "devices": "число устройств", "term_months": "срок в месяцах"}
    for condition in assessment["conditions"]:
        key = condition["key"]
        if condition["status"] == "contradicted" and key in labels:
            source = next((s for s in checked if s["locator"] == condition.get("field")), None)
            if source:
                result["answer"] += (f"\nЗапрошенное условие ({labels[key]} — {needs[key]}) не выполняется. "
                                     f"В карточке указано «{source['value']}».")


def _named_sku(message):
    if not isinstance(message, str):
        return None
    matches = list(SKU_REFERENCE.finditer(message))
    if len(matches) != 1:
        return None
    sku = matches[0][1].rstrip(".")
    return sku or None


def _exact_offer(catalog, sku, namespace=None):
    try:
        revision, rows = catalog.exact_identifier(sku, namespace)
        current = catalog.manifest()["revision"]
    except (sqlite3.Error, OSError, ValueError, AttributeError, KeyError, TypeError):
        return None
    if revision != current or len(rows) != 1:
        return None
    row = rows[0]
    fields = (namespace,) if namespace else ("offer_id", "vendor_code")
    identifiers = {str(row.get(key) or "").casefold() for key in fields}
    offer_id = row.get("offer_id")
    if sku.casefold() not in identifiers or not isinstance(offer_id, str):
        return None
    return row


_VENDOR_CODE = re.compile(r"\b(?:код|артикул)(?:у|ом|а)?\s+производителя\s*[:№#]?\s+([\w./+-]{1,128})")
_FIT_ASK = re.compile(r"\b(?:подход(?:ит|ят)|подойд(?:ет|ут)|хватит|достаточно|подтвержда\w*|"
                      r"поддержива\w*|совместим\w*|проверь(?:те)?|проверим|оцените)\b")
_FIT_DOMAIN = re.compile(r"\b(?:пользовател\w*|сотрудник\w*|специалист\w*|устройств\w*|компьютер\w*|пк|"
                         r"мест\w*|ноутбук\w*|месяц\w*|мес|лет|года?|полгода|linux|windows)\b")
_FIT_WORDS = re.compile(r"\b(?:нам|мне|мы|нуж\w*|требуется|лицензи\w*|для|под|на|по|с|со|в|и|ли|это|этот|"
                        r"она?|позици\w*|товар\w*|услови\w*|пожалуйста|операционн\w*|систем\w*|ос|срок\w*)\b")
_FIT_LABEL = {"seats": "число пользователей", "devices": "число устройств",
              "platform": "операционная система", "term_months": "срок лицензии в месяцах"}


class _FitScope(NamedTuple):
    row: dict
    needs: dict
    remaining: str


def _fit_clarification():
    return {"status": "clarify", "answer": "Уточните один точный артикул или код производителя.",
            "offers": [], "sources": []}


def _fit_scope(catalog, message, *, allow_statement=False, store_id_only=False):
    asks_fit = _FIT_ASK.search(message) or (allow_statement and re.search(r"\b(?:нужен|нужна|нужно|нужны|требуется)\b", message))
    if not asks_fit or not _FIT_DOMAIN.search(message) or not hasattr(catalog, "exact_identifier"):
        return None
    vendor = list(_VENDOR_CODE.finditer(message))
    references = [m for m in SKU_REFERENCE.finditer(message) if not any(v.start() <= m.start() < v.end() for v in vendor)]
    refs = vendor + references
    if not refs:
        # A bare code with separators is distinct from unmarked prices, seat counts and dates.
        refs = [m for m in _PRODUCT_CODE.finditer(message.upper()) if any(ch.isalpha() for ch in m[0])]
        if not refs:
            return None
    clarification = _fit_clarification()
    if len(refs) != 1:
        return clarification
    ref_match = refs[0]
    rest = message[:ref_match.start()] + " " + message[ref_match.end():]
    if len(set(PLATFORM.findall(rest))) > 1 and re.search(r"\bподдержива\w*\b", rest):
        # Comparing the card's published platform list is already handled by the product-facts route.
        return None
    # A second, unlabelled SKU makes the scope ambiguous even if the first SKU exists.
    if any(any(ch.isalpha() for ch in code) for code in _PRODUCT_CODE.findall(rest.upper())):
        return clarification
    from .consultation import FACTS, FACT_QUESTION, _exact_sku_platform_ask
    if FACTS[2][1].search(rest) or re.search(
        r"\b(?:менеджер\w*|оператор\w*|кп|счет\w*|скидк\w*|заказ\w*|купить)\b", rest
    ):
        return None
    if re.search(r"\b(?:или|либо|кроме|вместо)\b", rest):
        return {**clarification, "answer": "Какие условия должны выполняться одновременно для этой позиции?"}
    sku = (ref_match[1] if ref_match.lastindex else ref_match[0]).rstrip(".")
    namespace = "vendor_code" if vendor else "offer_id" if store_id_only else None
    row = _exact_offer(catalog, sku, namespace)
    if row is None:
        return clarification
    from .agent_requirements import _COUNT as COUNT_REQUEST, _TERM as TERM_REQUEST
    from .catalog_agent import requirements

    needs = requirements(rest, None)
    if not needs:
        return {**clarification, "answer": "Уточните требуемый срок, ОС или точное число пользователей либо устройств."}
    # Unparsed numbers, alternatives, negations or additional product features must never
    # become a positive recommendation just because the supported subset matched.
    remaining = COUNT_REQUEST.sub(" ", TERM_REQUEST.sub(" ", rest))
    remaining = re.sub(r"\b(?:windows(?:\s+(?:server\s+)?(?:10|11|20\d\d))?|linux)\b", " ", remaining)
    remaining = _FIT_WORDS.sub(" ", _FIT_ASK.sub(" ", remaining)).strip(" .,!?;:«»()\t")
    if references and set(needs) == {"platform"} and not remaining and (row.get("attrs") or {}).get("Операционная система"):
        # A single OS lookup on a named card already has a version-aware C answer.
        # Combined constraints and a missing platform stay in the fit assessment.
        if FACT_QUESTION.search(message) or _exact_sku_platform_ask(message):
            return None
    return _FitScope(row, needs, remaining)


def explicit_fit_selection(evidence, message):
    """A lookup miss may be repaired only for one exact item and fully parsed current requirements."""
    from backend.intent import fold

    scope = _fit_scope(evidence.catalog, fold(message), allow_statement=True)
    if (isinstance(scope, _FitScope) and not scope.remaining and scope.needs == evidence.requirements
            and _safe_row(scope.row, evidence.revision, evidence.allowed_ids)):
        return scope.row["offer_id"]
    return None


def direct_mismatch_sources(evidence, message, checked, *, selected=None):
    """Only a complete native check of the single item and exact question asked can finish early."""
    if (checked.get("status") != "checked" or checked.get("verdict") != "contradicted"
            or len(checked["conditions"]) != 1):
        return None
    from backend.intent import fold
    scope = _fit_scope(evidence.catalog, fold(message))
    if not isinstance(scope, _FitScope) or scope.remaining or scope.needs != evidence.requirements:
        return None
    sku = scope.row["offer_id"]
    ref = "catalog:" + sku
    if ((selected and selected != sku) or checked.get("ref") != ref or checked.get("revision") != evidence.revision or
            checked != evidence.check(ref)):
        return None
    sources = evidence.condition_sources(ref, checked)
    anchored = {(s["locator"], s["content_sha256"]) for s in sources}
    condition, = checked["conditions"]
    if (condition["status"] != "contradicted" or set(scope.needs) != {condition["key"]} or
            (condition.get("field"), condition.get("content_sha256")) not in anchored):
        return None
    return sources


def exact_fit_answer(catalog, message, *, store_id_only=False):
    """Check only the stated SKU and distinguish unchecked conditions from incompatibility."""
    scope = _fit_scope(catalog, message, store_id_only=store_id_only)
    if not isinstance(scope, _FitScope):
        return scope
    evidence = EvidenceTools(catalog, revision=catalog.manifest()["revision"], allowed_fields=PUBLIC_CATALOG_FIELDS,
                             requirements=scope.needs, allowed_offer_ids={scope.row["offer_id"]})
    return _checked_fit_answer(scope, evidence)


def different_unit_handoff(evidence, message):
    """Ground an exact quantity inquiry when the catalog only gives the other unit."""
    if len(evidence.rows) != 1 or set(evidence.requirements) not in ({"seats"}, {"devices"}):
        return None
    from backend.intent import fold

    scope = _fit_scope(evidence.catalog, fold(message))
    if not isinstance(scope, _FitScope) or scope.remaining or scope.needs != evidence.requirements:
        return None
    sku = scope.row["offer_id"]
    if "catalog:" + sku not in evidence.rows:
        return None
    scoped = EvidenceTools(evidence.catalog, revision=evidence.revision, allowed_fields=evidence.allowed_fields,
                           requirements=scope.needs, allowed_offer_ids=evidence.allowed_ids)
    result = _checked_fit_answer(scope, scoped)
    key, = scope.needs
    other = _NUMERIC_FIELDS["devices" if key == "seats" else "seats"]
    if ((result.get("assessment") or {}).get("conditions") != [{"key": key, "status": "unknown"}]
            or not any(source.get("locator") == other for source in result["sources"])):
        return None
    result["answer"] += " Передаю вопрос о покрытии лицензии менеджеру."
    result.update(manager_offer_ids=[sku], manager_question=[{"offer_id": sku, "fields": [_FIT_LABEL[key]]}])
    return result


def _checked_fit_answer(scope, evidence):
    row, needs, remaining = scope
    clarification = _fit_clarification()
    sku = row["offer_id"]
    ref = "catalog:" + sku
    if evidence.search("offer_id:" + sku, True)["status"] != "exact_found":
        return clarification
    identity = evidence.read(ref, "/name")
    if identity["status"] != "verified":
        return {**clarification, "status": "unknown", "answer": "Карточка с проверяемым источником недоступна."}
    assessment = evidence.check(ref)
    if assessment["status"] != "checked":
        return {**clarification, "status": "unknown", "answer": "Данные позиции изменились. Требуется повторная проверка."}
    sources = evidence.condition_sources(ref, assessment)
    facts = {s["locator"]: s for s in sources}
    lines = [f"Проверка артикула {sku}."]
    for condition in assessment["conditions"]:
        key = condition["key"]
        label = _FIT_LABEL.get(key, "тип лицензии")
        source = facts.get(condition.get("field"))
        if condition["status"] == "unknown" or not source:
            lines.append(f"Не подтверждено условие «{label}».")
            if source and source["locator"] == _SEAT_LIMIT:
                lines.append(f"В карточке верхняя граница — «{source['value']}». Полный диапазон не подтверждён.")
            if key in {"seats", "devices"}:
                other = "devices" if key == "seats" else "seats"
                unit = evidence.read(ref, _NUMERIC_FIELDS[other])
                if unit["status"] == "verified":
                    lines.append(f"Отдельно указано {_FIT_LABEL[other]} — «{unit['value']}».")
                    if unit["field"] not in facts:
                        sources.append({"offer_id": sku, **unit["source"], "value": unit["value"]})
        else:
            match = "выполняется" if condition["status"] == "supported" else "не выполняется"
            qualification = "верхняя граница" if source["locator"] == _SEAT_LIMIT else "значение"
            lines.append(f"Условие «{label} — {needs[key]}» {match}. В карточке {qualification} — «{source['value']}».")
    if evidence.check(ref) != assessment:
        return {**clarification, "status": "unknown", "answer": "Данные позиции изменились. Требуется повторная проверка."}
    if remaining:
        assessment["conditions"].append({"key": "other", "status": "unknown"})
        if assessment["verdict"] == "supported":
            assessment["verdict"] = "unknown"
        lines.append("Остальные условия запроса по этой проверке не подтверждены.")
    if not sources:
        sources.append({"offer_id": sku, **identity["source"], "value": identity["value"]})
    verified = assessment["verdict"] == "supported"
    from .consultation import _view

    return {"status": "answered" if verified else "unknown", "answer": " ".join(lines), "assessment": assessment,
            "sources": sources, "offers": [_view(evidence.rows[ref])] if verified else [],
            **({"escalate": True} if assessment["verdict"] == "unknown" else {})}


def exact_sku_license_fallback(catalog, result, message, needs):
    """Ground a rules refusal when one named SKU has an explicit opposing license attribute."""
    if result.get("assessment") or result.get("offers") or result.get("sources"):
        return
    if result.get("quote_calculation") or result.get("quote_draft") or result.get("status") != "unknown":
        return
    target = needs.get("license_kind") if isinstance(needs, dict) else None
    if target not in ("new", "renewal") or result.get("reason_code") != "license_type_unconfirmed":
        return
    sku = _named_sku(message)
    row = _exact_offer(catalog, sku) if sku else None
    if row is None:
        return
    offer_id = row["offer_id"]
    revision = catalog.manifest()["revision"]
    evidence = EvidenceTools(catalog, revision=revision, allowed_fields=PUBLIC_CATALOG_FIELDS,
                             requirements=needs, allowed_offer_ids={offer_id})
    ref = "catalog:" + offer_id
    if evidence.search("offer_id:" + offer_id, True).get("status") != "exact_found":
        return
    if evidence.read(ref, "/name").get("status") != "verified":
        return
    assessment = evidence.check(ref)
    if assessment.get("status") != "checked" or assessment.get("verdict") != "contradicted":
        return
    condition = next((item for item in assessment.get("conditions", []) if item.get("key") == "license_kind"), None)
    if not condition or condition.get("status") != "contradicted" or condition.get("field") != _LICENSE:
        return
    matched = [source for source in evidence.condition_sources(ref, assessment)
               if source.get("locator") == _LICENSE and source.get("offer_id") == offer_id and source.get("value")]
    if len(matched) != 1 or matched[0].get("content_sha256") != condition.get("content_sha256"):
        return
    requested = "первичной покупки" if target == "new" else "продления"
    result["answer"] = (f"Артикул {offer_id} не подходит для {requested}. "
                        f"Тип лицензии в карточке — {matched[0]['value']}.")
    result["assessment"] = assessment
    result["sources"] = matched
    result["reason_code"] = "license_type_contradicted"


def cite_rules_fact(catalog, result, message, *, offered_source=None):
    """Cite a visible scalar from the current row for a named or owner-selected item."""
    from .memory_layers import catalog_question_field, selected_question_field
    if (result.get("path"), result.get("status")) != ("C", "answered"):
        return
    offers = result.get("offers") or []
    if len(offers) != 1:
        return
    sku = offers[0].get("offer_id")
    field = catalog_question_field(message, sku)
    needs_selection = field is None
    if needs_selection:
        if offered_source is None or (result.get("state") or {}).get("selected_offer_id") != sku:
            return
        field = selected_question_field(message)
        if not field:
            return
    row = catalog.get(sku)
    current_revision = catalog.manifest()["revision"] if row else None
    if needs_selection:
        prior = offered_source(sku)
        if (not row or not prior or row.get("source_revision") != current_revision or row.get("url") != offers[0].get("url")
                or (prior.get("revision"), prior.get("url")) != (current_revision, row.get("url"))):
            from .consultation import _result, _state
            result.clear()
            result.update(_result("Выберите позицию из актуальной подборки, чтобы я проверил её характеристику.",
                                  _state(None), "C", "clarify"))
            return
    if not row or not _catalog_card_url(row.get("url"), sku):
        return
    anchor = _anchor(row, field)
    if anchor is None or anchor.evidence.revision != current_revision:
        return
    displayed = (offers[0].get("version") if field == "/version"
                 else (offers[0].get("attrs") or {}).get(field.removeprefix("/attrs/")))
    label = "Версия" if field == "/version" else field.removeprefix("/attrs/")
    field_text = f"{label} — {anchor.value.rstrip('.')}"
    if displayed != anchor.value or not re.search(
            rf"(?<!\w){re.escape(field_text)}(?:\.(?:\s|$)|$)", result.get("answer") or "", re.I):
        return
    sources = result.get("sources") or []
    if (any(s.get("locator") == field for s in sources)
            or not any(s.get("offer_id") == sku and s.get("revision") == anchor.evidence.revision
                       and s.get("url") == anchor.evidence.url for s in sources)):
        return
    result["sources"] = [s for s in sources if s.get("locator") or s.get("offer_id") != sku]
    result["sources"].append({"offer_id": sku, **_observation(anchor)["source"], "value": anchor.value})
