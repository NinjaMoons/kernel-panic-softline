"""Contest profile of the unified application, backed by a read-only local index."""

import os
from pathlib import Path
import sqlite3
from time import perf_counter

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware

from backend.metrics import elapsed_ms

from .consultation import consult
from .index import Catalog
from .planning import local_planner


class Turn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    message: str = Field(min_length=1, max_length=2400)
    state: dict | None = None
    selected_offer_id: str | None = Field(default=None, max_length=160)


class TimedCatalog:
    def __init__(self, catalog):
        self.catalog = catalog
        self.calls = 0
        self.ms = 0.0

    def _read(self, method, *args, **kwargs):
        started = perf_counter()
        self.calls += 1
        try:
            return method(*args, **kwargs)
        finally:
            self.ms += elapsed_ms(started)

    def search(self, *args, **kwargs):
        return self._read(self.catalog.search, *args, **kwargs)

    def get(self, *args, **kwargs):
        return self._read(self.catalog.get, *args, **kwargs)


def contest_profile(root: Path):
    path = Path(os.getenv("IK5_SOFTLINE_INDEX") or root / "data" / "softline" / "index.sqlite3")
    dist = root / "frontend" / "dist"
    app = FastAPI(title="KERNEL PANIC · Подбор ПО", docs_url=None, redoc_url=None, openapi_url=None)
    hosts = ["127.0.0.1", "localhost", "testserver"]
    hosts.extend(host.strip() for host in os.getenv("IK5_SOFTLINE_HOSTS", "").split(",") if host.strip())
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=hosts)
    planner = local_planner()
    quote_enabled = os.getenv("IK5_SOFTLINE_QUOTE", "0") == "1"

    def catalog():
        if not path.is_file():
            raise HTTPException(503, "Каталог ещё не загружен.")
        return Catalog(path)

    if quote_enabled:
        from backend.access import Access
        from .quote import mount_quote
        quote_db = Path(os.getenv("IK5_SOFTLINE_QUOTE_DB") or root / "data" / "softline" / "quote.sqlite3")
        mount_quote(app, catalog, quote_db, access=Access("protected", os.getenv("IK5_MANAGER_PASSWORD")))

    @app.exception_handler(sqlite3.Error)
    async def unavailable(_request, _error):
        from fastapi.responses import JSONResponse
        return JSONResponse({"detail": "Каталог временно недоступен."}, status_code=503)

    @app.get("/api/health")
    def health():
        return {"status": "ok", "profile": "softline", "catalog": catalog().manifest(),
                "features": {"quote": quote_enabled, "model": planner is not None}}

    @app.get("/api/softline/search")
    def search(q: str = Query(min_length=1, max_length=400), limit: int = Query(default=8, ge=1, le=12)):
        return {"offers": catalog().search(q, limit=limit)}

    @app.post("/api/softline/consult")
    def consultation(body: Turn):
        started = perf_counter()
        measured = TimedCatalog(catalog())
        result = consult(measured, body.message, body.state, selected_offer_id=body.selected_offer_id)
        planning = {}
        if planner is not None:
            result, planning = planner.refine(measured, body.message, body.state, body.selected_offer_id, result)
        result["telemetry"] = {
            "mode": "catalog_rules", "retrieval_calls": measured.calls,
            "retrieval_ms": round(measured.ms, 3), "elapsed_ms": elapsed_ms(started),
            "model_calls": 0, "input_tokens": 0, "output_tokens": 0,
            "provider_cost_usd": "0", "infrastructure_cost": None,
            **planning,
        }
        result["features"] = {"quote": quote_enabled}
        return result

    if (dist / "assets").is_dir():
        app.mount("/assets", StaticFiles(directory=dist / "assets"), name="assets")

    @app.get("/")
    @app.get("/client")
    def client():
        return RedirectResponse("/softline")

    @app.get("/softline")
    def browser():
        page = dist / "index.html"
        if not page.is_file():
            raise HTTPException(503, "Клиентский интерфейс нужно собрать.")
        return FileResponse(page)

    return app
