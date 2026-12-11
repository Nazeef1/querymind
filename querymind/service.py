"""Wiring: build the catalog, executor and agent from settings."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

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
    telco: Any = None  # telco.api.TelcoServices when QUERYMIND_DOMAIN=telco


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
    telco = _build_telco(settings, engine, catalog, executor, agent) if settings.is_telco else None
    return Services(settings, engine, catalog, executor, agent, agent_error, telco)


def _build_telco(settings: Settings, engine: Engine, catalog: SchemaCatalog, executor: SQLExecutor, agent):
    from .telco.api import TelcoServices
    from .telco.audit import AuditLog
    from .telco.intake import IntakeService
    from .telco.lookup import LookupService
    from .telco.privacy import PiiFilter

    write_url, read_url = settings.audit_write_url, settings.audit_read_url
    if not (write_url and read_url) and engine.dialect.name == "sqlite":
        from .telco.hub import sqlite_urls

        urls = sqlite_urls(Path(engine.url.database).parent)
        write_url, read_url = urls["audit_write"], urls["audit_read"]
    if not (write_url and read_url):
        raise RuntimeError(
            "The telco domain needs an audit log: set QUERYMIND_AUDIT_WRITE_URL and QUERYMIND_AUDIT_READ_URL "
            "(querymind telco seed prints them)."
        )
    lookup = LookupService(
        engine,
        date.fromisoformat(settings.reference_date),
        statement_timeout_ms=settings.statement_timeout_ms,
    )
    audit = AuditLog(make_engine(write_url), make_engine(read_url))
    return TelcoServices(
        lookup=lookup,
        intake=IntakeService(settings, lookup, agent),
        audit=audit,
        pii=catalog.pii_columns(),
        pii_filter=PiiFilter(catalog, executor.dialect),
    )
