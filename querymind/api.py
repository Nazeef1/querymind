"""FastAPI service."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from importlib import resources

from fastapi import FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import __version__
from .agent import AskResponse
from .config import get_settings
from .service import Services, build_services

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")


class AskRequest(BaseModel):
    question: str = Field(min_length=3, max_length=1000)


def create_app(services: Services | None = None) -> FastAPI:
    settings = services.settings if services else get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.services = services or build_services(get_settings())
        yield
        app.state.services.engine.dispose()

    app = FastAPI(title="QueryMind", version=__version__, lifespan=lifespan)
    app.add_middleware(
        CORSMiddleware, allow_origins=get_settings().cors_origins, allow_methods=["*"], allow_headers=["*"]
    )

    def svc(request: Request) -> Services:
        return request.app.state.services

    @app.get("/health")
    def health(request: Request):
        s = svc(request)
        return {
            "status": "ok",
            "domain": s.settings.domain,
            "version": __version__,
            "tables": len(s.catalog.tables),
            "llm": "ready" if s.agent else f"disabled: {s.agent_error}",
            "model": s.settings.llm_model,
        }

    @app.get("/api/schema")
    def schema(request: Request):
        s = svc(request)
        return {
            "tables": [
                {
                    "name": t.name,
                    "description": t.description,
                    "row_count": t.row_count,
                    "columns": [
                        {"name": c.name, "type": c.type, "description": c.description} for c in t.columns
                    ],
                }
                for t in s.catalog.tables.values()
            ]
        }

    if settings.is_telco:
        # lookup, ask (with ticket and audit), intake, reveal, audit and systems endpoints, and the telco UI
        from .telco.api import telco_router

        app.include_router(telco_router())
        app.mount(
            "/static", StaticFiles(directory=str(resources.files("querymind").joinpath("static"))), "static"
        )
        index_page = "static/telco/index.html"
    else:

        @app.post("/api/ask", response_model=AskResponse)
        async def ask(body: AskRequest, request: Request):
            s = svc(request)
            if s.agent is None:
                raise HTTPException(status_code=503, detail=s.agent_error or "LLM is not configured")
            return await run_in_threadpool(s.agent.ask, body.question.strip())

        index_page = "static/index.html"

    @app.get("/", response_class=HTMLResponse)
    def index():
        return resources.files("querymind").joinpath(index_page).read_text(encoding="utf-8")

    return app


app = create_app()
