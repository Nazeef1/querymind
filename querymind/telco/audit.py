"""Append-only audit log in its own database (``app_db``).

The API writes with a role that can only INSERT and reads with a role that can only SELECT, and a
trigger rejects UPDATE, DELETE and TRUNCATE even for the table owner.
"""

from __future__ import annotations

from sqlalchemy import Column, DateTime, Float, Integer, MetaData, String, Table, Text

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
