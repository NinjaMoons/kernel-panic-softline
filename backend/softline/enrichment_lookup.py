"""Use accepted, snapshot-pinned question hints to resolve supported catalog fields."""

import re
from stat import S_ISREG
from threading import Lock
import unicodedata
from pathlib import Path

from .consultation import _clean, _outside_catalog_duration
from .enrichment_contract import CatalogScope, HintBatch
from .enrichment_sources import resolve_anchor
from .references import PLATFORM, SKU_REFERENCE


_MAX_BATCH_BYTES = 1024 * 1024
_OS_LOCATOR = "/attrs/Операционная система"
_OUTSIDE_PROPERTY = re.compile(
    r"\b(?:и|или|либо|но|не|без|ключ\w*|активаци\w*|перенос\w*|перенест\w*|"
    r"возврат\w*|вернуть|цен\w*|стоимост\w*|достав\w*|оплат\w*|скача\w*|"
    r"активир\w*|гаранти\w*|поддержк\w*)\b"
    r"|[?!]\s+\S",
)
_OS_LIST_REQUEST = re.compile(
    r"(?:пожалуйста,? )?(?:хочу|нужно) узнать "
    r"(?:(?:список|перечень) поддерживаемых (?:ос|операционных систем)"
    r"|поддерживаемые (?:ос|операционные системы)) (?:для(?: позиции с)?|по)"
)
_FIELD_QUESTIONS = {
    "/attrs/Срок действия": (
        "Срок действия",
        re.compile(r"\b(?:срок\w*\s+действ\w*|на сколько|до как(?:ого|ой) момент\w*|как долго|какой период)\b|\bдейству\w*"),
    ),
    _OS_LOCATOR: (
        "Операционная система",
        re.compile(r"\b(?:операционн\w*\s+систем\w*|на какой ос|для какой ос|под какой ос|какие платформ\w*)\b"),
    ),
}


def _phrase(value: str) -> str:
    value = unicodedata.normalize("NFKC", value).casefold().replace("ё", "е")
    return " ".join(value.strip().rstrip("?!。").split())


class QuestionLookup:
    def __init__(self, batch: HintBatch):
        self.catalog_revision = batch.catalog_revision
        self._queries = {}
        self._supported_os = {}
        for hint in batch.hints:
            if hint.validation != "accepted" or len(hint.evidence) != 1:
                continue
            ref = hint.evidence[0]
            if not isinstance(ref.scope, CatalogScope) or ref.locator not in _FIELD_QUESTIONS:
                continue
            for phrase in (hint.question, *hint.aliases):
                normalized = _phrase(phrase)
                self._queries.setdefault(normalized, set()).add(ref)
                if ref.locator != _OS_LOCATOR:
                    continue
                article = list(SKU_REFERENCE.finditer(normalized))
                if len(article) == 1 and article[0][1].rstrip(".") == _clean(ref.scope.offer_id):
                    wording = SKU_REFERENCE.sub(" ", normalized)
                    if _FIELD_QUESTIONS[_OS_LOCATOR][1].search(wording):
                        self._supported_os.setdefault(ref.scope.offer_id, set()).add(ref)

    @classmethod
    def from_path(cls, path: str | Path):
        with Path(path).open("rb") as source:
            raw = source.read(_MAX_BATCH_BYTES + 1)
        if len(raw) > _MAX_BATCH_BYTES:
            raise ValueError("Question hint batch exceeds maximum size")
        return cls(HintBatch.model_validate_json(raw))

    def answer(self, catalog, question: str, baseline: dict) -> dict | None:
        # Reuse exact product resolution in consult. Never introduce alternatives.
        if (
            (baseline["path"], baseline["status"]) != ("A", "results")
            or len(baseline["offers"]) != 1 or len(baseline["sources"]) != 1
        ):
            return None
        normalized = _clean(question)
        articles = list(SKU_REFERENCE.finditer(normalized))
        if len(articles) != 1:
            return None
        named_sku = articles[0]
        scope_text = normalized[:named_sku.start()] + " " + normalized[named_sku.end():]
        if (
            _OUTSIDE_PROPERTY.search(scope_text) or PLATFORM.search(scope_text)
            or _outside_catalog_duration(scope_text)
        ):
            return None
        offer = baseline["offers"][0]
        source = baseline["sources"][0]
        references = self._queries.get(_phrase(question))
        supported_os_request = (
            references is None
            and not normalized[named_sku.end():].strip(".?!。 \t\r\n")
            and _OS_LIST_REQUEST.fullmatch(_phrase(scope_text).rstrip(".").strip()) is not None
        )
        if supported_os_request:
            references = self._supported_os.get(offer["offer_id"])
        if references is None or len(references) != 1:
            return None
        ref = next(iter(references))
        label, grammar = _FIELD_QUESTIONS[ref.locator]
        if (
            ref.scope.offer_id != offer["offer_id"]
            or (source.get("revision"), source.get("url")) != (ref.revision, ref.url)
            or not (supported_os_request or grammar.search(scope_text))
        ):
            return None
        canonical = catalog.get(ref.scope.offer_id)
        if canonical is None or named_sku[1].rstrip(".") not in {
            _clean(str(canonical.get(key) or "")) for key in ("offer_id", "vendor_code")
        }:
            return None
        value = resolve_anchor(ref, canonical)
        shown = offer["attrs"].get(label)
        if not value or not shown or _clean(shown) != _clean(value) or _clean(value) in {
            "не указано", "неизвестно", "другое или отсутствует", "-", "—",
        }:
            return None
        return {
            **baseline,
            "answer": f'{offer["name"]}. По записи каталога. {label} — {shown.rstrip(".")}.',
            "path": "C",
            "status": "answered",
            "state": {**baseline["state"], "selected_offer_id": None, "candidate_ids": []},
        }


class PublishedQuestionHints:
    """Read an atomically published bounded package once per file version."""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self._lock = Lock()
        self._identity = None
        self._lookup = None

    def _signature(self):
        info = self.path.stat()
        if not S_ISREG(info.st_mode):
            raise OSError("Question hint package is not a regular file")
        return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)

    def get(self) -> QuestionLookup | None:
        with self._lock:
            try:
                identity = self._signature()
                if identity != self._identity:
                    try:
                        lookup = QuestionLookup.from_path(self.path)
                    except ValueError:
                        lookup = None
                    if self._signature() != identity:
                        return None
                    self._identity, self._lookup = identity, lookup
            except OSError:
                return None
            return self._lookup
