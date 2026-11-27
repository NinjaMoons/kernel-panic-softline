"""Offline clusters for Softline session memory.

Question templates, duplicate merging and cluster writes run after the
assistant has answered. The live turn does not wait for this pass.
Lexical rank and a character n-gram stand in for a vector; both feed RRF.
"""

from collections import defaultdict
import json
import re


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


class DSU:
    def __init__(self):
        self.parent: dict[int, int] = {}

    def find(self, item: int) -> int:
        self.parent.setdefault(item, item)
        while self.parent[item] != item:
            self.parent[item] = self.parent[self.parent[item]]
            item = self.parent[item]
        return item

    def union(self, left: int, right: int) -> None:
        root_left, root_right = self.find(left), self.find(right)
        if root_left != root_right:
            self.parent[root_right] = root_left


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


def _product(payload: dict) -> str | None:
    ids = payload.get("offer_ids")
    if isinstance(ids, list):
        chosen = [item for item in ids if isinstance(item, str) and item.strip()]
        if len(chosen) == 1:
            return chosen[0].strip()
    return None


def harvest_turns(db, events, *, owner_hash=None, session_id=None) -> int:
    """Cluster questions that name the same product. The caller owns the transaction."""
    db.execute(_SCHEMA)
    facts = []
    for row in events:
        raw = row["payload"]
        payload = raw if isinstance(raw, dict) else json.loads(raw)
        question = payload.get("question")
        if not isinstance(question, str) or not question.strip():
            continue
        bag = tokens(question)
        if not bag:
            continue
        facts.append((question.strip(), _product(payload), bag))
    if not facts:
        return 0
    groups = DSU()
    for index in range(len(facts)):
        groups.find(index)
    for left in range(len(facts)):
        for right in range(left + 1, len(facts)):
            product = facts[left][1]
            if product and product == facts[right][1] and jaccard(facts[left][2], facts[right][2]) >= 0.34:
                groups.union(left, right)
    written = 0
    buckets: dict[int, list] = defaultdict(list)
    for index, fact in enumerate(facts):
        buckets[groups.find(index)].append(fact)
    for members in buckets.values():
        product = next((item[1] for item in members if item[1]), None)
        questions = list(dict.fromkeys(item[0] for item in members))
        lexical = " ".join(sorted(set().union(*(item[2] for item in members))))
        if owner_hash and session_id:
            cluster_id = f"session:{owner_hash[:16]}:{session_id}:{product or 'topic'}:{lexical[:40]}"
        else:
            cluster_id = f"{product or 'topic'}:{lexical[:80]}"
        db.execute("""
            INSERT INTO softline_memory_clusters
                (cluster_id, product_id, questions, lexical, ngram)
            VALUES (?,?,?,?,?)
            ON CONFLICT(cluster_id) DO UPDATE SET
                questions=excluded.questions,
                lexical=excluded.lexical,
                ngram=excluded.ngram
        """, (
            cluster_id, product, json.dumps(questions, ensure_ascii=False),
            lexical, " ".join(sorted(_ngrams(" ".join(questions)))),
        ))
        if owner_hash and session_id:
            db.execute("""
                CREATE TABLE IF NOT EXISTS softline_memory_cluster_sources (
                    owner_hash TEXT NOT NULL,
                    session_id TEXT NOT NULL,
                    cluster_id TEXT NOT NULL,
                    PRIMARY KEY (owner_hash, session_id, cluster_id)
                )
            """)
            db.execute(
                "INSERT OR IGNORE INTO softline_memory_cluster_sources VALUES (?,?,?)",
                (owner_hash, session_id, cluster_id),
            )
        written += 1
    return written


def drop_orphaned_clusters(db) -> int:
    """Remove personal clusters whose session no longer has a journal row."""
    exists = db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='softline_memory_cluster_sources'"
    ).fetchone()
    if exists is None:
        return 0
    doomed = [
        row["cluster_id"] for row in db.execute("""
            SELECT s.cluster_id FROM softline_memory_cluster_sources s
            WHERE NOT EXISTS (
                SELECT 1 FROM softline_journal j
                WHERE j.owner_hash=s.owner_hash AND j.session_id=s.session_id
            )
        """)
    ]
    if not doomed:
        return 0
    db.execute("""
        DELETE FROM softline_memory_cluster_sources
        WHERE NOT EXISTS (
            SELECT 1 FROM softline_journal j
            WHERE j.owner_hash=softline_memory_cluster_sources.owner_hash
              AND j.session_id=softline_memory_cluster_sources.session_id
        )
    """)
    removed = 0
    for cluster_id in doomed:
        still = db.execute(
            "SELECT 1 FROM softline_memory_cluster_sources WHERE cluster_id=?", (cluster_id,),
        ).fetchone()
        if still is None:
            removed += db.execute(
                "DELETE FROM softline_memory_clusters WHERE cluster_id=?", (cluster_id,),
            ).rowcount
    return removed


def search_clusters(db, query: str, limit: int = 3) -> list[dict]:
    exists = db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='softline_memory_clusters'"
    ).fetchone()
    if exists is None or limit <= 0:
        return []
    rows = db.execute("SELECT cluster_id, product_id, questions, lexical, ngram FROM softline_memory_clusters").fetchall()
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
