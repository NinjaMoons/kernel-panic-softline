"""Review extracted catalog questions in the existing knowledge registry."""
from datetime import datetime, timezone
from hashlib import sha256
import re
import sqlite3

from backend.knowledge_intel.adapters import KnowledgeRecord, SourceRevision
from backend.knowledge_intel.registry import StaleReview, active_revision, review, store_import
from .enrichment_sources import build_anchor
from .journal import _catalog_card_url, _redact


def _identity(candidate):
    source = candidate["source"]
    scope = source["offer_id"] + "\n" + source["locator"]
    return "sl-field-" + sha256(scope.encode()).hexdigest()[:48]


def _current_source(source, catalog):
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


def _field_label(locator):
    from .memory_layers import _FIELDS
    known = _FIELDS.get(locator)
    return known[0] if known else str(locator).rsplit("/", 1)[-1]


def _standing(source, catalog):
    """matches: the retained field is the live card. changed: the card is still readable but this evidence is not. unavailable: the card cannot be read."""
    try:
        if _current_source(source, catalog) is not None:
            return "matches"
        row = catalog.get(source["offer_id"])
    except (sqlite3.Error, OSError, TypeError, ValueError, KeyError):
        return "unavailable"
    if not isinstance(row, dict) or not _catalog_card_url(row.get("url"), row.get("offer_id")):
        return "unavailable"
    return "changed"


def _catalog_fact(item, catalog):
    source = item["source"]
    return {
        "sku": source["offer_id"],
        "field": source["locator"],
        "field_label": _field_label(source["locator"]),
        "catalog_revision": source["revision"],
        "status": _standing(source, catalog),
        "disagreement": "conflicting_source" in item["conflicts"],
    }


_STALE = {
    "changed": "Свидетельство устарело: поле каталога изменилось. Черновик не публикуется. Актуальная замена требует новой проверки.",
    "unavailable": "Источник каталога недоступен. Черновик не публикуется.",
}


class ReviewedMemory:
    """Candidates live in the journal. Reviews and revocations use intel_sources/intel_reviews."""
    def __init__(self, knowledge, journal, catalog):
        from .memory_layers import upgrade_existing_clusters
        self.knowledge = knowledge
        self.journal = journal
        self.catalog = catalog
        with journal._db(write=True) as db:
            upgrade_existing_clusters(db)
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
                                "memory_candidate": True, "frequency": item["frequency"],
                                "catalog_fact": _catalog_fact(item, self.catalog())})
            return pending

    def fact_for_stored(self, cluster_id, offer_id, catalog_revision):
        """Provenance for a retained review. Older rows stay readable when the cluster is gone."""
        found = self._candidates(cluster_id) if cluster_id else []
        if found:
            return _catalog_fact(found[0], self.catalog())
        if not offer_id and not catalog_revision:
            return None
        return {
            "sku": offer_id or "", "field": "", "field_label": "",
            "catalog_revision": catalog_revision or "", "status": "unavailable", "disagreement": False,
        }

    def decide_candidate(self, cluster_id, decision):
        from .memory_layers import catalog_question_field
        candidates = self._candidates(cluster_id)
        if not candidates or decision.action not in {"publish", "reject"}:
            return None
        candidate = candidates[0]
        source = candidate["source"]
        # Historical disagreement stays on the fact. Only a stale or unreadable card blocks publication.
        if decision.action == "publish":
            standing = _standing(source, self.catalog())
            if standing != "matches":
                raise StaleReview(_STALE[standing])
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
        from .memory_layers import catalog_question_field, retained_source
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
        scoped = [(row, field) for row in found if (field := catalog_question_field(message, row["offer_id"]))]
        if not scoped:
            return None
        matches = []
        cutoff = self.journal._cutoff(self.journal.clock())
        with self.journal._db() as db:
            db.execute("BEGIN")
            for row, field in scoped:
                source = retained_source(db, row["cluster_id"], cutoff)
                if source and source["locator"] == field:
                    matches.append((row, source))
        if len(matches) != 1:
            return None
        entry, source = matches[0]
        if not _current_source(source, catalog):
            return None
        label = source["locator"].rsplit("/", 1)[-1]
        label = {"version": "Версия"}.get(label, label)
        return {"path": "C", "status": "answered", "offers": [], "answer": f"{label}: {source['value']}.",
                "sources": [source], "reviewed_revision": entry["revision"]}
