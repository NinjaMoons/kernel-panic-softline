"""Four public Softline Подписки anchors. Diagnostic retrieval keys are not IDs.

Excerpts were read from the public pages on 2026-11-27. Activation sentences match
the previously reviewed SHA-256. The access-email paragraphs are the rendered
text of the same sections; older diagnostic digests of those paragraphs did not
match and are not canonical. No offer is linked.
"""

from .enrichment_contract import DocumentScope, EvidenceRef, SourceAnchor, content_digest


OBSERVED_AT = "2026-11-27"
REVISION = "docs.softline.com/subscriptions@2026-11-27"
OWNER = "docs.softline.com"
PLATFORM = "Softline Подписки"
_BASE = "https://docs.softline.com/ru-ru/subscriptions/"

_COMMERCIAL_ACTIVATION = (
    "Активация подписки происходит автоматически в течение некоторого времени после оплаты заказа."
)
_TRIAL_ACTIVATION = (
    "Активация подписки происходит автоматически в течение некоторого времени после оформления заказа."
)
_COMMERCIAL_EMAIL = (
    "На почту придет информационное письмо с данными для доступа к купленному продукту. "
    "В зависимости от производителя предоставляется логин и пароль к порталу вендора или ключи активации, "
    "а также инструкция. Тема письма: Softline: Ваш заказ выполнен, подписка "
    "[номер подписки, название продукта] активирована"
)
_TRIAL_EMAIL = (
    "На почту придет информационное письмо с данными для доступа к приобретенному продукту. "
    "В зависимости от вендора может предоставляться логин и пароль к порталу вендора или ключи активации, "
    "а также инструкция. Тема письма: Softline: Ваш заказ выполнен, подписка "
    "[номер подписки, название продукта] активирована"
)

# Visible heading on both pages. data-hash values from an offline review are not canonical.
_HEADING = "heading:Активация подписки"


def _record(page: str, subject: str, paragraph: str, excerpt: str) -> dict:
    purchase = page
    return {
        "purchase_kind": purchase,
        "subject": subject,
        "excerpt": excerpt,
        "source_id": f"doc:softline-subscriptions:{page}:{subject}",
        "document_id": f"doc:softline-subscriptions:{page}",
        "assertion_id": f"doc:softline-subscriptions:{page}:{subject}",
        "section_id": f"doc:softline-subscriptions:{page}:activation-heading",
        "url": _BASE + page,
        "locator": f"{_HEADING}/paragraph:{paragraph}",
    }


CORPUS = (
    _record("commercial", "activation", "1", _COMMERCIAL_ACTIVATION),
    _record("commercial", "access_email", "2", _COMMERCIAL_EMAIL),
    _record("trial", "activation", "1", _TRIAL_ACTIVATION),
    _record("trial", "access_email", "2", _TRIAL_EMAIL),
)
_BY_KEY = {(row["purchase_kind"], row["subject"]): row for row in CORPUS}
_BY_SOURCE = {row["source_id"]: row for row in CORPUS}


def build_document_anchor(row: dict) -> SourceAnchor:
    """Build the anchor from the packaged excerpt. The hash is computed here, not copied."""
    excerpt = row["excerpt"]
    scope = DocumentScope(
        kind="public_document",
        topic=row["purchase_kind"],
        document_id=row["document_id"],
        assertion_id=row["assertion_id"],
        section_id=row["section_id"],
        owner=OWNER,
        platform=PLATFORM,
        program=PLATFORM,
        purchase_kind=row["purchase_kind"],
        observed_at=OBSERVED_AT,
    )
    evidence = EvidenceRef(
        source_id=row["source_id"],
        url=row["url"],
        locator=row["locator"],
        revision=REVISION,
        content_sha256=content_digest(excerpt),
        scope=scope,
        status="verified",
    )
    return SourceAnchor(evidence=evidence, value=excerpt)


def reread_document(ref: EvidenceRef) -> str | None:
    """Return the excerpt only when the packaged bytes still match the reference."""
    if not isinstance(ref.scope, DocumentScope) or ref.status != "verified":
        return None
    row = _BY_SOURCE.get(ref.source_id)
    if row is None or ref.url != row["url"] or ref.locator != row["locator"] or ref.revision != REVISION:
        return None
    excerpt = row["excerpt"]
    if content_digest(excerpt) != ref.content_sha256:
        return None
    scope = ref.scope
    if scope.document_id != row["document_id"] or scope.assertion_id != row["assertion_id"]:
        return None
    if scope.purchase_kind != row["purchase_kind"] or scope.offer_id is not None:
        return None
    if scope.observed_at != OBSERVED_AT:
        return None
    return excerpt


def anchor_for(purchase_kind: str, subject: str) -> SourceAnchor | None:
    row = _BY_KEY.get((purchase_kind, subject))
    if row is None:
        return None
    return build_document_anchor(row)
