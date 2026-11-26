"""Versioned, synthetic troubleshooting KB and conservative report extraction."""

import re
from hashlib import sha256
from pathlib import Path
from typing import Literal, get_args

from pydantic import Field, model_validator

from ..dataset import StrictModel
from ..support_contract import Blocker, Identifier, Source, StepKind
from .models import ContextField, Evidence, Facts, Recommendation

CONTEXT_FIELDS: tuple[ContextField, ...] = get_args(ContextField)
VERSION_VALUE = re.compile(r"v?(\d{1,6}(?:\.\d{1,6}){0,3}(?:[-+][a-z0-9.-]{1,24})?)", re.I)
VERSION_LABEL = re.compile(
    r"(?<!\w)(?:версия|версии|версией|version|build)\s*(?:[:=]\s*)?([\w.+-]+)|"
    r"(?<![\w.-])(v\d[\w.+-]*)(?![\w.-])", re.I,
)
UNKNOWN_VERSION = re.compile(
    r"(?:верси[яию]|version)(?:\s+приложения)?\s*[:=]?\s*(?:неизвестн[ао]?|не знаю|unknown)\b|"
    r"не знаю версию\b", re.I,
)
PARTIAL = re.compile(r"\b(?:на части компьютеров|на некоторых компьютерах|some computers)\b", re.I)
OUTAGE = re.compile(r"\b(?:на всех компьютерах|all computers)\b", re.I)
_SYMPTOM_STOP = frozenset({
    "после", "все", "это", "при", "для", "или", "уже", "еще", "ещё", "the", "after",
    "wont", "open", "если", "только", "программа", "приложение", "программы", "приложения",
})
_STEMS = (
    ("апдейт", "обновл"), ("update", "обновл"), ("обновл", "обновл"),
    ("тормоз", "тормоз"), ("висн", "тормоз"), ("лага", "тормоз"),
    ("запуска", "запуск"), ("запуск", "запуск"), ("открыва", "запуск"), ("старту", "запуск"),
    ("связ", "связ"), ("баннер", "баннер"), ("пространств", "простран"),
    ("workspace", "workspace"), ("offline", "offline"), ("пуст", "пуст"),
    ("медлен", "тормоз"),
)


class Alias(StrictModel):
    value: Identifier
    phrases: tuple[str, ...] = Field(min_length=1)


class SymptomAlias(Alias):
    issue_type: Identifier


class Rule(StrictModel):
    step_id: Identifier
    kind: Identifier
    instruction: str = Field(min_length=1, max_length=700)
    approved: bool
    can_resolve: bool
    on_not_resolved: Identifier | None = None
    on_not_applicable: Identifier | None = None


class Playbook(StrictModel):
    source: Source
    status: Literal["published", "draft", "withdrawn"]
    title: str = Field(min_length=1, max_length=160)
    product: Identifier
    symptom: Identifier
    platforms: tuple[Identifier, ...] = Field(min_length=1)
    versions: tuple[str, ...] = Field(min_length=1)
    steps: tuple[Rule, ...] = Field(min_length=1, max_length=64)

    @model_validator(mode="after")
    def validate_branches(self):
        ids = [rule.step_id for rule in self.steps]
        if len(set(ids)) != len(ids):
            raise ValueError("Step IDs must be unique within a playbook")
        for index, rule in enumerate(self.steps):
            for target in (rule.on_not_resolved, rule.on_not_applicable):
                if target is not None and target not in ids[index + 1:]:
                    raise ValueError("A branch must point to a later step in the same playbook")
        return self

    @property
    def digest(self) -> str:
        return sha256(self.model_dump_json().encode()).hexdigest()

    def rule(self, step_id: str) -> Rule:
        return next(rule for rule in self.steps if rule.step_id == step_id)

    def recommendation(self, rule: Rule) -> Recommendation | None:
        if not rule.approved or rule.kind not in get_args(StepKind):
            return None
        return Recommendation(
            step_id=rule.step_id, kind=rule.kind, source=self.source, instruction=rule.instruction,
        )


class Knowledge(StrictModel):
    synthetic: Literal[True]
    products: tuple[Alias, ...]
    symptoms: tuple[SymptomAlias, ...]
    platforms: tuple[Alias, ...]
    playbooks: tuple[Playbook, ...]

    @model_validator(mode="after")
    def validate_sources(self):
        published_ids = [
            p.source.source_id for p in self.playbooks if p.status == "published"
        ]
        if len(published_ids) != len(set(published_ids)):
            raise ValueError("Only one revision of an article may be published")
        for playbook in self.playbooks:
            if (
                playbook.product not in {item.value for item in self.products}
                or playbook.symptom not in {item.value for item in self.symptoms}
                or not set(playbook.platforms) <= {item.value for item in self.platforms}
                or any(not _version(version) or _version(version) != version for version in playbook.versions)
            ):
                raise ValueError("Playbook applicability must use canonical values")
        return self


def _version(value: str) -> str | None:
    match = VERSION_VALUE.fullmatch(value.strip().rstrip("."))
    return match[1].lower() if match else None


def _stem(word: str) -> str:
    for prefix, stem in _STEMS:
        if word.startswith(prefix):
            return stem
    return word[:6] if len(word) > 6 else word


def _stems(text: str) -> set[str]:
    stems = set()
    for word in re.findall(r"[a-zа-я0-9]+", fold_support(text)):
        if len(word) <= 2 or word in _SYMPTOM_STOP:
            continue
        stems.add(_stem(word))
    return stems


def fold_support(text: str) -> str:
    return text.casefold().replace("ё", "е")


def _find(aliases: tuple[Alias, ...], text: str) -> set[str]:
    return {
        alias.value
        for alias in aliases
        if any(
            re.search(r"(?<![\w-])" + re.escape(phrase) + r"(?![\w-]|\.\d)", text, re.I)
            for phrase in (alias.value, *alias.phrases)
        )
    }


class Catalog:
    """An immutable snapshot of the operator-controlled synthetic fixture."""

    def __init__(self, path: Path | None = None):
        self._knowledge = Knowledge.model_validate_json(
            (path or Path(__file__).with_name("knowledge_synthetic.json")).read_bytes()
        )
        self._aliases = {
            "product": self._knowledge.products,
            "symptom": self._knowledge.symptoms,
            "platform": self._knowledge.platforms,
        }

    def published_sources(self) -> frozenset[tuple[str, str]]:
        return frozenset(
            (p.source.source_id, p.source.source_revision)
            for p in self._knowledge.playbooks if p.status == "published"
        )

    def matching_products(self, text: str) -> tuple[str, ...]:
        return tuple(sorted(_find(self._knowledge.products, text)))

    def foreign_product_name(self, text: str) -> str | None:
        """A named program that is not in the published catalog. No playbook applies."""
        if self.matching_products(text):
            return None
        match = re.search(r"\b(?:программ\w*|приложени\w*|продукт\w*)\s+([A-Za-z][\w.-]{2,})", text)
        return match.group(1) if match else None

    def ambiguous_product_question(self, text: str) -> str | None:
        found = self.matching_products(text)
        if len(found) < 2:
            return None
        labels = []
        for value in found:
            alias = next(item for item in self._knowledge.products if item.value == value)
            labels.append(alias.phrases[0])
        labels.sort()
        return (
            "Название совпало с несколькими опубликованными продуктами: "
            + " и ".join(labels) + ". Уточните один. Инструкцию без однозначного продукта не выдаю."
        )

    def _semantic_symptom(self, description: str) -> str | None:
        """Map a paraphrase onto one published playbook symptom. Ties stay unresolved."""
        published = {
            playbook.symptom for playbook in self._knowledge.playbooks if playbook.status == "published"
        }
        text_stems = _stems(description)
        if not text_stems:
            return None
        catalogs = []
        for symptom in self._knowledge.symptoms:
            if symptom.value not in published:
                continue
            stems = set()
            for phrase in symptom.phrases:
                stems |= _stems(phrase)
            catalogs.append((symptom.value, stems))
        owners: dict[str, int] = {}
        for _value, stems in catalogs:
            for stem in stems:
                owners[stem] = owners.get(stem, 0) + 1
        scores: dict[str, tuple[int, int]] = {}
        for value, stems in catalogs:
            overlap = text_stems & stems
            distinctive = {stem for stem in overlap if owners.get(stem) == 1}
            if len(distinctive) >= 1 and len(overlap) >= 2:
                scores[value] = (len(distinctive), len(overlap))
        if len(scores) != 1:
            return None
        return next(iter(scores))

    def extract(self, description: str) -> tuple[Facts, tuple[Evidence, ...], bool]:
        values = {
            field: next(iter(matches))
            for field, aliases in self._aliases.items()
            if field != "symptom" and len(matches := _find(aliases, description)) == 1
        }
        symptom_matches = _find(self._aliases["symptom"], description)
        if len(symptom_matches) == 1:
            values["symptom"] = next(iter(symptom_matches))
        elif not symptom_matches:
            semantic = self._semantic_symptom(description)
            if semantic:
                values["symptom"] = semantic
        versions = {
            version for match in VERSION_LABEL.finditer(description)
            if (version := _version(match[1] or match[2]))
        }
        # A bare version is accepted next to an explicitly named product.
        for alias in self._knowledge.products:
            for phrase in (alias.value, *alias.phrases):
                pattern = r"(?<![\w-])" + re.escape(phrase) + r"\s+(v?\d[\w.+-]*)"
                versions.update(
                    version for value in re.findall(pattern, description, re.I)
                    if (version := _version(value))
                )
        unknown_version = bool(UNKNOWN_VERSION.search(description)) and not versions
        if len(versions) == 1:
            values["version"] = next(iter(versions))
        partial, outage = PARTIAL.search(description), OUTAGE.search(description)
        if bool(partial) != bool(outage):
            values["severity"] = "partial" if partial else "outage"
        evidence = tuple(Evidence(field=field, value=value) for field, value in values.items())
        return self.classify(Facts(**values)), evidence, unknown_version

    def normalize(self, field: ContextField, value: str) -> str | None:
        if field == "version":
            return _version(value)
        matches = {
            alias.value for alias in self._aliases[field]
            if value.casefold() in {phrase.casefold() for phrase in (alias.value, *alias.phrases)}
        }
        return next(iter(matches)) if len(matches) == 1 else None

    def classify(self, facts: Facts) -> Facts:
        issue_type = next(
            (symptom.issue_type for symptom in self._knowledge.symptoms if symptom.value == facts.symptom),
            None,
        )
        return facts.model_copy(update={"issue_type": issue_type})

    def match(self, facts: Facts) -> tuple[tuple[Playbook, ...], Blocker | None]:
        published = tuple(
            p for p in self._knowledge.playbooks
            if p.status == "published" and p.product == facts.product
        )
        if published and not any(facts.version in p.versions for p in published):
            return (), "unknown_version"
        matches = tuple(
            p for p in published
            if p.symptom == facts.symptom and facts.platform in p.platforms and facts.version in p.versions
        )
        if not matches:
            return (), "no_published_source"
        if len(matches) > 1:
            return matches, "source_conflict"
        return matches, None
