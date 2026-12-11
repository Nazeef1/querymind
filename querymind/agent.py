"""The tool-calling loop: question -> schema retrieval -> (search / describe / run_sql / make_chart)* -> answer."""

from __future__ import annotations

import json
import logging
import time
from importlib import resources
from typing import Any

import openai
from pydantic import BaseModel, Field

from .config import Settings
from .db import SQLExecutor
from .schema_catalog import SchemaCatalog
from .telco.privacy import PiiFilter, Vault
from .tools import TOOL_SPECS, ToolContext, run_tool

log = logging.getLogger(__name__)

DIALECT_LABELS = {"postgres": "PostgreSQL", "sqlite": "SQLite", "mysql": "MySQL", "duckdb": "DuckDB"}


class StepTrace(BaseModel):
    tool: str
    arguments: dict[str, Any] | str
    ok: bool
    summary: str


class Usage(BaseModel):
    prompt_tokens: int = 0
    completion_tokens: int = 0
    llm_calls: int = 0


class AskResponse(BaseModel):
    question: str
    answer: str | None
    sql: str | None = None
    columns: list[str] = Field(default_factory=list)
    rows: list[list[Any]] = Field(default_factory=list)
    row_count: int = 0
    truncated: bool = False
    chart: dict[str, Any] | None = None
    assumptions: list[str] = Field(default_factory=list)
    follow_up_questions: list[str] = Field(default_factory=list)
    retrieved_tables: list[str] = Field(default_factory=list)
    steps: list[StepTrace] = Field(default_factory=list)
    usage: Usage = Field(default_factory=Usage)
    latency_ms: float = 0.0
    error: str | None = None
    privacy: bool = False  # identifiers were tokenized and PII hidden from the model
    tokens: dict[str, str] = Field(default_factory=dict)  # token -> identifier type
    model_view: list[dict[str, Any]] = Field(default_factory=list)  # every message the model received


def load_prompt(name: str) -> str:
    return resources.files("querymind").joinpath(f"prompts/{name}").read_text(encoding="utf-8").strip()


def load_system_template() -> str:
    return load_prompt("system.md") + "\n"


class QueryMindAgent:
    def __init__(
        self, settings: Settings, catalog: SchemaCatalog, executor: SQLExecutor, client: Any | None = None
    ):
        self.settings = settings
        self.catalog = catalog
        self.executor = executor
        self.template = load_system_template()
        if client is None:
            if not settings.llm_api_key:
                raise RuntimeError("No LLM API key configured. Set GROQ_API_KEY (or QUERYMIND_LLM_API_KEY).")
            client = openai.OpenAI(
                base_url=settings.llm_base_url,
                api_key=settings.llm_api_key,
                timeout=settings.llm_timeout_s,
                max_retries=6,  # free-tier rate limits: the SDK honours Retry-After
            )
        self.client = client
        self.privacy = settings.is_telco and settings.privacy_mode
        self.pii_filter = PiiFilter(catalog, executor.dialect) if self.privacy else None

    # ------------------------------------------------------------------ prompt
    def retrieve_tables(self, question: str) -> list[str]:
        if not self.settings.schema_retrieval:
            return list(self.catalog.tables)
        hits = [h.name for h in self.catalog.search(question, k=self.settings.schema_top_k)]
        return hits + [t for t in self.catalog.pinned if t not in hits]

    def system_prompt(self, tables: list[str]) -> str:
        dialect = DIALECT_LABELS.get(self.executor.dialect, self.executor.dialect)
        date_rule = (
            f"\n- Treat {self.settings.reference_date} as today's date for relative periods like 'last month'."
            if self.settings.reference_date
            else ""
        )
        return self.template.format(
            dialect=dialect,
            table_list=self.catalog.table_list(),
            schema=self.catalog.render(tables),
            date_rule=date_rule,
            domain_rules=self.domain_rules(),
        )

    def domain_rules(self) -> str:
        if not self.settings.is_telco:
            return ""
        rules = "\n\n" + load_prompt("telco.md")
        if self.privacy:
            rules += "\n\n" + load_prompt("telco_privacy.md")
        return rules

    # ------------------------------------------------------------------ loop
    def ask(self, question: str) -> AskResponse:
        started = time.perf_counter()
        vault = Vault() if self.privacy else None
        model_question = vault.tokenize(question) if vault else question
        tables = self.retrieve_tables(model_question)
        ctx = ToolContext(
            catalog=self.catalog, executor=self.executor, preview_rows=self.settings.preview_rows
        )
        if vault is not None and self.pii_filter is not None:
            dialect = self.executor.dialect
            ctx.sql_rewriter = lambda sql: vault.detokenize_sql(sql, dialect)
            ctx.result_filter = self.pii_filter.filter
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": self.system_prompt(tables)},
            {"role": "user", "content": model_question + (vault.legend() if vault else "")},
        ]
        usage = Usage()
        steps: list[StepTrace] = []
        error: str | None = None
        nudges = 0
        succeeded: set[tuple[str, str]] = set()  # (tool, normalized arguments) of successful calls
        max_steps = self.settings.max_agent_steps

        for step in range(max_steps):
            try:
                # on the last step the model must answer with what it has instead of exploring further
                completion = self._complete(messages, force_answer=step == max_steps - 1)
            except openai.APIError as e:
                error = f"LLM request failed: {e.__class__.__name__}: {getattr(e, 'message', e)}"
                log.exception("LLM call failed")
                break
            usage.llm_calls += 1
            if completion.usage:
                usage.prompt_tokens += completion.usage.prompt_tokens or 0
                usage.completion_tokens += completion.usage.completion_tokens or 0
            msg = completion.choices[0].message
            tool_calls = msg.tool_calls or []
            messages.append(_assistant_message(msg.content, tool_calls))

            if not tool_calls:
                nudges += 1
                if nudges > 2:
                    error = "The model stopped without calling submit_answer."
                    break
                messages.append(
                    {
                        "role": "user",
                        "content": "Continue using the tools. When you have the data, call submit_answer with the final answer.",
                    }
                )
                continue

            for call in tool_calls:
                key = (call.function.name, _normalize_args(call.function.arguments))
                if key in succeeded and call.function.name != "submit_answer":
                    # weaker models sometimes repeat a successful call in a loop; tell them to move on
                    result = {
                        "error": f"{call.function.name} already succeeded with these arguments. "
                        "Do not repeat it: call submit_answer with the final answer now."
                    }
                else:
                    result = run_tool(ctx, call.function.name, call.function.arguments)
                    if not (isinstance(result, dict) and "error" in result):
                        succeeded.add(key)
                steps.append(_trace(call.function.name, call.function.arguments, result))
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": call.id,
                        "content": json.dumps(result, default=str)[:20_000],
                    }
                )
            if ctx.submitted is not None:
                break
        else:
            error = error or f"Stopped after {self.settings.max_agent_steps} steps without a final answer."

        resp = self._build_response(question, tables, ctx, steps, usage, error, started)
        resp.model_view = messages
        resp.privacy = vault is not None
        if vault is not None:
            resp.tokens = dict(vault.types)
            if resp.answer:
                resp.answer = vault.detokenize_text(resp.answer)
            resp.assumptions = [vault.detokenize_text(a) for a in resp.assumptions]
            resp.follow_up_questions = [vault.detokenize_text(q) for q in resp.follow_up_questions]
        return resp

    def _complete(self, messages: list[dict[str, Any]], force_answer: bool = False):
        tool_choice: Any = (
            {"type": "function", "function": {"name": "submit_answer"}} if force_answer else "auto"
        )
        try:
            return self.client.chat.completions.create(
                model=self.settings.llm_model,
                messages=messages,
                tools=TOOL_SPECS,
                tool_choice=tool_choice,
                temperature=self.settings.llm_temperature,
                **self.settings.llm_extra_args(),
            )
        except openai.BadRequestError as e:
            # Some providers reject malformed output from the model itself ("tool_use_failed",
            # "failed_generation"). Ask once more with a reminder instead of failing the whole request.
            if not _is_malformed_generation(e):
                raise
            retry = [
                *messages,
                {
                    "role": "user",
                    "content": "Your last tool call was malformed. Call one tool with valid JSON arguments.",
                },
            ]
            return self.client.chat.completions.create(
                model=self.settings.llm_model,
                messages=retry,
                tools=TOOL_SPECS,
                tool_choice=tool_choice,
                temperature=self.settings.llm_temperature,
                **self.settings.llm_extra_args(),
            )

    def _build_response(
        self, question, tables, ctx: ToolContext, steps, usage, error, started
    ) -> AskResponse:
        resp = AskResponse(
            question=question,
            answer=None,
            retrieved_tables=tables,
            steps=steps,
            usage=usage,
            chart=ctx.chart,
            error=error,
        )
        ok_queries = ctx.successful_queries
        chosen = None
        if ctx.submitted is not None:
            resp.answer = ctx.submitted.answer
            resp.assumptions = ctx.submitted.assumptions
            resp.follow_up_questions = ctx.submitted.follow_up_questions
            if ok_queries:
                n = ctx.submitted.query_number or len(ok_queries)
                chosen = ok_queries[n - 1]
        elif ok_queries:
            chosen = ok_queries[-1]
        if chosen is not None and chosen.result is not None:
            resp.sql = chosen.result.sql
            resp.columns = chosen.result.columns
            resp.rows = chosen.result.rows
            resp.row_count = chosen.result.row_count
            resp.truncated = chosen.result.truncated
        resp.latency_ms = round((time.perf_counter() - started) * 1000, 1)
        return resp


def _assistant_message(content: str | None, tool_calls) -> dict[str, Any]:
    msg: dict[str, Any] = {"role": "assistant", "content": content or ""}
    if tool_calls:
        msg["tool_calls"] = [
            {
                "id": c.id,
                "type": "function",
                "function": {"name": c.function.name, "arguments": c.function.arguments},
            }
            for c in tool_calls
        ]
    return msg


_MALFORMED_MARKERS = ("tool_use_failed", "tool call validation", "failed_generation", "parsing failed")


def _is_malformed_generation(error: Exception) -> bool:
    text = str(error).lower()
    return any(marker in text for marker in _MALFORMED_MARKERS)


def _normalize_args(arguments: str | None) -> str:
    try:
        return json.dumps(json.loads(arguments or "{}"), sort_keys=True)
    except (TypeError, ValueError):
        return arguments or ""


def _trace(name: str, raw_args: Any, result: dict[str, Any]) -> StepTrace:
    try:
        args = json.loads(raw_args) if isinstance(raw_args, str) else raw_args
    except json.JSONDecodeError:
        args = raw_args
    if "error" in result:
        return StepTrace(tool=name, arguments=args, ok=False, summary=str(result["error"])[:300])
    if name == "run_sql":
        summary = f"{result.get('row_count', 0)} rows"
    elif name in ("search_schema",):
        summary = "tables: " + ", ".join(result.get("tables", []))
    elif name == "describe_tables":
        summary = "described " + ", ".join(args.get("tables", []) if isinstance(args, dict) else [])
    elif name == "make_chart":
        summary = f"{result.get('chart_type')} chart"
    else:
        summary = "ok"
    return StepTrace(tool=name, arguments=args, ok=True, summary=summary)
