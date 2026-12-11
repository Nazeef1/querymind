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
    "postgres_fdw_disconnect",
    "postgres_fdw_disconnect_all",
    "postgres_fdw_get_connections",
    "query_to_xml",
    "load_extension",
    "readfile",
    "writefile",
    "randomblob",
}

FORBIDDEN_SCHEMAS = {"pg_catalog", "information_schema", "sqlite_master", "sqlite_schema", "pg_toast", "temp"}
# Names of the default schema: ``public.orders`` and ``orders`` are the same table.
DEFAULT_SCHEMAS = {"public", "main"}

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
    known_schemas = {t.split(".", 1)[0] for t in allowed_tables or () if "." in t}
    tables: set[str] = set()
    for table in tree.find_all(exp.Table):
        name = table.name.lower()
        schema = (table.db or "").lower()
        if schema in FORBIDDEN_SCHEMAS or name in FORBIDDEN_SCHEMAS or name.startswith("pg_"):
            raise GuardrailError(
                f"Access to system catalog '{schema + '.' if schema else ''}{name}' is not allowed."
            )
        if not name or (not schema and name in cte_names):
            continue
        if table.catalog:
            raise GuardrailError(f"Cross-database reference '{table.sql()}' is not allowed.")
        qualified = f"{schema}.{name}" if schema else name
        if allowed_tables is not None and qualified not in allowed_tables:
            if schema in DEFAULT_SCHEMAS and name in allowed_tables:
                qualified = name
            elif schema and schema not in known_schemas:
                hint = f" Available schemas: {', '.join(sorted(known_schemas))}." if known_schemas else ""
                raise GuardrailError(f"Unknown schema '{schema}'.{hint}")
            elif not schema and known_schemas:
                raise GuardrailError(
                    f"Unknown table '{name}'. Write tables as schema.table "
                    f"(schemas: {', '.join(sorted(known_schemas))})."
                )
            else:
                raise GuardrailError(
                    f"Unknown table '{qualified}'. Use search_schema or describe_tables to find the right table name."
                )
        tables.add(qualified)

    return GuardrailResult(sql=cleaned, tables=tables)


def tables_in_query(sql: str, dialect: str = "postgres") -> set[str]:
    """Base tables referenced by a query, schema-qualified when written so (CTE names excluded).
    Used by the retrieval eval."""
    tree = sqlglot.parse_one(sql, read=dialect)
    ctes = {c.alias_or_name.lower() for c in tree.find_all(exp.CTE)}
    out = set()
    for t in tree.find_all(exp.Table):
        name, schema = t.name.lower(), (t.db or "").lower()
        if not name or (not schema and name in ctes):
            continue
        out.add(f"{schema}.{name}" if schema and schema not in DEFAULT_SCHEMAS else name)
    return out
