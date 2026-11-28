"""Build and read an atomic offer snapshot without loading the catalog into memory."""

import json
import os
import re
import sqlite3
import tempfile
import unicodedata
import zlib
from collections.abc import Callable, Iterable, Mapping
from contextlib import closing
from html import unescape
from itertools import islice
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .recovery import RecoveredOffers


_WORDS = re.compile(r"[^\W_]+")
_HTML = re.compile(r"<[^>]*>")
# Only conversational framing is removable. Product features, editions and units are not.
_DISCOVERY_FILLER = frozenset((
    "я мы мне нам вы у вас для в во на по с и а что чтобы ли есть как пожалуйста "
    "ищу ищем нужен нужна нужны нужно хочу хотим найти подберите подскажите "
    "покажите порекомендуйте какой какая какие какое такой такая такое "
    "продукт продукты продукту программу программа программы решение решения приложение софт"
).split())
_NO_DISCOVERY = re.compile(r"\b(?:не|без|кроме|или|sku|артикул\w*|код|part number)\b|\d|\w[-_:/\.]\w", re.I)
_CASE_ENDING = re.compile(r"(?:иями|ого|его|ому|ему|ыми|ими|ами|ями|ая|яя|ую|юю|ый|ий|ой|ей|ое|ее|ые|ие|"
                         r"ых|их|ов|ев|ам|ям|ах|ях|ом|ем|ии|а|я|ы|и|у|ю|о|е)$")
_CYRILLIC = str.maketrans(dict(zip(
    "абвгдежзийклмнопрстуфхцчшщъыьэюя",
    ("a", "b", "v", "g", "d", "e", "zh", "z", "i", "i", "k", "l", "m", "n",
     "o", "p", "r", "s", "t", "u", "f", "kh", "ts", "ch", "sh", "shch",
     "", "y", "", "e", "yu", "ya"),
    strict=True,
)))
_SCHEMA = """
PRAGMA user_version = 2;
CREATE TABLE offers (
    offer_id TEXT NOT NULL UNIQUE,
    offer_key TEXT NOT NULL,
    vendor_key TEXT NOT NULL,
    name_key TEXT NOT NULL,
    category_id TEXT,
    group_id TEXT,
    payload TEXT NOT NULL
);
CREATE TABLE manifest (revision TEXT NOT NULL, count INTEGER NOT NULL, search_mode TEXT NOT NULL);
"""
_INDEXES = """
CREATE INDEX offers_id_key ON offers(offer_key);
CREATE INDEX offers_vendor_key ON offers(vendor_key);
CREATE INDEX offers_name_key ON offers(name_key);
CREATE INDEX offers_group ON offers(group_id);
CREATE INDEX offers_category ON offers(category_id);
"""


def _words(value: str) -> list[str]:
    return _WORDS.findall(unicodedata.normalize("NFKC", value).casefold().replace("ё", "е"))


def _key(value: str) -> str:
    return "".join(_words(value))


def _name_key(value: str) -> str:
    return " ".join(_words(value))


def _field(row: Mapping, key: str) -> str:
    return str(row.get(key) or "")


def _search_fields(row: Mapping) -> tuple[str, ...]:
    attrs = row.get("attrs") or {}
    facts = " ".join(str(value) for value in attrs.values() if value is not None)
    title = _field(row, "name")
    vendor = _field(row, "vendor")
    code = _field(row, "vendor_code")
    taxonomy = _field(row, "category") + " " + _field(row, "category_path")
    description = _HTML.sub(" ", unescape(_field(row, "description")))
    terms = [_words(value) for value in (title, vendor, code, taxonomy + " " + facts, description)]
    aliases = [alias for word in (*terms[0], *terms[1], *terms[2])
               if (alias := word.translate(_CYRILLIC)) and alias != word]
    return tuple(" ".join(words) for words in (*terms, aliases))


def _create_search(db: sqlite3.Connection) -> str:
    try:
        db.execute(
            "CREATE VIRTUAL TABLE offer_search USING fts5("
            "title, vendor, code, facts, description, aliases, content='')"
        )
    except sqlite3.OperationalError as error:
        if "no such module: fts5" not in str(error):
            raise
        db.execute("CREATE TABLE offer_search (search_text TEXT NOT NULL)")
        return "sqlite-like"
    return "fts5"


def _offer_payload(row: Mapping, compact: bool) -> str | bytes:
    payload = json.dumps(row, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    if compact:
        raw = payload.encode("utf-8")
        compressed = zlib.compress(raw, level=1)
        if len(compressed) < len(raw):
            return compressed
    return payload


def _decode_offer_payload(payload: str | bytes) -> dict:
    """Decode either a legacy JSON row or a compact snapshot row."""
    return json.loads(zlib.decompress(payload) if isinstance(payload, bytes) else payload)


def _write_snapshot(db: sqlite3.Connection, offers: Iterable[Mapping], revision: str, compact: bool) -> dict:
    db.executescript(_SCHEMA)
    if compact:
        db.execute("PRAGMA user_version = 3")
    db.execute("PRAGMA cache_size = -16384")
    mode = _create_search(db)
    count = 0
    for row in offers:
        offer_id = _field(row, "offer_id").strip()
        if not offer_id:
            raise ValueError("Catalog offer is missing an ID")
        payload = dict(row, offer_id=offer_id)
        record = db.execute(
            "INSERT INTO offers(offer_id, offer_key, vendor_key, name_key, category_id, group_id, payload) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (offer_id, _key(offer_id), _key(_field(row, "vendor_code")),
             _name_key(_field(row, "name")),
             _field(row, "category_id") or None, _field(row, "group_id") or None,
             _offer_payload(payload, compact)),
        )
        fields = _search_fields(row)
        if mode == "fts5":
            db.execute(
                "INSERT INTO offer_search(rowid, title, vendor, code, facts, description, aliases) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (record.lastrowid, *fields),
            )
        else:
            db.execute("INSERT INTO offer_search(rowid, search_text) VALUES (?, ?)",
                       (record.lastrowid, " ".join(fields)))
        count += 1
    if count == 0:
        raise ValueError("Catalog contains no offers")
    db.executescript(_INDEXES)
    db.execute("INSERT INTO manifest VALUES (?, ?, ?)", (revision, count, mode))
    db.commit()
    if db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
        raise ValueError("Catalog index failed SQLite validation")
    return {"revision": revision, "count": count, "search_mode": mode}


def build_index(path: Path | str, offers: Iterable[Mapping], *, revision: str, compact: bool = False) -> dict:
    """Publish a complete index on success; a bad stream leaves the previous version usable."""
    if not revision.strip():
        raise ValueError("Catalog source revision is required")
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    os.close(fd)
    pending = Path(name)
    try:
        with closing(sqlite3.connect(pending)) as db:
            result = _write_snapshot(db, offers, revision, compact)
        os.replace(pending, path)
        return result
    finally:
        pending.unlink(missing_ok=True)


def _term_options(word: str) -> tuple[str, ...]:
    alias = word.translate(_CYRILLIC)
    return (word, alias) if alias and alias != word else (word,)


def _discovery_word(word: str) -> str:
    """A conservative shared Russian case stem, also checked against actual row words."""
    if len(word) < 5 or not re.fullmatch("[а-я]+", word):
        return word
    stem = _CASE_ENDING.sub("", word)
    return stem if len(stem) >= 4 else word


def _discovery_terms(text: str) -> list[str]:
    if _NO_DISCOVERY.search(text):
        return []
    words = list(dict.fromkeys(_words(text)))
    terms = list(dict.fromkeys(_discovery_word(word) for word in words if word not in _DISCOVERY_FILLER))
    # One popular word is too little evidence for relaxing an unsuccessful lookup.
    return terms if 2 <= len(terms) <= 12 and words != terms else []


def _match(terms: list[str], *, prefix: bool) -> str:
    clauses = []
    for word in terms:
        options = [f'"{term}"' + ("*" if prefix and len(term) >= 4 else "")
                   for term in _term_options(word)]
        clauses.append("(" + " OR ".join(options) + ")")
    return " AND ".join(clauses)


def _records(rows: Iterable[sqlite3.Row], revision: str) -> list[dict]:
    return [dict(_decode_offer_payload(row[0]), source_revision=revision) for row in rows]


def _group_candidates(rows: Iterable[dict], limit: int) -> list[dict]:
    result = []
    seen = set()
    for row in rows:
        if row.get("group_id"):
            key = ("group", row["group_id"])
        else:
            key = ("title", _name_key(_field(row, "name")) or row["offer_id"])
        if key not in seen:
            seen.add(key)
            result.append(row)
            if len(result) >= limit:
                break
    return result


def _eligible(rows: list[dict], limit: int, diversify: bool,
              accepts: Callable[[dict], bool] | None) -> list[dict]:
    candidates = filter(accepts, rows) if accepts is not None else rows
    return _group_candidates(candidates, limit) if diversify else list(islice(candidates, limit))


class Catalog:
    def __init__(self, path: Path | str):
        self.path = Path(path).resolve()

    def _connect(self):
        db = sqlite3.connect(self.path.as_uri() + "?mode=ro", uri=True)
        db.row_factory = sqlite3.Row
        return closing(db)

    @staticmethod
    def _manifest(db: sqlite3.Connection) -> dict:
        return dict(db.execute("SELECT revision, count, search_mode FROM manifest").fetchone())

    def manifest(self) -> dict:
        with self._connect() as db:
            return self._manifest(db)

    def get(self, offer_id: str) -> dict | None:
        with self._connect() as db:
            source = self._manifest(db)
            result = _records(db.execute("SELECT payload FROM offers WHERE offer_id = ?", (offer_id,)),
                              source["revision"])
        return result[0] if result else None

    def get_many(self, offer_ids: list[str] | tuple[str, ...]) -> list[dict | None]:
        """Resolve a bounded shortlist in its original order, retaining missing positions."""
        if not isinstance(offer_ids, (tuple, list)) or len(offer_ids) > 50 or not all(
            isinstance(identifier, str) for identifier in offer_ids
        ):
            raise ValueError("Expected at most 50 catalog identifiers")
        if not offer_ids:
            return []
        identifiers = tuple(dict.fromkeys(offer_ids))
        slots = ",".join("?" for _ in identifiers)
        with self._connect() as db:
            db.execute("BEGIN")
            revision = self._manifest(db)["revision"]
            payloads = dict(db.execute(f"SELECT offer_id, payload FROM offers WHERE offer_id IN ({slots})", identifiers))
        return [dict(_decode_offer_payload(payloads[ref]), source_revision=revision) if ref in payloads else None
                for ref in offer_ids]

    def exact_identifier(self, identifier: str, namespace: str | None = None, *,
                         literal_limit: int | None = None) -> tuple[str, list[dict]]:
        """Read a whole-snapshot key without falling back to names, categories or FTS.

        Two indexed matches suffice to prove a collision. Callers must compare the
        raw identifier too: normalized keys discard punctuation. With literal_limit,
        punctuation-preserving matches are filtered before truncation in the same snapshot.
        """
        clauses = {"offer_id": "offer_key = ?", "vendor_code": "vendor_key = ?",
                   None: "(offer_key = ? OR vendor_key = ?)"}
        key = _key(identifier)
        if namespace not in clauses or not key:
            raise ValueError("Invalid identifier or namespace")
        if literal_limit is not None and (type(literal_limit) is not int or not 1 <= literal_limit <= 32):
            raise ValueError("Invalid literal match limit")
        with self._connect() as db:
            db.execute("BEGIN")
            revision = self._manifest(db)["revision"]
            statement = "SELECT payload FROM offers WHERE " + clauses[namespace]
            params = (key, key) if namespace is None else (key,)
            if literal_limit is None:
                return revision, _records(db.execute(statement + " LIMIT 2", params), revision)
            fields = (namespace,) if namespace else ("offer_id", "vendor_code")
            literal = identifier.strip().casefold()
            matches = []
            for (payload,) in db.execute(statement + " ORDER BY rowid", params):
                row = _decode_offer_payload(payload)
                if any(_field(row, field).strip().casefold() == literal for field in fields):
                    matches.append(dict(row, source_revision=revision))
                    if len(matches) == literal_limit:
                        break
            return revision, matches

    def variants(self, offer_id: str, *, limit: int = 8) -> list[dict]:
        """List only offers that share the explicitly supplied source group."""
        with self._connect() as db:
            source = self._manifest(db)
            rows = db.execute(
                "SELECT related.payload FROM offers seed JOIN offers related ON related.group_id = seed.group_id "
                "WHERE seed.offer_id = ? ORDER BY related.offer_id != ?, related.offer_id LIMIT ?",
                (offer_id, offer_id, max(1, min(limit, 50))),
            )
            return _records(rows, source["revision"])

    def recover(self, text: str, *, limit: int = 8, category_id: str | None = None,
                diversify: bool = False, accepts: Callable[[dict], bool] | None = None,
                explicit_sku: bool = False) -> "RecoveredOffers | None":
        """Try one confirmed spelling correction after an empty named lookup."""
        from .recovery import recover_offers

        return recover_offers(self, text, limit=limit, category_id=category_id, diversify=diversify,
                              accepts=accepts, explicit_sku=explicit_sku)

    def search(self, text: str, *, limit: int = 8, category_id: str | None = None,
               diversify: bool = False, accepts: Callable[[dict], bool] | None = None) -> list[dict]:
        """Apply an optional eligibility check within a bounded rank window, before grouping."""
        terms = list(dict.fromkeys(_words(text[:400])))[:12]
        if not terms:
            return []
        key = _key(text.strip()[:400])
        limit = max(1, min(limit, 50))
        candidate_limit = min(200, max(40, limit * 16)) if diversify or accepts is not None else limit
        direct_limit = candidate_limit if accepts is not None else limit
        filter_sql = " AND o.category_id = ?" if category_id is not None else ""
        category_args = (category_id,) if category_id is not None else ()
        with self._connect() as db:
            source = self._manifest(db)
            rows = db.execute(
                "SELECT o.payload FROM offers o WHERE (o.offer_key = ? OR o.vendor_key = ?)"
                + filter_sql + " ORDER BY o.offer_id != ?, o.offer_key != ?, o.offer_id LIMIT ?",
                (key, key, *category_args, text.strip(), key, direct_limit),
            )
            direct = _records(rows, source["revision"])
            if direct:
                return _eligible(direct, limit, False, accepts)
            if db.execute("PRAGMA user_version").fetchone()[0] >= 2:
                names = _records(db.execute(
                    "SELECT o.payload FROM offers o WHERE o.name_key = ?" + filter_sql
                    + " ORDER BY o.offer_id LIMIT ?",
                    (_name_key(text[:400]), *category_args, candidate_limit),
                ), source["revision"])
                if names:
                    return _eligible(names, limit, diversify, accepts)
            def lexical(query_terms, *, prefix, window):
                if source["search_mode"] == "sqlite-like":
                    groups = [_term_options(term) for term in query_terms]
                    where = " AND ".join(
                        "(" + " OR ".join("s.search_text LIKE ?" for _ in group) + ")" for group in groups)
                    patterns = (f"%{option}%" for group in groups for option in group)
                    rows = db.execute(
                        "SELECT o.payload FROM offer_search s JOIN offers o ON o.rowid = s.rowid WHERE " + where
                        + filter_sql + " ORDER BY o.offer_id LIMIT ?", (*patterns, *category_args, window))
                else:
                    rows = db.execute("SELECT o.payload FROM offer_search JOIN offers o ON o.rowid = offer_search.rowid "
                                      "WHERE offer_search MATCH ?" + filter_sql
                                      + " ORDER BY bm25(offer_search, 9, 4, 7, 2, 0.8, 3), o.offer_id LIMIT ?",
                                      (_match(query_terms, prefix=prefix), *category_args, window))
                return _records(rows, source["revision"])

            result = lexical(terms, prefix=False, window=candidate_limit)
            if not result and source["search_mode"] == "fts5" and any(len(term) >= 4 for term in terms):
                result = lexical(terms, prefix=True, window=candidate_limit)
            if result:
                return _eligible(result, limit, diversify, accepts)

            concepts = _discovery_terms(text[:400])
            if not concepts:
                return []
            candidates = lexical(concepts, prefix=True, window=max(40, candidate_limit))
            # SQL prefix matching only proposes candidates. Bind every term to a
            # whole catalog word after the same normalization to reject prefix collisions.
            wanted = set(concepts)
            matched = (row for row in candidates if wanted.issubset(
                _discovery_word(word) for field in _search_fields(row) for word in field.split()))
            return _eligible(matched, limit, diversify, accepts)
