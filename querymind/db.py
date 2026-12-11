"""Database access: engine creation and the sandboxed read-only query executor."""

from __future__ import annotations

import datetime as dt
import time
import uuid
from collections.abc import Callable
from decimal import Decimal
from typing import Any

from pydantic import BaseModel
from sqlalchemy import Engine, create_engine, event

from .guardrail import DIALECTS, check_sql


class QueryResult(BaseModel):
    sql: str  # the SQL that ran
    model_sql: str | None = None  # the SQL the model wrote, when privacy mode rewrote it
    columns: list[str]
    rows: list[list[Any]]
    row_count: int
    truncated: bool
    elapsed_ms: float


class QueryExecutionError(RuntimeError):
    """The database rejected or failed the query. The message is safe to show to the model."""


def make_engine(url: str) -> Engine:
    engine = create_engine(url, pool_pre_ping=True)
    if engine.dialect.name == "sqlite":

        @event.listens_for(engine, "connect")
        def _fk_on(dbapi_conn, _):  # pragma: no cover - trivial
            dbapi_conn.execute("PRAGMA foreign_keys = ON")

    return engine


def to_jsonable(value: Any) -> Any:
    if value is None or isinstance(value, bool | int | str):
        return value
    if isinstance(value, float):
        return round(value, 6)
    if isinstance(value, Decimal):
        f = float(value)
        return int(f) if value == value.to_integral_value() and abs(f) < 2**53 else round(f, 6)
    if isinstance(value, dt.datetime | dt.date | dt.time):
        return value.isoformat()
    if isinstance(value, dt.timedelta):
        return round(value.total_seconds(), 3)
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, bytes | memoryview):
        return bytes(value).hex()
    return str(value)


class SQLExecutor:
    """Runs guarded SELECT queries inside a read-only transaction with a timeout and a row cap."""

    def __init__(
        self,
        engine: Engine,
        max_rows: int = 500,
        statement_timeout_ms: int = 10_000,
        allowed_tables: set[str] | None = None,
    ):
        self.engine = engine
        self.max_rows = max_rows
        self.statement_timeout_ms = int(statement_timeout_ms)
        self.allowed_tables = allowed_tables
        self.dialect = DIALECTS.get(engine.dialect.name, engine.dialect.name)

    def execute(self, sql: str, rewrite: Callable[[str], str] | None = None) -> QueryResult:
        """Run one guarded SELECT. ``rewrite`` runs after the guardrail approved the SQL (privacy mode
        uses it to put real values in place of tokens); its output is checked again before it runs."""
        guarded = check_sql(sql, dialect=self.dialect, allowed_tables=self.allowed_tables)
        model_sql = None
        if rewrite is not None:
            rewritten = rewrite(guarded.sql)
            if rewritten != guarded.sql:
                model_sql = guarded.sql
                guarded = check_sql(rewritten, dialect=self.dialect, allowed_tables=self.allowed_tables)
        start = time.perf_counter()
        is_pg = self.engine.dialect.name == "postgresql"
        is_sqlite = self.engine.dialect.name == "sqlite"
        with self.engine.connect() as conn:
            try:
                if is_pg:
                    conn.exec_driver_sql("SET TRANSACTION READ ONLY")
                    conn.exec_driver_sql(f"SET LOCAL statement_timeout = {self.statement_timeout_ms}")
                elif is_sqlite:
                    conn.exec_driver_sql("PRAGMA query_only = ON")
                result = conn.execution_options(no_parameters=True).exec_driver_sql(guarded.sql)
                columns = list(result.keys())
                fetched = result.fetchmany(self.max_rows + 1)
            except Exception as e:  # driver errors carry useful messages for self-correction
                raise QueryExecutionError(_clean_db_error(e)) from e
            finally:
                if is_sqlite:
                    conn.rollback()
                    conn.exec_driver_sql("PRAGMA query_only = OFF")
                conn.rollback()
        truncated = len(fetched) > self.max_rows
        rows = [[to_jsonable(v) for v in row] for row in fetched[: self.max_rows]]
        return QueryResult(
            sql=guarded.sql,
            model_sql=model_sql,
            columns=columns,
            rows=rows,
            row_count=len(rows),
            truncated=truncated,
            elapsed_ms=round((time.perf_counter() - start) * 1000, 1),
        )


def _clean_db_error(e: Exception) -> str:
    orig = getattr(e, "orig", None) or e
    msg = str(orig).strip()
    # drop SQLAlchemy boilerplate ("(Background on this error at: ...)") and long SQL echoes
    msg = msg.split("\n(Background on this error")[0]
    msg = msg.split("\n[SQL:")[0]
    return msg[:800]
