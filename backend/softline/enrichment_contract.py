"""Versioned boundary for search hints backed by current Softline sources."""

from hashlib import sha256
import json
from typing import Annotated, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator, model_validator


SCHEMA_VERSION = 1
Identifier = Annotated[str, StringConstraints(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9_.:-]+$")]
Revision = Annotated[str, StringConstraints(min_length=1, max_length=128)]
Digest = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
ShortText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=320)]


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


class CatalogScope(Contract):
    kind: Literal["catalog_offer"] = "catalog_offer"
    offer_id: Identifier
    family_id: Identifier | None = None
    edition: ShortText | None = None
    license_kind: Literal["new", "renewal", "upgrade", "addon", "unknown"] = "unknown"
    unit: Literal["user", "device", "workstation", "host", "vm", "cpu", "mailbox", "unknown"] = "unknown"


class DocumentScope(Contract):
    """Public or reviewed document fact. Catalog offer fields stay on CatalogScope.

    Older payloads with only kind and topic remain valid. A document fact does not
    select an offer: offer_id stays empty until a separate check links one.
    """

    kind: Literal["public_document", "reviewed_knowledge"]
    topic: Identifier
    document_id: Identifier | None = None
    assertion_id: Identifier | None = None
    section_id: Identifier | None = None
    owner: Identifier | None = None
    platform: ShortText | None = None
    family: ShortText | None = None
    edition: ShortText | None = None
    version: ShortText | None = None
    program: ShortText | None = None
    purchase_kind: Literal["commercial", "trial", "unknown"] | None = None
    offer_id: Identifier | None = None
    observed_at: Annotated[str, StringConstraints(pattern=r"^\d{4}-\d{2}-\d{2}$")] | None = None
    applicable_period: ShortText | None = None


EvidenceScope = Annotated[CatalogScope | DocumentScope, Field(discriminator="kind")]


class EvidenceRef(Contract):
    source_id: Identifier
    url: Annotated[str, StringConstraints(min_length=1, max_length=1600)]
    locator: ShortText
    revision: Revision
    content_sha256: Digest
    scope: EvidenceScope
    status: Literal["verified", "unknown", "conflict", "revoked"]

    @field_validator("url")
    @classmethod
    def public_https(cls, value: str) -> str:
        parts = urlsplit(value)
        if parts.scheme != "https" or not parts.hostname or parts.username or parts.password:
            raise ValueError("evidence URL must be credential-free HTTPS")
        return value

    @model_validator(mode="after")
    def catalog_identity(self):
        if isinstance(self.scope, CatalogScope):
            if self.source_id != f"catalog:{self.scope.offer_id}" or not self.locator.startswith("/"):
                raise ValueError("catalog evidence requires a canonical offer and a JSON pointer")
        return self


class SourceAnchor(Contract):
    evidence: EvidenceRef
    value: Annotated[str, StringConstraints(min_length=1, max_length=2400)]

    @model_validator(mode="after")
    def verified_value(self):
        if self.evidence.status != "verified" or self.evidence.content_sha256 != content_digest(self.value):
            raise ValueError("anchor must match verified source content")
        return self


class QuestionHint(Contract):
    hint_id: Identifier
    question: ShortText
    aliases: tuple[ShortText, ...] = Field(default=(), max_length=8)
    evidence: tuple[EvidenceRef, ...] = Field(min_length=1, max_length=4)
    generator: Identifier
    validation: Literal["accepted", "rejected", "draft"]

    @model_validator(mode="after")
    def accepted_evidence(self):
        if self.validation == "accepted" and any(ref.status != "verified" for ref in self.evidence):
            raise ValueError("accepted hints must link to verified evidence")
        return self


class HintBatch(Contract):
    schema_version: Literal[1] = SCHEMA_VERSION
    catalog_revision: Revision
    hints: tuple[QuestionHint, ...] = Field(max_length=512)

    @model_validator(mode="after")
    def consistent_revision(self):
        unique = set()
        for record in self.hints:
            if record.hint_id in unique:
                raise ValueError("duplicate hint ID")
            unique.add(record.hint_id)
            if any(isinstance(ref.scope, CatalogScope) and ref.revision != self.catalog_revision for ref in record.evidence):
                raise ValueError("catalog evidence uses a different snapshot")
        return self


def content_digest(value: str) -> str:
    return sha256(value.encode("utf-8")).hexdigest()


if __name__ == "__main__":
    schemas = {model.__name__: model.model_json_schema() for model in (SourceAnchor, HintBatch)}
    print(json.dumps(schemas, ensure_ascii=True, indent=2))
