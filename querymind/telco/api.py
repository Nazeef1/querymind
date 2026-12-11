"""HTTP endpoints of the telco demo.

Every endpoint that touches customer data needs a ticket reference (purpose limitation) and an
operator, and writes an audit event. Results leave the server masked; the raw result stays in a
short-lived server-side cache, and ``/api/reveal`` returns it only with a logged reason and the same
ticket reference. There is no real authentication: the operator comes from a dropdown, and the UI says so.
"""

from __future__ import annotations

import time
import uuid
from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import date
from threading import Lock
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field, field_validator

from ..agent import AskResponse
from .audit import OPERATORS, AuditLog
from .identifiers import mask_text
from .intake import IntakeService
from .lookup import LookupResult, LookupService, mask_identifier, mask_result, mask_value
from .privacy import PiiFilter

TICKET_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9_\-/.]{2,39}$"
RESULT_TTL_S = 30 * 60


@dataclass
class TelcoServices:
    lookup: LookupService
    intake: IntakeService
    audit: AuditLog
    pii: dict[str, set[str]]
    pii_filter: PiiFilter
    results: ResultCache = field(default_factory=lambda: ResultCache())
    examples: dict[str, str] | None = None


class ResultCache:
    """Raw results kept on the server so they can be revealed later without running the query again."""

    def __init__(self, max_items: int = 300):
        self._items: OrderedDict[str, tuple[float, str, Any]] = OrderedDict()
        self.max_items = max_items
        self._lock = Lock()

    def put(self, ticket_ref: str, value: Any) -> str:
        key = uuid.uuid4().hex
        with self._lock:
            self._items[key] = (time.monotonic(), ticket_ref.upper(), value)
            while len(self._items) > self.max_items:
                self._items.popitem(last=False)
        return key

    def get(self, key: str, ticket_ref: str) -> Any | None:
        with self._lock:
            item = self._items.get(key)
        if item is None or time.monotonic() - item[0] > RESULT_TTL_S or item[1] != ticket_ref.upper():
            return None
        return item[2]


# ------------------------------------------------------------------------------ request bodies


class Context(BaseModel):
    ticket_ref: str = Field(pattern=TICKET_PATTERN, description="Ticket this access is for.")
    operator: str

    @field_validator("operator")
    @classmethod
    def _known_operator(cls, v: str) -> str:
        if v not in OPERATORS:
            raise ValueError(f"unknown operator; one of {OPERATORS}")
        return v


class LookupRequest(Context):
    identifier: str | None = Field(default=None, max_length=60)
    customer_id: int | None = None
    date_from: date | None = None
    date_to: date | None = None


class TelcoAskRequest(Context):
    question: str = Field(min_length=3, max_length=2000)


class IntakeRequest(Context):
    text: str = Field(min_length=5, max_length=4000)


class RevealRequest(Context):
    result_id: str
    reason: str = Field(min_length=8, max_length=300)


# ------------------------------------------------------------------------------ masking of agent answers


def mask_ask(resp: AskResponse, pii_filter: PiiFilter) -> AskResponse:
    """What the UI shows by default: PII columns and identifiers in text masked."""
    r = resp.model_copy(deep=True)
    if r.columns:
        flags = pii_filter.pii_columns(r.sql or "", len(r.columns))
        r.rows = [
            [mask_value(c, v) if f else _mask_cell(v) for c, v, f in zip(r.columns, row, flags, strict=True)]
            for row in r.rows
        ]
    r.answer = mask_text(r.answer)
    r.sql = mask_text(r.sql)
    r.assumptions = [mask_text(a) or "" for a in r.assumptions]
    r.follow_up_questions = [mask_text(q) or "" for q in r.follow_up_questions]
    r.question = mask_text(r.question) or ""
    if r.chart and r.columns and any(flags):
        r.chart = None  # the chart would carry PII values; it comes back with a reveal
    if not r.privacy:  # privacy off (benchmarks): the model saw raw values, mask them for display
        r.model_view = [{**m, "content": mask_text(m.get("content"))} for m in r.model_view]
    return r


def _mask_cell(v: Any) -> Any:
    return mask_text(v) if isinstance(v, str) else v


def _token_summary(resp: AskResponse | None) -> str | None:
    if not resp or not resp.tokens:
        return None
    return ", ".join(f"{t} ({k})" for t, k in resp.tokens.items())


def _lookup_identifiers(result: LookupResult) -> str | None:
    if not result.query:
        return None
    kind = result.detected[0] if result.detected else "identifier"
    return f"{kind} {mask_identifier(kind, result.query)}"


# ------------------------------------------------------------------------------ routes


def telco_router() -> APIRouter:
    router = APIRouter()

    def telco(request: Request) -> TelcoServices:
        t = request.app.state.services.telco
        if t is None:
            raise HTTPException(status_code=404, detail="Telco domain is not enabled")
        return t

    @router.get("/api/telco/meta")
    def meta(request: Request):
        s = request.app.state.services
        t = telco(request)
        if t.examples is None:
            t.examples = t.lookup.examples()
        return {
            "examples": t.examples,
            "operators": OPERATORS,
            "reference_date": s.settings.reference_date,
            "privacy_mode": s.settings.privacy_mode,
            "llm": "ready" if s.agent else f"disabled: {s.agent_error}",
            "model": s.settings.llm_model,
            "auth_note": "Demo only: there is no login, the operator is chosen from a list.",
        }

    @router.post("/api/lookup")
    async def lookup(body: LookupRequest, request: Request):
        t = telco(request)
        if not body.identifier and body.customer_id is None:
            raise HTTPException(status_code=422, detail="Give an identifier or a customer_id")
        result = await run_in_threadpool(
            t.lookup.lookup, body.identifier, body.customer_id, body.date_from, body.date_to
        )
        t.audit.record(
            operator=body.operator,
            ticket_ref=body.ticket_ref,
            lane="lookup",
            action=f"lookup:{result.status}",
            identifiers=_lookup_identifiers(result),
            sql_text=result.sql_log() or None,
            row_count=result.row_count(),
            duration_ms=result.elapsed_ms,
            detail=f"customer {result.profile.customer_id}" if result.profile else result.message,
        )
        return {"result_id": t.results.put(body.ticket_ref, result), "result": mask_result(result, t.pii)}

    @router.post("/api/ask")
    async def ask(body: TelcoAskRequest, request: Request):
        s = request.app.state.services
        t = telco(request)
        if s.agent is None:
            raise HTTPException(status_code=503, detail=s.agent_error or "LLM is not configured")
        resp: AskResponse = await run_in_threadpool(s.agent.ask, body.question.strip())
        _audit_ask(t, body, resp, action="ask")
        return {"result_id": t.results.put(body.ticket_ref, resp), "result": mask_ask(resp, t.pii_filter)}

    @router.post("/api/intake")
    async def intake(body: IntakeRequest, request: Request):
        t = telco(request)
        result = await run_in_threadpool(t.intake.handle, body.text)
        t.audit.record(
            operator=body.operator,
            ticket_ref=body.ticket_ref,
            lane="intake",
            action=f"intake:{result.extracted.request_type}->{result.route}",
            identifiers=", ".join(result.extracted.identifiers) or None,
            detail=f"{result.method}: {result.extracted.summary}",
        )
        payload: dict[str, Any] = {"result": result.model_copy(update={"lookup": None, "ask": None})}
        if result.lookup is not None:
            t.audit.record(
                operator=body.operator,
                ticket_ref=body.ticket_ref,
                lane="lookup",
                action=f"lookup:{result.lookup.status}",
                identifiers=", ".join(result.extracted.identifiers) or None,
                sql_text=result.lookup.sql_log() or None,
                row_count=result.lookup.row_count(),
                duration_ms=result.lookup.elapsed_ms,
                detail="from intake",
            )
            payload["result_id"] = t.results.put(body.ticket_ref, result.lookup)
            payload["lookup"] = mask_result(result.lookup, t.pii)
        if result.ask is not None:
            _audit_ask(t, body, result.ask, action="ask (from intake)")
            payload["result_id"] = t.results.put(body.ticket_ref, result.ask)
            payload["ask"] = mask_ask(result.ask, t.pii_filter)
        return payload

    @router.post("/api/reveal")
    def reveal(body: RevealRequest, request: Request):
        t = telco(request)
        value = t.results.get(body.result_id, body.ticket_ref)
        if value is None:
            raise HTTPException(
                status_code=404, detail="Result not found or expired, or it belongs to another ticket."
            )
        kind = "lookup" if isinstance(value, LookupResult) else "ask"
        ident = _lookup_identifiers(value) if kind == "lookup" else _token_summary(value)
        t.audit.record(
            operator=body.operator,
            ticket_ref=body.ticket_ref,
            lane="reveal",
            action=f"reveal:{kind}",
            identifiers=ident,
            row_count=value.row_count() if kind == "lookup" else value.row_count,
            reason=body.reason,
        )
        return {"kind": kind, "result": value}

    @router.get("/api/audit")
    def audit(
        request: Request,
        operator: str,
        ticket_ref: str | None = None,
        filter_operator: str | None = None,
        lane: str | None = None,
        limit: int = 200,
    ):
        t = telco(request)
        if operator not in OPERATORS:
            raise HTTPException(status_code=422, detail="unknown operator")
        rows = t.audit.search(
            ticket_ref=ticket_ref, operator=filter_operator, lane=lane, limit=min(limit, 500)
        )
        t.audit.record(
            operator=operator,
            ticket_ref=ticket_ref,
            lane="audit",
            action="audit:view",
            row_count=len(rows),
            detail=f"filters ticket={ticket_ref or '*'} operator={filter_operator or '*'} lane={lane or '*'}",
        )
        return {"events": rows}

    @router.get("/api/systems")
    def systems(request: Request):
        s = request.app.state.services
        groups: dict[str, list[dict]] = {}
        for name, table in s.catalog.tables.items():
            schema, _, tname = name.partition(".")
            groups.setdefault(schema, []).append(
                {
                    "name": name,
                    "table": tname,
                    "description": table.description,
                    "row_count": table.row_count,
                    "columns": [
                        {
                            "name": c.name,
                            "type": c.type,
                            "description": c.description,
                            "pii": c.pii,
                            "links": c.links,
                        }
                        for c in table.columns
                    ],
                }
            )
        return {"systems": [{"schema": k, "tables": v} for k, v in groups.items()]}

    @router.get("/api/systems/search")
    def where_is(request: Request, q: str, k: int = 8):
        """'Where is X stored?' by semantic search over column descriptions. No LLM involved."""
        s = request.app.state.services
        if len(q.strip()) < 2:
            raise HTTPException(status_code=422, detail="query too short")
        return {"query": q, "matches": s.catalog.search_columns(q, k=min(k, 20))}

    return router


def _audit_ask(t: TelcoServices, body: Context, resp: AskResponse, action: str) -> None:
    sqls = [
        q for q in (step.arguments for step in resp.steps if step.tool == "run_sql") if isinstance(q, dict)
    ]
    t.audit.record(
        operator=body.operator,
        ticket_ref=body.ticket_ref,
        lane="ask",
        action=action + (":error" if resp.error else ""),
        identifiers=_token_summary(resp),
        # the SQL the model wrote: tokens, not values (privacy mode); masked otherwise
        sql_text="\n;\n".join(mask_text(q.get("sql", "")) or "" for q in sqls) or None,
        row_count=resp.row_count,
        duration_ms=resp.latency_ms,
        detail=f"{resp.usage.llm_calls} LLM calls, privacy {'on' if resp.privacy else 'off'}",
    )
