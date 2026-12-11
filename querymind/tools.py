"""Tools exposed to the model through function calling.

Each tool has a Pydantic argument model (validated before running) and returns a JSON-serialisable
dict. Errors are returned to the model as ``{"error": ...}`` so it can correct itself.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel, Field, ValidationError

from .charts import ChartError, ChartRequest, build_chart
from .db import QueryExecutionError, QueryResult, SQLExecutor
from .guardrail import GuardrailError
from .schema_catalog import SchemaCatalog


class SearchSchemaArgs(BaseModel):
    query: str = Field(
        description="What data you are looking for, in plain words (e.g. 'refunds by payment method')."
    )
    top_k: int = Field(default=4, ge=1, le=8, description="How many tables to return.")


class DescribeTablesArgs(BaseModel):
    tables: list[str] = Field(min_length=1, max_length=8, description="Exact table names to describe.")


class RunSQLArgs(BaseModel):
    sql: str = Field(description="One read-only SELECT statement (CTEs allowed).")


class SubmitAnswerArgs(BaseModel):
    answer: str = Field(
        description="Concise natural-language answer to the user's question, citing the key numbers from the query results."
    )
    query_number: int | None = Field(
        default=None,
        description="Which successful run_sql call (1 = first) the answer is based on. Defaults to the latest one.",
    )
    assumptions: list[str] = Field(
        default_factory=list, description="Interpretations you made of an ambiguous question, if any."
    )
    follow_up_questions: list[str] = Field(
        default_factory=list, max_length=3, description="Up to three useful follow-up questions."
    )


@dataclass
class ExecutedQuery:
    sql: str
    result: QueryResult | None
    error: str | None = None


@dataclass
class ToolContext:
    catalog: SchemaCatalog
    executor: SQLExecutor
    preview_rows: int = 30
    queries: list[ExecutedQuery] = field(default_factory=list)
    chart: dict[str, Any] | None = None
    submitted: SubmitAnswerArgs | None = None
    # privacy mode: rewrite approved SQL before it runs, and filter rows before the model sees them
    sql_rewriter: Callable[[str], str] | None = None
    result_filter: Callable[[str, list[str], list[list[Any]]], list[list[Any]]] | None = None

    @property
    def successful_queries(self) -> list[ExecutedQuery]:
        return [q for q in self.queries if q.result is not None]


def _schema(model: type[BaseModel]) -> dict[str, Any]:
    s = model.model_json_schema()
    s.pop("title", None)
    for prop in s.get("properties", {}).values():
        prop.pop("title", None)
    return s


TOOL_SPECS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "search_schema",
            "description": "Semantic search over table and column descriptions. Returns the full definition of the "
            "most relevant tables. Use it when the tables already shown don't cover the question.",
            "parameters": _schema(SearchSchemaArgs),
        },
    },
    {
        "type": "function",
        "function": {
            "name": "describe_tables",
            "description": "Return full column definitions, keys and known values for specific tables by name.",
            "parameters": _schema(DescribeTablesArgs),
        },
    },
    {
        "type": "function",
        "function": {
            "name": "run_sql",
            "description": "Execute one read-only SELECT query and return the columns, row count and a preview of "
            "the rows. Write queries that return exactly the rows and columns needed to answer.",
            "parameters": _schema(RunSQLArgs),
        },
    },
    {
        "type": "function",
        "function": {
            "name": "make_chart",
            "description": "Create a chart from the result of the most recent successful run_sql call. Use it when "
            "the answer is a trend over time, a ranking, or a breakdown across categories.",
            "parameters": _schema(ChartRequest),
        },
    },
    {
        "type": "function",
        "function": {
            "name": "submit_answer",
            "description": "Submit the final answer. Call this exactly once, after you have the data.",
            "parameters": _schema(SubmitAnswerArgs),
        },
    },
]


def run_tool(ctx: ToolContext, name: str, raw_args: str | dict | None) -> dict[str, Any]:
    try:
        args = json.loads(raw_args) if isinstance(raw_args, str) else (raw_args or {})
    except json.JSONDecodeError as e:
        return {"error": f"Arguments were not valid JSON: {e}"}
    try:
        if name == "search_schema":
            a = SearchSchemaArgs.model_validate(args)
            hits = ctx.catalog.search(a.query, k=a.top_k)
            return {"tables": [h.name for h in hits], "schema": ctx.catalog.render([h.name for h in hits])}
        if name == "describe_tables":
            a = DescribeTablesArgs.model_validate(args)
            unknown = [t for t in a.tables if t not in ctx.catalog.tables]
            known = [t for t in a.tables if t in ctx.catalog.tables]
            out: dict[str, Any] = {"schema": ctx.catalog.render(known)}
            if unknown:
                out["unknown_tables"] = unknown
                out["available_tables"] = sorted(ctx.catalog.tables)
            return out
        if name == "run_sql":
            a = RunSQLArgs.model_validate(args)
            return _run_sql(ctx, a.sql)
        if name == "make_chart":
            a = ChartRequest.model_validate(args)
            last = ctx.successful_queries[-1].result if ctx.successful_queries else None
            if last is None:
                return {"error": "Run a successful query with run_sql before making a chart."}
            ctx.chart = build_chart(a, last)
            return {"ok": True, "chart_type": a.chart_type, "points": len(last.rows)}
        if name == "submit_answer":
            a = SubmitAnswerArgs.model_validate(args)
            n_ok = len(ctx.successful_queries)
            if a.query_number is not None and not (1 <= a.query_number <= n_ok):
                return {"error": f"query_number must be between 1 and {n_ok} (number of successful queries)."}
            ctx.submitted = a
            return {"ok": True}
    except ValidationError as e:
        return {
            "error": "Invalid arguments: "
            + "; ".join(f"{'.'.join(map(str, x['loc']))}: {x['msg']}" for x in e.errors())
        }
    except ChartError as e:
        return {"error": str(e)}
    return {"error": f"Unknown tool '{name}'."}


def _run_sql(ctx: ToolContext, sql: str) -> dict[str, Any]:
    try:
        result = ctx.executor.execute(sql, rewrite=ctx.sql_rewriter)
    except GuardrailError as e:
        ctx.queries.append(ExecutedQuery(sql=sql, result=None, error=f"rejected: {e}"))
        return {"error": f"Query rejected by the read-only guardrail: {e}"}
    except QueryExecutionError as e:
        ctx.queries.append(ExecutedQuery(sql=sql, result=None, error=str(e)))
        return {"error": f"Database error: {e}"}
    ctx.queries.append(ExecutedQuery(sql=sql, result=result))
    preview = result.rows[: ctx.preview_rows]
    if ctx.result_filter is not None:
        preview = ctx.result_filter(result.model_sql or result.sql, result.columns, preview)
    out: dict[str, Any] = {
        "query_number": len(ctx.successful_queries),
        "columns": result.columns,
        "row_count": result.row_count,
        "rows": preview,
    }
    if result.row_count > len(preview):
        out["note"] = f"Showing the first {len(preview)} of {result.row_count} rows."
    if result.truncated:
        out["note"] = (
            f"Result truncated at {result.row_count} rows; aggregate or filter further if you need all data."
        )
    return out
