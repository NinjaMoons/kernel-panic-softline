"""Read-only, turn-scoped evidence for an explicitly approved catalog snapshot."""

import re
import sqlite3

from pydantic import ValidationError

from .enrichment_contract import CatalogScope, EvidenceRef, SourceAnchor, content_digest
from .enrichment_sources import _store_url, build_anchor
from .journal import _redact, _source_url
from .windows_family import desktop_windows_conflicts


_IDENTIFIER = re.compile(r"[\w][\w.+:/-]{0,119}", re.UNICODE)
_OS = "/attrs/Операционная система"
_SEATS = "/attrs/К-во пользователей"
_EXTRA = {"/price", "/currency", "/available", "/offer_id", "/vendor_code"}
_WINDOWS_EDITION = re.compile(
    r"(?:только )?(windows (?:server )?\d+(?:\.\d+)*)(?: (?:pro|professional|home|enterprise|education|"
    r"standard|datacenter|ltsc|ltsb|x64|x86|домашняя|профессиональная|корпоративная))*"
)


def _safe_row(row, revision, allowed):
    offer_id = row.get("offer_id")
    return (isinstance(offer_id, str) and offer_id in allowed and bool(re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", offer_id))
            and _redact(offer_id, 129) == offer_id and row.get("source_revision") == revision
            and _store_url(row.get("url")) and _source_url(row["url"]) == row["url"])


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
    if field == "/price":
        if not re.fullmatch(r"[0-9]{1,16}(?:\.[0-9]{1,6})?", value) or not re.search(r"[1-9]", value):
            return None
    if field == "/currency" and not re.fullmatch(r"[A-Z]{3}", value):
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


def _seats(value, requested):
    if type(requested) is not int or requested < 1:
        return "unknown"
    text = value.casefold().strip()
    exact = re.fullmatch(r"([1-9]\d{0,5})(?:\s+(?:пользовател\w*|чел\.?))?", text)
    if exact:
        return "supported" if int(exact[1]) == requested else "contradicted"
    interval = re.fullmatch(r"(?:от\s+)?([1-9]\d{0,5})\s*(?:[-–—]|до)\s*([1-9]\d{0,5})", text)
    upper = re.fullmatch(r"до\s+([1-9]\d{0,5})(?:\s+пользовател\w*)?", text)
    if interval or upper:
        low, high = (int(interval[1]), int(interval[2])) if interval else (1, int(upper[1]))
        if low <= high:
            return "supported" if low <= requested <= high else "contradicted"
    return "unknown"


class EvidenceTools:
    def __init__(self, catalog, *, revision: str, allowed_fields: frozenset[str],
                 requirements: dict, allowed_offer_ids: frozenset[str]):
        self.catalog = catalog
        self.revision = revision
        self.allowed_fields = frozenset(allowed_fields)
        self.allowed_ids = frozenset(allowed_offer_ids)
        self.requirements = dict(requirements)
        self.rows = {}
        self._reads = {}
        self._checked = set()

    def search(self, query: str, exact: bool) -> dict:
        if not isinstance(query, str) or not 1 <= len(query.strip()) <= 400 or type(exact) is not bool:
            return {"status": "invalid_query", "items": []}
        query = query.strip()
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
                    rows = recovered.offers if recovered else []
                if self.catalog.manifest()["revision"] != self.revision:
                    return {"status": "search_failed", "items": []}
            items = []
            for row in rows:
                ref = "catalog:" + row["offer_id"]
                self.rows[ref] = row
                item = {"ref": ref}
                if "/name" in self.allowed_fields and (name := _anchor(row, "/name")):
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
        anchor = _anchor(row, field)
        if anchor is None:
            return {"status": "unknown"}
        self._reads[ref, field] = anchor
        self._checked.discard(ref)
        result = _observation(anchor)
        if field == "/price":
            related = {}
            for sibling in ("/currency", "/available"):
                self._reads.pop((ref, sibling), None)
                if sibling in self.allowed_fields and (fact := _anchor(row, sibling)):
                    self._reads[ref, sibling] = fact
                    related[sibling] = _observation(fact)
            if related:
                result["related"] = related
        return result

    def check(self, ref: str) -> dict:
        row = self._current(ref)
        reads = {field: anchor for (key, field), anchor in self._reads.items() if key == ref}
        if row is None or not reads or any(_anchor(row, field) != anchor for field, anchor in reads.items()):
            self._checked.discard(ref)
            return {"status": "unverified", "verdict": "unknown", "conditions": []}
        conditions = []
        for key, target in self.requirements.items():
            if target is None:
                continue
            locator = {"platform": _OS, "seats": _SEATS}.get(key)
            anchor = _anchor(row, locator) if locator in self.allowed_fields else None
            status = "unknown"
            if anchor:
                status = _platform(anchor.value, target, row) if key == "platform" else _seats(anchor.value, target)
            condition = {"key": key if locator else "other", "status": status}
            if anchor:
                condition["field"] = locator
                condition["content_sha256"] = anchor.evidence.content_sha256
            conditions.append(condition)
        statuses = {condition["status"] for condition in conditions}
        verdict = "contradicted" if "contradicted" in statuses else "unknown" if "unknown" in statuses else "supported"
        self._checked.add(ref)
        return {"status": "checked", "ref": ref, "verdict": verdict, "revision": self.revision,
                "conditions": conditions}

    def verified(self, ref: str, field: str, value: str) -> bool:
        if not isinstance(ref, str) or not isinstance(field, str) or ref not in self._checked:
            return False
        anchor = self._reads.get((ref, field))
        return bool(anchor and value == anchor.value and self.check(ref)["status"] == "checked")

    def rendered_fact(self, ref: str, field: str, value: str) -> dict | None:
        """Render only the same verified anchors the provider was permitted to observe."""
        if not self.verified(ref, field, value):
            return None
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
        sources = [{"offer_id": item.evidence.scope.offer_id, **_observation(item)["source"], "value": item.value}
                   for item in facts]
        return {"answer": answer, "status": status, "sources": sources}
