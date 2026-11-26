"""Manager review API and a per-turn published-knowledge view for Agent Core."""

from contextlib import asynccontextmanager
from dataclasses import replace
import os
from pathlib import Path
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query

from backend.access import Access
from backend.agent import Agent
from backend.dataset import StrictModel, load_qa_dataset
from backend.main import ROOT, create_app
from backend.store import Store, rows

from .adapters import BadSource, ImportRequest, Kind, Revision, SourceId, import_payload
from .registry import SCHEMA, StaleReview, active_knowledge, review, stage_view, store_import


class ReviewRequest(StrictModel):
    expected_active_revision: Revision | None
    decision: Literal["publish", "reject"]


Status = Literal["draft", "published", "rejected", "superseded"]


class VersionedAgent:
    def __init__(self, agent: Agent, store: Store):
        self.agent = agent
        self.store = store

    @property
    def dataset(self):
        return self.agent.dataset

    @property
    def v2(self):
        return self.agent.v2

    @property
    def enabled(self):
        return self.agent.enabled

    def run(self, latest, current, published, **kwargs):
        with self.store.transaction() as db:
            overlays = active_knowledge(db)
        if not overlays:
            return self.agent.run(latest, current, published, **kwargs)
        view = replace(self.dataset, articles=[
            article for article in self.dataset.articles if article.get("id") not in overlays
        ])
        base = self.agent
        contextual = Agent(
            base.api_key, base.model, base.base_url, dataset=view, rates=base.rates,
            core="v2" if base.v2 is not None else "legacy",
            gateway=base.v2.provider if base.v2 is not None else None,
        )
        return contextual.run(latest, current, [*published, *overlays.values()], **kwargs)


def build_router(store: Store, access: Access) -> APIRouter:
    router = APIRouter(prefix="/api/manager/knowledge-intel", tags=["Knowledge Intelligence"],
                       dependencies=[Depends(access.require_manager)])

    @router.post("/import")
    def ingest(body: ImportRequest):
        try:
            sources = import_payload(body)
        except BadSource as error:
            raise HTTPException(422, str(error)) from None
        with store.transaction(write=True) as db:
            return {"records": store_import(db, sources)}

    @router.get("/review")
    def review_queue(status: Status = "draft", limit: Annotated[int, Query(ge=1, le=200)] = 40):
        with store.transaction() as db:
            candidates = rows(db, """
                SELECT * FROM intel_sources WHERE status=?
                ORDER BY last_seen DESC,kind,source_id,revision LIMIT ?
            """, (status, limit))
            return {"records": [stage_view(db, row, store.dataset) for row in candidates]}

    @router.post("/review/{kind}/{source_id}/{revision}")
    def review_version(kind: Kind, source_id: SourceId, revision: Revision, body: ReviewRequest):
        with store.transaction(write=True) as db:
            try:
                result = review(db, kind=kind, source_id=source_id, revision=revision,
                                expected_active_revision=body.expected_active_revision,
                                decision=body.decision, dataset=store.dataset)
            except StaleReview as error:
                raise HTTPException(409, str(error)) from None
            if result is None:
                raise HTTPException(404, "Версия источника не найдена.")
            return result

    @router.get("/history")
    def review_history(limit: Annotated[int, Query(ge=1, le=200)] = 100):
        with store.transaction() as db:
            return {"reviews": rows(db, """
                SELECT kind,source_id,revision,decision,at FROM intel_reviews ORDER BY id DESC LIMIT ?
            """, (limit,))}

    return router


def initialize_registry(db):
    for statement in SCHEMA.split(";"):
        if statement.strip():
            db.execute(statement)


def create_knowledge_app(
    db_path: Path | None = None, *,
    qa_dir: Path | None = None, access: Access | None = None, agent: Agent | None = None,
):
    access = access if access is not None else Access.from_env()
    if agent is None:
        source = qa_dir or Path(os.getenv("IK5_QA_DATASET_DIR") or ROOT / "qa-data")
        agent = Agent.from_env(load_qa_dataset(source))
    filename = "ik5-knowledge-protected.sqlite3" if access.protected else "ik5-knowledge.sqlite3"
    db_path = db_path or Path(os.getenv("IK5_DB") or ROOT / "data" / filename)
    store = Store(db_path, agent.dataset, access.mode)
    app = create_app(db_path, VersionedAgent(agent, store), access)
    app.include_router(build_router(store, access))

    parent_lifespan = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(api):
        async with parent_lifespan(api):
            with store.transaction(write=True) as db:
                initialize_registry(db)
            yield

    app.router.lifespan_context = lifespan
    return app
