"""Public catalog evidence may be searched freely only by this pinned loopback profile."""

from dataclasses import dataclass, field
import re

from .journal import _catalog_card_url, _redact
from .ollama_tools_runtime import OllamaTools


_REVISION = re.compile(r"[A-Za-z0-9_.:-]{1,128}")
_LINK_OR_FILE = re.compile(
    r"\b(?:[a-z][a-z0-9+.-]*://|file:|[a-z]:[\\/]|www\.[\w-]+\.)"
    r"|(?:^|\s)(?:\\\\|(?:~|\.{1,2})[\\/]|/[\w.-])", re.I)
_PRIVATE = re.compile(r"\b(?:инн|кпп|огрн|бик|снилс)\s*[:=№-]?\s*\d", re.I)


def local_question_allowed(message):
    return (isinstance(message, str) and 0 < len(message.strip()) <= 2400
            and _redact(message, len(message)) == message
            and not _LINK_OR_FILE.search(message) and not _PRIVATE.search(message))


@dataclass(frozen=True)
class LocalDiscovery:
    provider: OllamaTools = field(repr=False)
    revision: str

    def __post_init__(self):
        if type(self.provider) is not OllamaTools:
            raise ValueError("Local discovery requires the built-in loopback Ollama transport")
        if not isinstance(self.revision, str) or not _REVISION.fullmatch(self.revision):
            raise ValueError("Local discovery requires one explicit catalog revision")

    def bound_to(self, provider):
        return provider is self.provider and type(provider) is OllamaTools

    @property
    def fields(self):
        from .agent_evidence import PUBLIC_CATALOG_FIELDS
        return PUBLIC_CATALOG_FIELDS

    @property
    def offer_ids(self):
        # A typed scope avoids materializing every row and cannot arrive from an outbound JSON manifest.
        return self

    def __contains__(self, offer_id):
        return (isinstance(offer_id, str) and re.fullmatch(r"[a-zA-Z0-9_.:-]{1,128}", offer_id) is not None
                and not _PRIVATE.search(offer_id))

    def permits_store_url(self, url, offer_id):
        return _catalog_card_url(url, offer_id) is not None

    def approves(self, message, revision):
        return revision == self.revision and local_question_allowed(message)
