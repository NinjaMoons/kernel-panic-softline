"""Extract draft catalog facts from retained session events after a completed turn."""

from collections import defaultdict
import json
import re

from .enrichment_contract import content_digest
from .enrichment_sources import _store_url


_TOKEN = re.compile(r"[a-zа-я0-9]{3,}", re.IGNORECASE)
_SCHEMA = """
CREATE TABLE IF NOT EXISTS softline_memory_clusters (
    cluster_id TEXT PRIMARY KEY,
    product_id TEXT,
    questions TEXT NOT NULL,
    lexical TEXT NOT NULL,
    ngram TEXT NOT NULL
)
"""


def tokens(text: str) -> set[str]:
    return set(_TOKEN.findall((text or "").casefold().replace("ё", "е")))


def jaccard(left: set[str], right: set[str]) -> float:
    if not left or not right:
        return 0.0
    return len(left & right) / len(left | right)


def rrf(rank_lists, k: int = 60) -> list:
    scores: dict = defaultdict(float)
    for ranks in rank_lists:
        for index, item in enumerate(ranks, start=1):
            scores[item] += 1.0 / (k + index)
    return [item for item, _score in sorted(scores.items(), key=lambda pair: (-pair[1], str(pair[0])))]


def anchor_questions(offer_id: str, field: str, value) -> list[dict]:
    shown = str(value or "").strip()
    code = str(offer_id or "").strip()
    name = str(field or "").strip()
    if not code or not name or not shown:
        return []
    return [
        {
            "question": f"Какое значение поля «{name}» у артикула {code}?",
            "answer": shown, "offer_id": code, "field": name,
        },
        {
            "question": f"Что указано в «{name}» для {code}?",
            "answer": shown, "offer_id": code, "field": name,
        },
    ]


def _ngrams(text: str) -> set[str]:
    folded = (text or "").casefold().replace("ё", "е")
    return {folded[index:index + 3] for index in range(max(len(folded) - 2, 0))}


# A shared draft is a lookup of one public attribute, never a fit/purchase decision.
_FIELDS = {
    "/version": ("Версия", r"верси(?:я|ю|и|ей)|релиз(?:а)?|version|release"),
    "/attrs/Операционная система": ("Операционная система", r"операционн[а-я]* систем[а-я]*|ос|os|operating systems?"),
    "/attrs/Срок действия": ("Срок действия", r"срок(?:а)?(?: действия)?|период(?:а)?|как долго|duration|"
                             r"сколько (?:времени )?(?:действует|длится) (?:лицензия|подписка)"),
    "/attrs/К-во пользователей": ("Количество пользователей", r"пользовател(?:ь|ей|я)|users?|seats?"),
    "/attrs/К-во устройств": ("Количество устройств", r"устройств(?:о|а)?|компьютер(?:а|ов)?|devices?|computers?"),
    "/attrs/Тип лицензии": ("Тип лицензии", r"(?:тип|вид|модель) лицензи[а-я]*|licen[cs]e type"),
}
_FIELD_PATTERNS = {key: re.compile(rf"\b(?:{phrase})\b") for key, (_, phrase) in _FIELDS.items()}
_QUESTION_WORDS = re.compile(
    r"(?:како[йяеиюмх]|какая|какие|каков[аоы]?|чему|равн[аояы]|что|сколько|подскажите|скажите|уточните|"
    r"покажите|назовите|указан[аоы]?|приведен[аоы]?|записан[аоы]?|относится|установлен[аоы]?|"
    r"действует|действительн[аоы]?|длится|составляет|поддерживает|поддерживаются|поддерживаем[а-я]*|"
    r"рассчитан[аоы]?|предусмотрен[аоы]?|охватывает|допускает|разрешен[аоы]?|включает|распространяется|"
    r"хочу|нужно|узнать|посмотреть|пожалуйста|здравствуйте|добрый|день|список|перечень|номер|"
    r"значение|пол[ея]|карточк[а-я]*|каталог[а-я]*|данны[ме]|позици[а-я]*|продукт[а-я]*|лицензи[а-я]*|"
    r"артикул[а-я]*|товар[а-я]*|данно[йгеоя]*|это[йгому]*|софт|программ[а-я]*|"
    r"у|по|для|на|в|к|с|из|под|sku|код[уае]?|what|which|is|are|the|of|for|does|it|support|supported|"
    r"catalog|item|this|product|please|show|me|tell|number|license|how|many|by|in|listed|article)"
)
_PUBLIC_VALUES = {
    "/version": re.compile(r"(?:v|version |версия |windows )?[0-9]{1,4}(?:[._+-][0-9]{1,5}){0,4}(?: (?:pro|home|enterprise|lts|sp[1-9]|x64|x86))?", re.I),
    "/attrs/Операционная система": re.compile(
        r"(?:windows|linux|macos|mac os|android|ios|unix|astra|ubuntu|debian|red hat|suse|"
        r"pro|professional|server|home|enterprise|only|только|x64|x86|lts|[0-9.]+|[ /,;()–-])+", re.I),
    "/attrs/Срок действия": re.compile(r"(?:[1-9][0-9]{0,2} (?:мес\.?|месяц(?:а|ев)?|год(?:а|ов)?|лет|months?|years?)|бессрочн(?:ая лицензия|о)|perpetual)", re.I),
    "/attrs/Тип лицензии": re.compile(r"(?:полная версия|новая лицензия|продление|обновление|подписка|бессрочная лицензия|subscription|renewal|perpetual|upgrade)", re.I),
}
_COUNT_VALUE = re.compile(r"(?:(?:от |до )?[1-9][0-9]{0,5}(?:\s*(?:до|[-–—])\s*[1-9][0-9]{0,5})?)(?: (?:устройств[ао]?|пользовател(?:я|ей|ь)|seats?|devices?))?", re.I)


def catalog_question_field(message, offer_id):
    """Classify one unqualified, explicitly identified catalog fact. Ignore unknown wording."""
    if (not isinstance(message, str) or len(message) > 400 or not isinstance(offer_id, str)
            or not re.fullmatch(r"[a-zA-Z0-9_.:-]{1,128}", offer_id)):
        return None
    folded = message.casefold().replace("ё", "е")
    # A literal, complete SKU must occur once. Extra identifiers/edition names stay
    # in the remainder and fail the wording grammar.
    sku = re.compile(rf"(?<![\w.-]){re.escape(offer_id.casefold())}(?![\w-]|\.[\w])")
    if len(list(sku.finditer(folded))) != 1:
        return None
    return _unqualified_field(sku.sub(" ", folded))


def selected_question_field(message):
    """Recognize a single unqualified field; the caller must independently bind the selected offer."""
    if not isinstance(message, str) or len(message) > 400:
        return None
    wording = message.casefold().replace("ё", "е")
    wording = re.sub(r"\b(?:выбранн[а-я]+|этот|эту|этой|эта|этом)\s+"
                     r"(?:позици[а-я]+|карточк[а-я]+|товар[а-я]*|программ[а-я]+|редакци[а-я]+)\b", " ", wording)
    return _unqualified_field(wording)


def _unqualified_field(wording):
    fields = [key for key, pattern in _FIELD_PATTERNS.items() if pattern.search(wording)]
    if len(fields) != 1 or re.search(r"[?!].*\w|[^a-zа-я\s?!.,:«»\"—–-]", wording):
        return None
    field = fields[0]
    words = re.findall(r"[a-zа-я]+", _FIELD_PATTERNS[field].sub(" ", wording))
    return field if all(_QUESTION_WORDS.fullmatch(word) for word in words) else None


def _schema(db):
    db.execute(_SCHEMA)
    if "candidate" not in {row[1] for row in db.execute("PRAGMA table_info(softline_memory_clusters)")}:
        db.execute("ALTER TABLE softline_memory_clusters ADD COLUMN candidate TEXT")
    db.execute("""
        CREATE TABLE IF NOT EXISTS softline_memory_cluster_sources(
            owner_hash TEXT NOT NULL, session_id TEXT NOT NULL, cluster_id TEXT NOT NULL,
            event_ids TEXT NOT NULL DEFAULT '[]', PRIMARY KEY(owner_hash,session_id,cluster_id))
    """)
    if "event_ids" not in {row[1] for row in db.execute("PRAGMA table_info(softline_memory_cluster_sources)")}:
        db.execute("ALTER TABLE softline_memory_cluster_sources ADD COLUMN event_ids TEXT NOT NULL DEFAULT '[]'")
    db.execute("CREATE INDEX IF NOT EXISTS softline_memory_source_cluster ON softline_memory_cluster_sources(cluster_id)")


def upgrade_existing_clusters(db):
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='softline_memory_clusters'").fetchone():
        _schema(db)


def _source_candidate(payload):
    from .journal import _redact

    if (payload.get("path"), payload.get("status"), payload.get("outcome")) != ("C", "answered", "answered"):
        return None
    if (payload.get("telemetry") or {}).get("mode") in {"reviewed_memory", "question_hint", "reviewed_knowledge"}:
        return None
    sources = payload.get("sources") or []
    if not sources or any(not isinstance(s, dict) for s in sources):
        return None
    sku = sources[0].get("offer_id")
    if any(s.get("offer_id") != sku for s in sources) or any(s != sku for s in (payload.get("offer_ids") or [])):
        return None
    field = catalog_question_field(payload.get("question"), sku)
    matching = [s for s in sources if s.get("locator") == field]
    if not field or len(matching) != 1:
        return None
    source = matching[0]
    revision, value, url = source.get("revision"), source.get("value"), source.get("url")
    if (not isinstance(revision, str) or not re.fullmatch(r"[\w.:-]{1,128}", revision, re.ASCII)
            or any(s.get("revision") != revision or s.get("url") != url for s in sources)
            or not _store_url(url) or not isinstance(value, str) or not 0 < len(value) <= 120
            or _redact(value, 121) != value or source.get("content_sha256") != content_digest(value)):
        return None
    grammar = _PUBLIC_VALUES.get(field, _COUNT_VALUE)
    if not grammar.fullmatch(value):
        return None
    if (field.endswith("устройств") and re.search(r"пользовател|seat", value, re.I)
            or field.endswith("пользователей") and re.search(r"устройств|device", value, re.I)):
        return None
    return {k: source[k] for k in ("offer_id", "locator", "value", "revision", "url", "content_sha256")}


def _templates(sku, field):
    label = _FIELDS[field][0] if field else "Сведения о продукте"
    return [f"Какое значение поля «{label}» у артикула {sku}?", f"Что указано в поле «{label}» для {sku}?"]


def _retain_cluster(db, cluster_id, sku, field, source):
    questions = _templates(sku, field)
    text = " ".join(questions)
    db.execute("""
        INSERT OR IGNORE INTO softline_memory_clusters(cluster_id,product_id,questions,lexical,ngram,candidate)
        VALUES (?,?,?,?,?,?)
    """, (cluster_id, sku, json.dumps(questions, ensure_ascii=False), " ".join(sorted(tokens(text))),
          " ".join(sorted(_ngrams(text))), json.dumps(source, ensure_ascii=False) if source else
          ('{"demo":true}' if cluster_id.startswith("demo:") else None)))


def harvest_turns(db, events, *, owner_hash=None, session_id=None) -> int:
    """Retain public-field drafts and private links to the retained examples. No chat text is copied."""
    _schema(db)
    scoped = bool(owner_hash and session_id)
    if not scoped and db.execute("SELECT 1 FROM sqlite_master WHERE name='softline_journal'").fetchone():
        return 0
    groups = {}
    for row in events:
        payload = row["payload"]
        payload = payload if isinstance(payload, dict) else json.loads(payload)
        if not isinstance(payload, dict) or not isinstance(payload.get("question"), str):
            continue
        if (payload.get("telemetry") or {}).get("mode") == "reviewed_memory":
            continue
        source = _source_candidate(payload) if scoped else None
        if source:
            sku, field = source["offer_id"], source["locator"]
            identity = [sku, field, source["revision"], source["content_sha256"], source["url"]]
            cluster_id = content_digest(json.dumps(identity, ensure_ascii=False, separators=(",", ":")))
        else:
            ids = payload.get("offer_ids") or []
            if len(ids) != 1 or not isinstance(ids[0], str) or not re.fullmatch(r"[a-zA-Z0-9_.:-]{1,128}", ids[0]):
                continue
            sku = ids[0]
            field = catalog_question_field(payload["question"], sku)
            if scoped and not field:
                continue
            if not scoped:
                field = next((k for k, p in _FIELD_PATTERNS.items() if p.search(payload["question"].casefold())), None)
            identity = [owner_hash, session_id, sku, field]
            cluster_id = ("session:" if scoped else "demo:") + content_digest(json.dumps(identity, ensure_ascii=False))
        if cluster_id not in groups:
            _retain_cluster(db, cluster_id, sku, field, source)
            groups[cluster_id] = set()
        if scoped:
            groups[cluster_id].add(row["event_id"])
    if scoped:
        # Replace this owner's bounded snapshot, preserving all other owners' links.
        db.execute("DELETE FROM softline_memory_cluster_sources WHERE owner_hash=? AND session_id=? AND event_ids<>'[]'",
                   (owner_hash, session_id))
        db.executemany("""
            INSERT INTO softline_memory_cluster_sources(owner_hash,session_id,cluster_id,event_ids)
            VALUES (?,?,?,?)
        """, [(owner_hash, session_id, cluster_id, json.dumps(sorted(event_ids))) for cluster_id, event_ids in groups.items()])
        drop_orphaned_clusters(db)
    return len(groups)


def drop_orphaned_clusters(db) -> int:
    """Erase derived facts when their last journal provenance is gone."""
    columns = {row[1] for row in db.execute("PRAGMA table_info(softline_memory_cluster_sources)")}
    if not columns:
        return 0
    # Legacy provenance linked a session only; new provenance links exact events.
    retained = "AND (s.event_ids='[]' OR j.event_id IN (SELECT value FROM json_each(s.event_ids)))" if "event_ids" in columns else ""
    db.execute(f"""
        DELETE FROM softline_memory_cluster_sources AS s
        WHERE NOT EXISTS (SELECT 1 FROM softline_journal j
                          WHERE j.owner_hash=s.owner_hash AND j.session_id=s.session_id {retained})
    """)
    return db.execute("""
        DELETE FROM softline_memory_clusters AS c WHERE (cluster_id LIKE 'session:%' OR length(cluster_id)=64)
          AND NOT EXISTS (SELECT 1 FROM softline_memory_cluster_sources s WHERE s.cluster_id=c.cluster_id)
    """).rowcount


_RETAINED_ORIGINS = """
    FROM softline_memory_clusters c JOIN softline_memory_cluster_sources s USING(cluster_id)
    JOIN softline_session_memory m ON m.owner_hash=s.owner_hash AND m.session_id=s.session_id AND m.state='done'
    JOIN json_each(s.event_ids) e JOIN softline_journal j ON j.event_id=e.value
      AND j.owner_hash=s.owner_hash AND j.session_id=s.session_id
    WHERE json_extract(c.candidate,'$.offer_id') IS NOT NULL AND (? IS NULL OR j.created_at>=?)
"""


def _candidates_available(db):
    return ("candidate" in {row[1] for row in db.execute("PRAGMA table_info(softline_memory_clusters)")}
            and db.execute("SELECT 1 FROM sqlite_master WHERE name='softline_session_memory'").fetchone() is not None)


def retained_source(db, cluster_id, cutoff):
    """The buyer needs one retained exact origin. Frequency, trend and conflicts belong to review."""
    if not isinstance(cluster_id, str) or not re.fullmatch(r"[0-9a-f]{64}", cluster_id) or not _candidates_available(db):
        return None
    row = db.execute("SELECT c.candidate " + _RETAINED_ORIGINS + " AND c.cluster_id=? LIMIT 1",
                     (cutoff, cutoff, cluster_id)).fetchone()
    return json.loads(row[0]) if row else None


def list_draft_candidates(db, *, limit=50, cluster_id=None, cutoff=None, exclude=()):
    """Manager-only candidates with exact retained origins. No effect on customer retrieval."""
    if type(limit) is not int or not 1 <= limit <= 200:
        raise ValueError("Candidate page size must be between 1 and 200")
    if cluster_id is not None and (not isinstance(cluster_id, str) or not re.fullmatch(r"[0-9a-f]{64}", cluster_id)):
        return []
    if not _candidates_available(db):
        return []
    rows = db.execute(f"""
        WITH retained AS (
          SELECT c.cluster_id, c.candidate, c.questions, COUNT(*) AS frequency, COUNT(DISTINCT s.rowid) AS sessions,
                 MIN(j.created_at) AS first_seen, MAX(j.created_at) AS last_seen,
                 MIN(j.event_id) AS origin, SUM(julianday(j.created_at) >= julianday('now','-7 days')) AS recent,
                 SUM(julianday(j.created_at) BETWEEN julianday('now','-14 days') AND julianday('now','-7 days')) AS previous
          {_RETAINED_ORIGINS}
          GROUP BY c.cluster_id
        )
        SELECT r.*, EXISTS (
            SELECT 1 FROM retained other WHERE other.cluster_id<>r.cluster_id
              AND json_extract(other.candidate,'$.offer_id')=json_extract(r.candidate,'$.offer_id')
              AND json_extract(other.candidate,'$.locator')=json_extract(r.candidate,'$.locator')
              AND json_extract(other.candidate,'$.revision')=json_extract(r.candidate,'$.revision')
        ) AS conflict FROM retained r WHERE (? IS NULL OR cluster_id=?)
          AND r.cluster_id NOT IN (SELECT value FROM json_each(?))
        ORDER BY frequency DESC, last_seen DESC, cluster_id LIMIT ?
    """, (cutoff, cutoff, cluster_id, cluster_id, json.dumps(exclude), limit))
    result = []
    for row in rows:
        source = json.loads(row["candidate"])
        result.append({
            "cluster_id": row["cluster_id"], "intent": "catalog_field", "topic": source["locator"],
            "question": json.loads(row["questions"])[0], "candidate_answer": source["value"], "source": source,
            "frequency": row["frequency"], "session_count": row["sessions"], "first_seen": row["first_seen"],
            "last_seen": row["last_seen"], "trend": {"last_7_days": row["recent"], "previous_7_days": row["previous"]},
            "origin_event_id": row["origin"], "scope": "catalog_offer", "missing_facts": [],
            "conflicts": ["conflicting_source"] if row["conflict"] else [],
        })
    return result


def search_clusters(db, query: str, limit: int = 3) -> list[dict]:
    if limit <= 0 or "candidate" not in {row[1] for row in db.execute("PRAGMA table_info(softline_memory_clusters)")}:
        return []
    rows = db.execute("""
        SELECT cluster_id, product_id, questions, lexical, ngram FROM softline_memory_clusters
        WHERE json_extract(candidate,'$.demo')=1
    """).fetchall()
    query_tokens = tokens(query)
    query_ngrams = _ngrams(query)
    lexical = []
    ngram = []
    by_id = {}
    for row in rows:
        by_id[row["cluster_id"]] = row
        lexical.append((jaccard(query_tokens, set(str(row["lexical"]).split())), row["cluster_id"]))
        stored = set(str(row["ngram"]).split())
        ngram.append((jaccard(query_ngrams, stored), row["cluster_id"]))
    lexical_rank = [item for score, item in sorted(lexical, key=lambda pair: (-pair[0], pair[1])) if score > 0]
    ngram_rank = [item for score, item in sorted(ngram, key=lambda pair: (-pair[0], pair[1])) if score > 0]
    found = []
    for cluster_id in rrf([lexical_rank, ngram_rank]):
        row = by_id[cluster_id]
        found.append({
            "cluster_id": row["cluster_id"],
            "product_id": row["product_id"],
            "questions": json.loads(row["questions"]),
        })
        if len(found) >= limit:
            break
    return found
