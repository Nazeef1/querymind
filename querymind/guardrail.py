"""Read-only SQL guardrail.

Every query the model writes is parsed with sqlglot and must pass all checks before it reaches the
database. This is the first layer; the executor adds a second one (read-only transaction plus a
statement timeout) and production deployments should add a third (a database role with SELECT only).
"""

from __future__ import annotations

from dataclasses import dataclass, field

import sqlglot
from sqlglot import exp
from sqlglot.errors import ParseError

# Statement / clause node types that must never appear anywhere in the tree.
_FORBIDDEN_NODE_NAMES = [
    "Insert",
    "Update",
    "Delete",
    "Merge",
    "Create",
    "Drop",
    "Alter",
    "AlterTable",
    "TruncateTable",
    "Command",  # anything sqlglot cannot model: COPY, VACUUM, SET, GRANT, CALL, DO ...
    "Into",  # SELECT ... INTO new_table
    "Lock",  # SELECT ... FOR UPDATE / FOR SHARE
    "Grant",
    "Revoke",
    "Transaction",
    "Commit",
    "Rollback",
    "Set",
    "Use",
    "Pragma",
    "Attach",
    "Detach",
    "LoadData",
    "Copy",
]
FORBIDDEN_NODES: tuple[type[exp.Expression], ...] = tuple(
    t for t in (getattr(exp, n, None) for n in _FORBIDDEN_NODE_NAMES) if isinstance(t, type)
)

# Functions that read files, sleep, touch other databases or change server state.
FORBIDDEN_FUNCTIONS = {
    "pg_sleep",
    "pg_sleep_for",
    "pg_sleep_until",
    "pg_read_file",
    "pg_read_binary_file",
    "pg_ls_dir",
    "pg_stat_file",
    "pg_terminate_backend",
    "pg_cancel_backend",
    "pg_reload_conf",
    "pg_rotate_logfile",
    "set_config",
    "lo_import",
    "lo_export",
    "lo_get",
    "dblink",
    "dblink_exec",
    "dblink_connect",
    "query_to_xml",
    "load_extension",
    "readfile",
    "writefile",
    "randomblob",
}

FORBIDDEN_SCHEMAS = {"pg_catalog", "information_schema", "sqlite_master", "sqlite_schema", "pg_toast"}

_ROOT_TYPES: tuple[type[exp.Expression], ...] = tuple(
    t
    for t in (exp.Select, getattr(exp, "SetOperation", None), exp.Union, exp.Except, exp.Intersect)
    if t is not None
)

DIALECTS = {"postgresql": "postgres", "sqlite": "sqlite", "mysql": "mysql", "duckdb": "duckdb"}


class GuardrailError(ValueError):
    """Raised when a query is rejected. The message is safe to show to the model."""


@dataclass
class GuardrailResult:
    sql: str
    tables: set[str] = field(default_factory=set)


def check_sql(sql: str, dialect: str = "postgres", allowed_tables: set[str] | None = None) -> GuardrailResult:
    """Validate that ``sql`` is a single read-only SELECT over allowed tables.

    Returns the (stripped) SQL and the base tables it reads. Raises ``GuardrailError`` otherwise.
    """
    cleaned = sql.strip().rstrip(";").strip()
    if not cleaned:
        raise GuardrailError("Empty query.")
    try:
        statements = [s for s in sqlglot.parse(cleaned, read=dialect) if s is not None]
    except ParseError as e:
        raise GuardrailError(f"Could not parse SQL: {str(e).splitlines()[0]}") from e
    if len(statements) != 1:
        raise GuardrailError("Exactly one SQL statement is allowed per query.")
    tree = statements[0]

    if not isinstance(tree, _ROOT_TYPES):
        raise GuardrailError(f"Only SELECT queries are allowed (got {tree.key.upper()}).")

    for node in tree.walk():
        if isinstance(node, FORBIDDEN_NODES):
            raise GuardrailError(
                f"Forbidden SQL construct: {node.key.upper()}. Only read-only SELECT queries are allowed."
            )
        if isinstance(node, exp.Func):
            fname = (node.name if isinstance(node, exp.Anonymous) else node.sql_name()).lower()
            if fname in FORBIDDEN_FUNCTIONS:
                raise GuardrailError(f"Function {fname}() is not allowed.")

    cte_names = {cte.alias_or_name.lower() for cte in tree.find_all(exp.CTE)}
    tables: set[str] = set()
    for table in tree.find_all(exp.Table):
        name = table.name.lower()
        schema = (table.db or "").lower()
        if schema in FORBIDDEN_SCHEMAS or name in FORBIDDEN_SCHEMAS or name.startswith("pg_"):
            raise GuardrailError(
                f"Access to system catalog '{schema + '.' if schema else ''}{name}' is not allowed."
            )
        if not name or name in cte_names:
            continue
        if allowed_tables is not None and name not in allowed_tables:
            raise GuardrailError(
                f"Unknown table '{name}'. Use search_schema or describe_tables to find the right table name."
            )
        tables.add(name)

    return GuardrailResult(sql=cleaned, tables=tables)


def tables_in_query(sql: str, dialect: str = "postgres") -> set[str]:
    """Base tables referenced by a query (CTE names excluded). Used by the retrieval eval."""
    tree = sqlglot.parse_one(sql, read=dialect)
    ctes = {c.alias_or_name.lower() for c in tree.find_all(exp.CTE)}
    return {t.name.lower() for t in tree.find_all(exp.Table) if t.name and t.name.lower() not in ctes}
