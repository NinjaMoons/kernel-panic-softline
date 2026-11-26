"""Expose current commercial state using the existing authenticated service."""

import os
from pathlib import Path
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from backend.access import Access
from backend.agent import Agent
from backend.domain import Order
from backend.main import ROOT, session_row
from backend.solution_architect.api import create_solution_app, owned_session
from backend.solution_architect.catalog import load_architect_qa
from backend.store import Store, rows

from .projection import DealView, project


Estimate = Annotated[int | None, Query(ge=1, le=3600)]


def projection(db, session, dataset, audience, manual_seconds_per_step):
    sid = session["id"]
    version = session["quote_version"]
    docs = {row["kind"] for row in rows(
        db, "SELECT kind FROM documents WHERE session_id=? AND version=?", (sid, version),
    )} if version is not None else set()
    history = rows(
        db, "SELECT type,detail,created_at FROM events WHERE session_id=? ORDER BY id DESC LIMIT 50", (sid,),
    )
    return project(
        Order.model_validate_json(session["order_state"]), dataset,
        revision=session["revision"], document_version=version, document_kinds=docs,
        events=list(reversed(history)), audience=audience, session_id=sid,
        manual_seconds_per_step=manual_seconds_per_step,
    )


def build_router(store: Store, access: Access) -> APIRouter:
    router = APIRouter(tags=["Deal Orchestrator"])

    @router.get("/api/sessions/{session_id}/deal", response_model=DealView)
    def own_deal(session_id: UUID, request: Request, manual_seconds_per_step: Estimate = None):
        with store.transaction() as db:
            session = owned_session(db, str(session_id), request, access)
            return projection(db, session, store.dataset, "client", manual_seconds_per_step)

    @router.get("/api/manager/cases/{session_id}/deal", response_model=DealView,
                dependencies=[Depends(access.require_manager)])
    def manager_deal(session_id: UUID, manual_seconds_per_step: Estimate = None):
        with store.transaction() as db:
            session = session_row(db, str(session_id))
            if not session["referred"]:
                raise HTTPException(404, "Заявка отсутствует в очереди менеджера.")
            return projection(db, session, store.dataset, "manager", manual_seconds_per_step)

    return router


def create_deal_app(
    db_path: Path | None = None, *,
    qa_dir: Path | None = None, access: Access | None = None, agent: Agent | None = None,
):
    qa_dir = qa_dir or Path(os.getenv("IK5_QA_DATASET_DIR") or ROOT / "qa-data")
    access = access if access is not None else Access.from_env()
    if agent is None:
        dataset, _ = load_architect_qa(qa_dir)
        agent = Agent.from_env(dataset)
    filename = "ik5-deal-protected.sqlite3" if access.protected else "ik5-deal.sqlite3"
    db_path = db_path or Path(os.getenv("IK5_DB") or ROOT / "data" / filename)
    app = create_solution_app(db_path, qa_dir=qa_dir, access=access, agent=agent)
    app.include_router(build_router(Store(db_path, agent.dataset, access.mode), access))
    return app
