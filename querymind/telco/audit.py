"""Append-only audit log in its own database (``app_db``).

The API writes with a role that can only INSERT and reads with a role that can only SELECT, and a
trigger rejects UPDATE, DELETE and TRUNCATE even for the table owner.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import Column, DateTime, Engine, Float, Integer, MetaData, String, Table, Text, func, select

from ..db import to_jsonable

audit_metadata = MetaData()

audit_events = Table(
    "audit_events",
    audit_metadata,
    Column("event_id", String(36), primary_key=True),
    Column("occurred_at", DateTime(timezone=True), nullable=False, index=True),
    Column("operator", String(60), nullable=False),
    Column("ticket_ref", String(40), index=True),
    Column("lane", String(16), nullable=False),  # lookup | ask | intake | reveal | audit | systems
    Column("action", String(40), nullable=False),
    Column("identifiers", Text),  # masked
    Column("sql_text", Text),  # parameterized (lookup) or tokenized (ask): no raw identifiers
    Column("row_count", Integer),
    Column("duration_ms", Float),
    Column("reason", Text),
    Column("detail", Text),
)

_PG_GUARD = """
CREATE OR REPLACE FUNCTION audit_events_append_only() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'audit_events is append-only';
END $$;
CREATE TRIGGER audit_events_no_change BEFORE UPDATE OR DELETE ON audit_events
    FOR EACH ROW EXECUTE FUNCTION audit_events_append_only();
CREATE TRIGGER audit_events_no_truncate BEFORE TRUNCATE ON audit_events
    FOR EACH STATEMENT EXECUTE FUNCTION audit_events_append_only();
"""

_SQLITE_GUARD = [
    "CREATE TRIGGER audit_events_no_update BEFORE UPDATE ON audit_events "
    "BEGIN SELECT RAISE(ABORT, 'audit_events is append-only'); END",
    "CREATE TRIGGER audit_events_no_delete BEFORE DELETE ON audit_events "
    "BEGIN SELECT RAISE(ABORT, 'audit_events is append-only'); END",
]


def install_append_only_guard(conn) -> None:
    if conn.dialect.name == "postgresql":
        conn.exec_driver_sql(_PG_GUARD)
    else:
        for stmt in _SQLITE_GUARD:
            conn.exec_driver_sql(stmt)


# ------------------------------------------------------------------------------ log

# No real authentication in the demo: the UI picks one of these operators from a dropdown.
OPERATORS = ["aisyah.rahman", "kumar.suresh", "lim.weihan", "farid.zainal", "grace.ong"]


class AuditLog:
    """Writes through an INSERT-only engine and reads through a SELECT-only engine."""

    def __init__(self, write_engine: Engine, read_engine: Engine):
        self.write_engine = write_engine
        self.read_engine = read_engine

    def record(
        self,
        *,
        operator: str,
        lane: str,
        action: str,
        ticket_ref: str | None = None,
        identifiers: str | None = None,
        sql_text: str | None = None,
        row_count: int | None = None,
        duration_ms: float | None = None,
        reason: str | None = None,
        detail: str | None = None,
    ) -> str:
        event_id = str(uuid.uuid4())
        row = {
            "event_id": event_id,
            "occurred_at": datetime.now(UTC),
            "operator": operator,
            "ticket_ref": ticket_ref,
            "lane": lane,
            "action": action,
            "identifiers": identifiers,
            "sql_text": sql_text,
            "row_count": row_count,
            "duration_ms": duration_ms,
            "reason": reason,
            "detail": detail,
        }
        with self.write_engine.begin() as conn:
            conn.execute(audit_events.insert(), [row])  # executemany form: no RETURNING, no SELECT needed
        return event_id

    def search(
        self,
        ticket_ref: str | None = None,
        operator: str | None = None,
        lane: str | None = None,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        q = select(audit_events).order_by(audit_events.c.occurred_at.desc()).limit(limit)
        if ticket_ref:
            q = q.where(func.upper(audit_events.c.ticket_ref) == ticket_ref.upper())
        if operator:
            q = q.where(audit_events.c.operator == operator)
        if lane:
            q = q.where(audit_events.c.lane == lane)
        with self.read_engine.connect() as conn:
            return [{k: to_jsonable(v) for k, v in r._mapping.items()} for r in conn.execute(q)]
