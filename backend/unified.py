"""The integrated application. Run uvicorn backend.unified:create_unified_app --factory."""

from contextlib import asynccontextmanager
import os
from pathlib import Path

from fastapi import FastAPI

from backend.access import Access
from backend.automation.api import build_router as automation_router
from backend.automation.center import AutomationCenter
from backend.automation.schema import ensure_schema
from backend.automation.supervisor import Supervisor
from backend.agent import Agent
from backend.availability.api import AvailabilityAgent, build_router as availability_router
from backend.availability.source import AvailabilitySource
from backend import context_bridge
from backend.deal_orchestrator.api import build_router as deal_router
from backend.knowledge_intel.api import VersionedAgent, build_router as knowledge_router, initialize_registry
from backend.main import ROOT, create_app
from backend.omnichannel.api import router as omnichannel_router
from backend.omnichannel.mount import attach_gateway
from backend.omnichannel.smtp_policy import local_smtp_enabled
from backend.integrations.catalog_runtime import CatalogView, load_active
from backend.integrations.catalog_sandbox import build_router as catalog_sandbox_router
from backend.solution_architect.api import build_router as solution_router
from backend.solution_architect.catalog import load_architect_qa
from backend.store import Store


def create_unified_app(
    db_path: Path | None = None, *, qa_dir: Path | None = None,
    access: Access | None = None, agent: Agent | None = None, availability_file: Path | None = None,
    local_smtp: bool | None = None,
) -> FastAPI:
    profile = os.getenv("IK5_APP_PROFILE", "platform")
    if profile == "softline":
        from backend.softline.api import contest_profile
        return contest_profile(ROOT)
    if profile != "platform":
        raise ValueError("IK5_APP_PROFILE must be platform or softline")
    directory = qa_dir or Path(os.getenv("IK5_QA_DATASET_DIR") or ROOT / "qa-data")
    dataset, catalog = load_architect_qa(directory)
    if agent is None:
        catalog_view = CatalogView(dataset)
        agent = Agent.from_env(dataset, catalog_view=catalog_view)
    else:
        held = getattr(agent, "catalog_view", None)
        catalog_view = held if isinstance(held, CatalogView) else None
    if agent.dataset != dataset:
        raise ValueError("Agent and unified application must use the same dataset")
    access = access if access is not None else Access.from_env()
    local_smtp_enabled(local_smtp)
    filename = "ik5-unified-protected.sqlite3" if access.protected else "ik5-unified.sqlite3"
    db_path = db_path or Path(os.getenv("IK5_DB") or ROOT / "data" / filename)
    store = Store(db_path, dataset, access.mode)
    availability = AvailabilitySource(availability_file or Path(
        os.getenv("IK5_AVAILABILITY_FILE") or ROOT / "backend" / "availability" / "synthetic.json"
    ))
    chat = AvailabilityAgent(VersionedAgent(agent, store), availability)
    app = create_app(db_path, chat, access, architect_catalog=catalog)
    app.include_router(availability_router(store, access, availability))
    app.include_router(solution_router(store, access, catalog, agent))
    app.include_router(deal_router(store, access))
    app.include_router(knowledge_router(store, access))
    app.include_router(context_bridge.build_router(store, access))
    app.include_router(catalog_sandbox_router(store, access, catalog_view))
    architect = getattr(app.state, "architect", None)
    if catalog_view is not None and architect is not None:
        original_catalog = architect.catalog
        baseline_revision = dataset.revision

        def use_commercial_catalog(current):
            if current.revision == baseline_revision:
                architect.catalog = original_catalog
            else:
                architect.bind_published_catalog(current)

        catalog_view.listeners.append(use_commercial_catalog)
    app.include_router(omnichannel_router)
    center = AutomationCenter(store)
    store.automation = center
    app.state.store.automation = center
    app.state.automation = center
    app.include_router(automation_router(store, access, center))
    app.state.access = access

    base_lifespan = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(api):
        async with base_lifespan(api):
            if catalog_view is not None:
                load_active(store, catalog_view)
            context_bridge.initialize(api, store)
            api.state.context = api.state.customer_context
            gateway, sink = attach_gateway(api.state.context, store, local_smtp=local_smtp)
            api.state.omni = gateway
            api.state.smtp = sink
            supervisor = None
            try:
                with store.transaction(write=True) as db:
                    initialize_registry(db)
                ensure_schema(store)
                center.ensure()
                if os.getenv("IK5_AUTOMATION_SUPERVISOR", "1") != "0":
                    supervisor = Supervisor(center)
                    app.state.automation_supervisor = supervisor
                    supervisor.start()
                yield
            finally:
                if supervisor is not None:
                    supervisor.stop()
                sink.close()

    app.router.lifespan_context = lifespan
    return app
