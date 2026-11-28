"""Resolve a small set of observable catalog fields without widening their scope."""

from collections.abc import Mapping
from urllib.parse import urlsplit

from pydantic import ValidationError

from .enrichment_contract import CatalogScope, DocumentScope, EvidenceRef, SourceAnchor, content_digest


def _pointer(path: tuple[str, ...]) -> str:
    return "/" + "/".join(part.replace("~", "~0").replace("/", "~1") for part in path)


_ATTRS = (
    "Тип лицензии", "Срок действия", "Операционная система", "Совместимая архитектура/платформа",
    "К-во пользователей", "К-во пользователей до", "К-во устройств", "Единица лицензирования", "Единица измерения",
    "Тип продукта", "Конечный пользователь",
)
_PATHS = [(field,) for field in ("name", "version", "vendor", "category")]
_PATHS.extend(("attrs", field) for field in _ATTRS)
_ALLOWED = {_pointer(path): path for path in _PATHS}
_UNKNOWN = {"", "-", "—", "нет", "n/a", "не указано", "не задано", "не применимо", "unknown"}


def _store_url(url: object) -> bool:
    if not isinstance(url, str) or not url.isprintable() or any(char.isspace() or char == "\\" for char in url):
        return False
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    return bool(
        parts.scheme == "https" and parts.netloc.casefold() == "store.softline.ru"
        and parts.path.startswith("/") and not parts.path.startswith("//") and len(parts.path) > 1
        and not parts.query and not parts.fragment
    )


def build_anchor(offer: Mapping | None, locator: str) -> SourceAnchor | None:
    """Read exactly the allowed scalar as stored by the catalog importer."""
    path = _ALLOWED.get(locator)
    if not path or offer is None or not _store_url(offer.get("url")):
        return None
    value: object = offer
    for part in path:
        if not isinstance(value, Mapping):
            return None
        value = value.get(part)
    if (not isinstance(value, str) or not 1 <= len(value) <= 320
            or not value.isprintable() or value.strip().casefold() in _UNKNOWN):
        return None
    try:
        scope = CatalogScope(offer_id=offer.get("offer_id"))
        evidence = EvidenceRef(
            source_id=f"catalog:{scope.offer_id}", url=offer["url"], locator=locator,
            revision=offer.get("source_revision"), content_sha256=content_digest(value),
            scope=scope, status="verified",
        )
    except ValidationError:
        return None
    return SourceAnchor(evidence=evidence, value=value)


def resolve_anchor(ref: EvidenceRef, offer: Mapping | None) -> str | None:
    """Re-read a verified catalog field or a packaged public excerpt."""
    if ref.status != "verified":
        return None
    if isinstance(ref.scope, CatalogScope):
        current = build_anchor(offer, ref.locator)
        return current.value if current is not None and current.evidence == ref else None
    if isinstance(ref.scope, DocumentScope):
        from .document_sources import reread_document

        return reread_document(ref)
    return None
