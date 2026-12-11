"""Wiring: build the catalog, executor and agent from settings."""

from __future__ import annotations

import logging
from dataclasses import dataclass

from sqlalchemy import Engine

from .agent import QueryMindAgent
from .config import Settings
from .db import SQLExecutor, make_engine
from .embeddings import get_embedder
from .schema_catalog import SchemaCatalog

log = logging.getLogger(__name__)


@dataclass
class Services:
    settings: Settings
    engine: Engine
    catalog: SchemaCatalog
    executor: SQLExecutor
    agent: QueryMindAgent | None
    agent_error: str | None = None


def build_services(settings: Settings, client=None) -> Services:
    if settings.is_telco:
        from .telco.hub import make_hub_engine

        engine = make_hub_engine(settings.database_url)
    else:
        engine = make_engine(settings.database_url)
    catalog = SchemaCatalog.from_engine(engine, settings.descriptions_path)
    catalog.build_index(get_embedder(settings.embedder, settings.embedding_model))
    executor = SQLExecutor(
        engine,
        max_rows=settings.max_rows,
        statement_timeout_ms=settings.statement_timeout_ms,
        allowed_tables=set(catalog.tables),
    )
    agent, agent_error = None, None
    try:
        agent = QueryMindAgent(settings, catalog, executor, client=client)
    except RuntimeError as e:
        agent_error = str(e)
        log.warning("Agent disabled: %s", e)
    log.info("Loaded schema with %d tables", len(catalog.tables))
    return Services(settings, engine, catalog, executor, agent, agent_error)
