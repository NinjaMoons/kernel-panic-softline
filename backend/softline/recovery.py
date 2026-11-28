"""Conservative name recovery on the current read-only FTS5 snapshot."""

import re
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass

from .index import Catalog, _eligible, _records, _term_options, _words
from .name_keyboard import keyboard_spellings


_SKU_MARKER = re.compile(r"\b(?:sku|артикул\w*|part[- ]number|код\s+(?:товара|продукта))\b", re.IGNORECASE)
_SKU_SHAPE = re.compile(r"(?<!\w)(?=[a-z0-9_/.-]*\d)[a-z0-9]+(?:[-_/][a-z0-9]+)+\b", re.IGNORECASE)
_NAME_COLUMNS = ("title", "vendor", "aliases")
_MAX_PREFIX_ROWS = 96
_VERIFIED_BRANDS = {
    "винрар": "winrar",  # https://www.rarlab.com/
    "касперский": "kaspersky",  # https://www.kaspersky.ru/standard
}
_EDITION_ALIASES = {"стандарт": "standard"}


@dataclass(frozen=True)
class RecoveredOffers:
    query: str
    offers: list[dict]
    requires_name_confirmation: bool = False


def _one_edit(word: str, candidate: str) -> bool:
    """Check one insertion, deletion, substitution, or adjacent transposition."""
    if word == candidate or abs(len(word) - len(candidate)) > 1:
        return False
    if len(word) > len(candidate):
        word, candidate = candidate, word
    start = next((i for i, (a, b) in enumerate(zip(word, candidate)) if a != b), len(word))
    if len(word) != len(candidate):
        return word[start:] == candidate[start + 1:]
    return (
        word[start + 1:] == candidate[start + 1:]
        or word[start:start + 2] == candidate[start:start + 2][::-1]
        and word[start + 2:] == candidate[start + 2:]
    )


def _prefixes(word: str) -> tuple[str, ...]:
    # Longer names need a narrower prefix to stay within the vocabulary scan bound.
    width = 5 if len(word) >= 8 else 3
    swaps = [word[:i] + word[i + 1] + word[i] + word[i + 2:] for i in range(width)]
    return tuple(dict.fromkeys(option[:width] for option in (word, *swaps)))


def _in_columns(db: sqlite3.Connection, term: str, columns: tuple[str, ...]) -> bool:
    return any(row[0] in columns for row in db.execute(
        "SELECT col FROM recovery_vocab WHERE term = ?", (term,),
    ))


def _corrections(db: sqlite3.Connection, token: str, columns: tuple[str, ...]) -> tuple[str, ...]:
    forms = _term_options(token)
    # The existing transliteration uses i for й. Product names sometimes end in English y.
    if len(forms) > 1 and token.endswith("ий"):
        alternate = forms[1][:-2] + "y"
        if _in_columns(db, alternate, columns):
            return (alternate,)

    corrections = set()
    for word in forms:
        if not word.isalpha() or len(word) < 5:
            continue
        for prefix in _prefixes(word):
            # The virtual table can seek by term. Bound all rows, including non-name columns.
            rows = list(db.execute(
                "SELECT term, col FROM recovery_vocab WHERE term >= ? AND term < ? LIMIT ?",
                (prefix, prefix + "\U0010ffff", _MAX_PREFIX_ROWS + 1),
            ))
            if len(rows) > _MAX_PREFIX_ROWS:
                return ()
            corrections.update(term for term, col in rows
                               if col in columns and term.isalpha() and _one_edit(word, term))
            if len(corrections) > 4:
                return ()
    return tuple(sorted(corrections))


def title_has_name(row: dict, terms: list[str]) -> bool:
    title = _words(str(row.get("name") or ""))
    if title[:len(terms)] == terms:
        return True
    vendor = " " + " ".join(_words(str(row.get("vendor") or ""))) + " "
    # Many catalog titles print the supplier before the product name.
    return any(title[offset:offset + len(terms)] == terms
               and f" {' '.join(title[:offset])} " in vendor
               for offset in range(1, min(6, len(title) - len(terms)) + 1))


def recover_offers(catalog: Catalog, text: str, *, limit: int = 8, category_id: str | None = None,
                   diversify: bool = False, accepts: Callable[[dict], bool] | None = None,
                   explicit_sku: bool = False) -> RecoveredOffers | None:
    if explicit_sku or len(text) > 120 or _SKU_MARKER.search(text) or _SKU_SHAPE.search(text):
        return None
    terms = list(dict.fromkeys(_words(text)))
    if not 1 <= len(terms) <= 6 or any(len(term) > 24 for term in terms):
        return None
    if terms[0] in _VERIFIED_BRANDS:
        canonical = [_VERIFIED_BRANDS[terms[0]], *(_EDITION_ALIASES.get(term, term) for term in terms[1:])]
        query = " ".join(canonical)
        offers = catalog.search(
            query, limit=limit, category_id=category_id, diversify=diversify,
            accepts=lambda row: title_has_name(row, canonical) and (accepts is None or accepts(row)),
        )
        return RecoveredOffers(query, offers) if offers else None

    # A one-token query has no independent anchor. Require a vendor token in that case.
    columns = ("vendor",) if len(terms) == 1 else _NAME_COLUMNS
    limit = max(1, min(limit, 50))
    candidate_limit = min(160, max(40, limit * 12))
    category_sql = " AND o.category_id = ?" if category_id is not None else ""
    category_args = (category_id,) if category_id is not None else ()
    with catalog._connect() as db:
        source = catalog._manifest(db)
        if source["search_mode"] != "fts5" or db.execute("PRAGMA user_version").fetchone()[0] < 2:
            return None
        db.execute("CREATE VIRTUAL TABLE temp.recovery_vocab USING fts5vocab(main, offer_search, col)")
        missing = [i for i, term in enumerate(terms)
                   if not any(_in_columns(db, form, _NAME_COLUMNS) for form in _term_options(term))]
        # A keyboard substitution is deterministic, but the spelling must occur
        # as the start of a real catalog title, including for a one-word query.
        keyboard = set(keyboard_spellings(text, terms, missing))
        suggestions = {("title", spelling) for spelling in keyboard}
        if len(missing) == 1:
            unknown = missing[0]
            field = "vendor" if len(terms) == 1 else "title"
            originals = {form for i, term in enumerate(terms) if i != unknown for form in _term_options(term)}
            if terms[unknown].isalpha() and len(terms[unknown]) >= 5:
                suggestions.update(
                    (field, (*terms[:unknown], correction, *terms[unknown + 1:]))
                    for correction in _corrections(db, terms[unknown], columns) if correction not in originals
                )
        confirmed = None
        for field, fixed in sorted(suggestions):
            query = " ".join(fixed)
            rows = db.execute(
                "SELECT o.payload FROM offer_search JOIN offers o ON o.rowid = offer_search.rowid "
                "WHERE offer_search MATCH ?" + category_sql
                + " ORDER BY bm25(offer_search, 9, 4, 7, 2, 0.8, 3), o.offer_id LIMIT ?",
                (f'{field}: "{query}"', *category_args, candidate_limit),
            )
            candidates = _records(rows, source["revision"])
            if field == "title":
                candidates = [row for row in candidates if title_has_name(row, list(fixed))]
            if not candidates:
                continue
            if confirmed and confirmed.query != query:
                return None
            if not confirmed or not confirmed.offers:
                confirmed = RecoveredOffers(query, _eligible(candidates, limit, diversify, accepts), fixed in keyboard)
    return confirmed if confirmed and confirmed.offers else None
