"""Review extracted catalog questions in the existing knowledge registry."""
from datetime import datetime, timezone
from hashlib import sha256
import re

from backend.knowledge_intel.adapters import KnowledgeRecord, SourceRevision
from backend.knowledge_intel.registry import StaleReview, active_revision, review, store_import
from .enrichment_sources import build_anchor
from .journal import _catalog_card_url, _redact


def _identity(candidate):
    source = candidate["source"]
    scope = source["offer_id"] + "\n" + source["locator"]
    return "sl-field-" + sha256(scope.encode()).hexdigest()[:48]


def _current_source(candidate, catalog):
    source = candidate["source"]
    if catalog.manifest()["revision"] != source["revision"]:
        return None
    row = catalog.get(source["offer_id"])
    if not row or row.get("source_revision") != source["revision"] or row.get("url") != source["url"]:
        return None
    if not _catalog_card_url(row["url"], row["offer_id"]):
        return None
    anchor = build_anchor(row, source["locator"])
    if (not anchor or anchor.value != source["value"] or anchor.evidence.content_sha256 != source["content_sha256"]
            or _redact(anchor.value, 321) != anchor.value):
        return None
    return anchor


class ReviewedMemory:
    """Candidates live in the journal. Reviews and revocations use intel_sources/intel_reviews."""
    def __init__(self, knowledge, journal, catalog):
        self.knowledge = knowledge
        self.journal = journal
        self.catalog = catalog
        with knowledge.store.transaction(write=True) as db:
            existing = {row["name"] for row in db.execute("PRAGMA table_info(softline_feedback_origins)")}
            for column in ("cluster_id", "offer_id"):
                if column not in existing:
                    db.execute(f"ALTER TABLE softline_feedback_origins ADD COLUMN {column} TEXT")
            db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS softline_reviewed_cluster
                          ON softline_feedback_origins(cluster_id) WHERE cluster_id IS NOT NULL""")
            db.execute("""CREATE INDEX IF NOT EXISTS softline_reviewed_offer
                          ON softline_feedback_origins(offer_id COLLATE NOCASE) WHERE cluster_id IS NOT NULL""")

    def _candidates(self, cluster_id=None, exclude=()):
        from .memory_layers import list_draft_candidates
        with self.journal._db() as db:
            return list_draft_candidates(db, cluster_id=cluster_id, cutoff=self.journal._cutoff(self.journal.clock()),
                                         exclude=exclude)

    def pending(self):
        with self.knowledge.store.transaction() as db:
            seen = [row[0] for row in db.execute("SELECT cluster_id FROM softline_feedback_origins WHERE cluster_id IS NOT NULL")]
            candidates = self._candidates(exclude=seen)
            pending = []
            for item in candidates:
                source_id = _identity(item)
                pending.append({"kind": "kb", "source_id": source_id, "revision": item["cluster_id"],
                                "record": {"title": item["question"], "body": item["candidate_answer"]},
                                "source_url": item["source"]["url"], "status": "draft",
                                "blockers": [{"code": conflict} for conflict in item["conflicts"]],
                                "expected_active_revision": active_revision(db, "kb", source_id, self.knowledge.store.dataset),
                                "memory_candidate": True, "frequency": item["frequency"]})
            return pending

    def decide_candidate(self, cluster_id, decision):
        from .memory_layers import catalog_question_field
        candidates = self._candidates(cluster_id)
        if not candidates or decision.action not in {"publish", "reject"}:
            return None
        candidate = candidates[0]
        source = candidate["source"]
        # An older retained value may still be listed as a conflict. Only the live catalog field can be published.
        if decision.action == "publish" and _current_source(candidate, self.catalog()) is None:
            raise StaleReview("Поле каталога изменилось. Обновите кандидат.")
        title = decision.question or candidate["question"]
        if decision.question and (catalog_question_field(title, source["offer_id"]) != source["locator"]
                                  or _redact(title, len(title)) != title):
            raise ValueError("Вопрос должен относиться к тому же артикулу и полю.")
        source_id = _identity(candidate)
        body = f'{source["locator"].rsplit("/", 1)[-1]}: {source["value"]}'
        record = KnowledgeRecord(source_id=source_id, title=title, body="По каталогу — " + body)
        revision = sha256((cluster_id + "\n" + title).encode()).hexdigest()
        staged = SourceRevision.from_record(record).model_copy(update={"revision": revision})
        with self.knowledge.store.transaction(write=True) as db:
            existing = db.execute("SELECT revision FROM softline_feedback_origins WHERE cluster_id=?", (cluster_id,)).fetchone()
            if existing and existing["revision"] != revision:
                raise StaleReview("Этот кандидат уже рассмотрен. Обновите очередь.")
            store_import(db, [staged])
            db.execute("""INSERT INTO softline_feedback_origins
                          (revision,event_id,source_url,catalog_revision,cluster_id,offer_id) VALUES(?,?,?,?,?,?)
                          ON CONFLICT(revision) DO NOTHING""",
                       (revision, candidate["origin_event_id"], source["url"], source["revision"], cluster_id, source["offer_id"]))
            return review(db, kind="kb", source_id=source_id, revision=revision, decision=decision.action,
                          expected_active_revision=decision.expected_active_revision, dataset=self.knowledge.store.dataset)

    def answer(self, message, catalog, ttl):
        from .memory_layers import catalog_question_field
        # Bound the indexed lookup to identifiers actually present in the message.
        terms = list(dict.fromkeys(t.rstrip(".:") for t in re.findall(r"[\w.:-]{1,128}", message)))[:100]
        if not terms or _redact(message, len(message)) != message:
            return None
        since = (datetime.now(timezone.utc) - ttl).isoformat()
        marks = ",".join("?" for _ in terms)
        with self.knowledge.store.transaction() as db:
            found = db.execute(f"""SELECT o.cluster_id, o.offer_id, s.revision FROM softline_feedback_origins o
                      JOIN intel_sources s ON s.revision=o.revision AND s.kind='kb' AND s.status='published'
                      WHERE o.cluster_id IS NOT NULL AND o.catalog_revision=?
                        AND o.offer_id COLLATE NOCASE IN ({marks})
                        AND EXISTS (SELECT 1 FROM intel_reviews r WHERE r.revision=s.revision AND r.kind='kb'
                                    AND r.source_id=s.source_id AND r.decision='publish' AND r.at>=?)""",
                               (catalog.manifest()["revision"], *terms, since)).fetchall()
        matches = []
        for row in found:
            field = catalog_question_field(message, row["offer_id"])
            if not field:
                continue
            candidates = self._candidates(row["cluster_id"])
            if candidates and candidates[0]["source"]["locator"] == field:
                matches.append((row, candidates[0]))
        if len(matches) != 1:
            return None
        entry, candidate = matches[0]
        if not _current_source(candidate, catalog):
            return None
        source = candidate["source"]
        label = source["locator"].rsplit("/", 1)[-1]
        label = {"version": "Версия"}.get(label, label)
        return {"path": "C", "status": "answered", "offers": [], "answer": f"{label}: {source['value']}.",
                "sources": [source], "reviewed_revision": entry["revision"]}
