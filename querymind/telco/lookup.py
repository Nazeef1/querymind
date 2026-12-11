"""Lookup lane: identifier in, one customer profile out, with no LLM involved.

1. ``classify`` works out what was typed (IC, mobile number in any format, account, ICCID ...).
2. ``identity.customer_identity`` turns it into a canonical customer and every identifier of that
   customer *as each source system stores it*.
3. A fixed set of parameterized queries per system filters on those stored values, so each filter
   reaches the source database as a plain equality (no normalizing function in the way).
4. Python derives the flags (SIM swap shortly before a port-out, overdue balance ...) and a timeline.

Each section of the profile says which system it came from and how long its queries took.
"""

from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any

from pydantic import BaseModel, Field
from sqlalchemy import Engine, bindparam, text

from ..db import to_jsonable
from .identifiers import (
    Identifier,
    classify,
    mask_email,
    mask_generic,
    mask_ic,
    mask_msisdn,
    mask_name,
    norm_msisdn,
)

SYSTEM_LABELS = {"crm": "CRM", "billing": "Billing", "network": "Network", "porting": "Porting"}


# ------------------------------------------------------------------------------ models


class QueryInfo(BaseModel):
    name: str
    sql: str
    row_count: int
    elapsed_ms: float


class Section(BaseModel):
    system: str
    label: str
    elapsed_ms: float
    tables: dict[str, list[dict[str, Any]]]  # "crm.customers" -> rows
    queries: list[QueryInfo]


class TimelineEvent(BaseModel):
    at: str
    system: str
    kind: str
    summary: str
    line: str | None = None  # mobile number the event is about (masked in the UI)


class Flag(BaseModel):
    severity: str  # high | medium | info
    title: str
    detail: str
    line: str | None = None


class IdentifierInfo(BaseModel):
    type: str
    value: str
    systems: list[str]


class Candidate(BaseModel):
    customer_id: int
    name: str | None
    matched_on: str


class Profile(BaseModel):
    customer_id: int
    crm_ids: list[int]
    identifiers: list[IdentifierInfo]
    sections: list[Section]
    timeline: list[TimelineEvent]
    flags: list[Flag]


class LookupResult(BaseModel):
    query: str
    detected: list[str] = Field(default_factory=list)  # identifier types the input could be
    status: str  # found | not_found | ambiguous | invalid
    message: str | None = None
    candidates: list[Candidate] = Field(default_factory=list)
    profile: Profile | None = None
    elapsed_ms: float = 0.0
    masked: bool = False

    def sql_log(self) -> str:
        if not self.profile:
            return ""
        return "\n".join(f"-- {q.name}\n{q.sql}" for s in self.profile.sections for q in s.queries)

    def row_count(self) -> int:
        if not self.profile:
            return 0
        return sum(len(rows) for s in self.profile.sections for rows in s.tables.values())


# ------------------------------------------------------------------------------ queries

RESOLVE_SQL = (
    "SELECT DISTINCT customer_id, id_type FROM identity.customer_identity "
    "WHERE id_type = :id_type AND id_value = :id_value"
)
IDENTIFIERS_SQL = (
    "SELECT id_type, id_value, source_system, source_column, source_value "
    "FROM identity.customer_identity WHERE customer_id = :customer_id"
)
CANDIDATE_SQL = "SELECT customer_id, full_name FROM crm.customers WHERE customer_id IN :ids"

# system -> [(table, sql, parameter it filters on)]
QUERIES: dict[str, list[tuple[str, str, str]]] = {
    "crm": [
        (
            "crm.customers",
            "SELECT customer_id, full_name, ic_number, date_of_birth, gender, nationality, email, mobile_no, "
            "address_line, city, state, postcode, customer_since, status "
            "FROM crm.customers WHERE customer_id IN :crm_ids ORDER BY customer_id",
            "crm_ids",
        ),
        (
            "crm.contact_history",
            "SELECT contact_at, channel, reason, outcome, notes, agent_id, customer_id "
            "FROM crm.contact_history WHERE customer_id IN :crm_ids ORDER BY contact_at DESC LIMIT 50",
            "crm_ids",
        ),
        (
            "crm.consents",
            "SELECT consent_type, granted, recorded_at, customer_id "
            "FROM crm.consents WHERE customer_id IN :crm_ids ORDER BY customer_id, consent_type",
            "crm_ids",
        ),
    ],
    "billing": [
        (
            "billing.accounts",
            "SELECT account_no, account_type, status, credit_class, opened_on, account_name, id_no "
            "FROM billing.accounts WHERE account_no IN :accounts ORDER BY opened_on",
            "accounts",
        ),
        (
            "billing.subscriptions",
            "SELECT s.service_no, s.account_no, s.plan_code, p.plan_name, s.start_date, s.end_date, s.status "
            "FROM billing.subscriptions s JOIN billing.plans p ON p.plan_code = s.plan_code "
            "WHERE s.account_no IN :accounts ORDER BY s.start_date",
            "accounts",
        ),
        (
            "billing.invoices",
            "SELECT invoice_no, account_no, bill_period, due_date, amount_due, amount_paid, status "
            "FROM billing.invoices WHERE account_no IN :accounts ORDER BY bill_period DESC, account_no",
            "accounts",
        ),
        (
            "billing.payments",
            "SELECT paid_at, account_no, invoice_no, amount, method, payment_type "
            "FROM billing.payments WHERE account_no IN :accounts ORDER BY paid_at DESC LIMIT 20",
            "accounts",
        ),
    ],
    "network": [
        (
            "network.sims",
            "SELECT msisdn, iccid, imsi, sim_type, status, activated_at, deactivated_at "
            "FROM network.sims WHERE msisdn IN :network_msisdns ORDER BY activated_at DESC",
            "network_msisdns",
        ),
        (
            "network.sim_swaps",
            "SELECT swapped_at, msisdn, old_iccid, new_iccid, channel, reason, store_code "
            "FROM network.sim_swaps WHERE msisdn IN :network_msisdns ORDER BY swapped_at DESC",
            "network_msisdns",
        ),
        (
            "network.devices",
            "SELECT msisdn, imei, brand, model, first_seen, last_seen "
            "FROM network.devices WHERE msisdn IN :network_msisdns ORDER BY last_seen DESC",
            "network_msisdns",
        ),
        (
            "network.activations",
            "SELECT activated_at, msisdn, iccid, activation_type, dealer_code "
            "FROM network.activations WHERE msisdn IN :network_msisdns ORDER BY activated_at DESC",
            "network_msisdns",
        ),
    ],
    "porting": [
        (
            "porting.port_requests",
            "SELECT port_ref, msisdn, direction, donor_operator, recipient_operator, status, rejection_reason, "
            "requested_at, completed_at, subscriber_id_no, legacy_subscriber_id "
            "FROM porting.port_requests WHERE msisdn IN :porting_msisdns ORDER BY requested_at DESC",
            "porting_msisdns",
        ),
    ],
}


def _expanding(sql: str):
    stmt = text(sql)
    names = [
        p for p in ("crm_ids", "accounts", "network_msisdns", "porting_msisdns", "ids") if f":{p}" in sql
    ]
    return stmt.bindparams(*(bindparam(n, expanding=True) for n in names))


# ------------------------------------------------------------------------------ service


class LookupService:
    def __init__(self, engine: Engine, reference_date: date, statement_timeout_ms: int = 10_000):
        self.engine = engine
        self.reference_date = reference_date
        self.statement_timeout_ms = statement_timeout_ms
        self.parallel = engine.dialect.name != "sqlite"

    def _rows(self, conn, sql: str, params: dict) -> list[dict[str, Any]]:
        result = conn.execute(_expanding(sql), params)
        return [dict(r._mapping) for r in result]

    def _connect(self):
        conn = self.engine.connect()
        if self.engine.dialect.name == "postgresql":
            conn.exec_driver_sql("SET TRANSACTION READ ONLY")
            conn.exec_driver_sql(f"SET LOCAL statement_timeout = {int(self.statement_timeout_ms)}")
        return conn

    def examples(self) -> dict[str, str]:
        """One identifier per planted story, found in the data (for the demo's "Try" buttons)."""
        out: dict[str, str] = {}
        with self._connect() as conn:
            swaps = self._rows(conn, "SELECT msisdn, swapped_at FROM network.sim_swaps", {})
            ports = self._rows(
                conn,
                "SELECT msisdn, requested_at FROM porting.port_requests WHERE direction = 'port_out' "
                "ORDER BY requested_at DESC",
                {},
            )
            port_at = {}
            for p in map(_typed, ports):
                port_at.setdefault(norm_msisdn(p["msisdn"]), []).append(p["requested_at"])
            for s in sorted(map(_typed, swaps), key=lambda s: s["swapped_at"], reverse=True):
                gaps = [t - s["swapped_at"] for t in port_at.get(norm_msisdn(s["msisdn"]), [])]
                if any(timedelta(0) < g <= timedelta(hours=48) for g in gaps):
                    e164 = norm_msisdn(s["msisdn"])
                    out["sim_swap_port_out"] = "0" + e164[3:]  # as a caller would say it: 0123456789
                    break
            rejected = self._rows(
                conn,
                "SELECT i.source_value FROM identity.customer_identity i JOIN identity.customer_identity p "
                "ON p.customer_id = i.customer_id WHERE p.id_type = 'port_ref' AND i.source_column = "
                "'customers.ic_number' AND p.id_value IN (SELECT port_ref FROM porting.port_requests "
                "WHERE rejection_reason = 'outstanding_balance') ORDER BY i.source_value",
                {},
            )
            if rejected:
                out["port_out_unpaid"] = rejected[0]["source_value"]
                acct = self._rows(
                    conn,
                    "SELECT a.id_value FROM identity.customer_identity a JOIN identity.customer_identity i "
                    "ON i.customer_id = a.customer_id WHERE i.source_value = :ic AND a.id_type = 'account' "
                    "ORDER BY a.id_value",
                    {"ic": rejected[0]["source_value"]},
                )
                if acct:
                    out["account"] = acct[0]["id_value"]
            dup = self._rows(
                conn,
                "SELECT id_value FROM identity.customer_identity WHERE id_type = 'crm_customer_id' "
                "AND id_value <> CAST(customer_id AS VARCHAR(20)) ORDER BY id_value",
                {},
            )
            if dup:
                out["duplicate_crm"] = dup[0]["id_value"]
            port = self._rows(
                conn,
                "SELECT msisdn FROM porting.port_requests WHERE status = 'completed' ORDER BY port_ref",
                {},
            )
            if port:
                out["porting_format"] = port[0]["msisdn"]
            conn.rollback()
        return out

    def resolve(self, candidates: list[Identifier]) -> list[tuple[int, str]]:
        found: dict[int, str] = {}
        with self._connect() as conn:
            for ident in candidates:
                for r in self._rows(conn, RESOLVE_SQL, {"id_type": ident.type, "id_value": ident.value}):
                    found.setdefault(int(r["customer_id"]), r["id_type"])
            conn.rollback()
        return sorted(found.items())

    def lookup(
        self,
        identifier: str | None = None,
        customer_id: int | None = None,
        date_from: date | None = None,
        date_to: date | None = None,
    ) -> LookupResult:
        started = time.perf_counter()
        query = (identifier or str(customer_id or "")).strip()
        if customer_id is None:
            candidates = classify(identifier or "")
            detected = [c.type for c in candidates]
            if not candidates:
                return LookupResult(
                    query=query,
                    status="invalid",
                    message="Not a recognised identifier. Try an IC, mobile number, account number (ACC...), "
                    "ICCID, IMSI, IMEI, port reference (MNP-...) or legacy id (SUB...).",
                    elapsed_ms=_ms(started),
                )
            matches = self.resolve(candidates)
            if not matches:
                return LookupResult(
                    query=query,
                    detected=detected,
                    status="not_found",
                    message=f"No customer has this {' or '.join(detected)} in any system.",
                    elapsed_ms=_ms(started),
                )
            if len(matches) > 1:
                with self._connect() as conn:
                    names = {
                        int(r["customer_id"]): r["full_name"]
                        for r in self._rows(conn, CANDIDATE_SQL, {"ids": [m[0] for m in matches]})
                    }
                    conn.rollback()
                return LookupResult(
                    query=query,
                    detected=detected,
                    status="ambiguous",
                    message=f"{len(matches)} customers match. Pick one.",
                    candidates=[
                        Candidate(customer_id=c, name=names.get(c), matched_on=t) for c, t in matches
                    ],
                    elapsed_ms=_ms(started),
                )
            customer_id = matches[0][0]
        else:
            detected = ["crm_customer_id"]

        profile = self._profile(int(customer_id), date_from, date_to)
        if profile is None:
            return LookupResult(query=query, detected=detected, status="not_found", elapsed_ms=_ms(started))
        return LookupResult(
            query=query, detected=detected, status="found", profile=profile, elapsed_ms=_ms(started)
        )

    # ------------------------------------------------------------------ profile
    def _profile(self, customer_id: int, date_from: date | None, date_to: date | None) -> Profile | None:
        with self._connect() as conn:
            id_rows = self._rows(conn, IDENTIFIERS_SQL, {"customer_id": customer_id})
            conn.rollback()
        if not id_rows:
            return None
        params = {
            "crm_ids": sorted({int(r["source_value"]) for r in id_rows if r["id_type"] == "crm_customer_id"}),
            "accounts": sorted(
                {r["source_value"] for r in id_rows if r["source_column"] == "accounts.account_no"}
            ),
            "network_msisdns": sorted(
                {r["source_value"] for r in id_rows if r["source_column"] == "sims.msisdn"}
            ),
            "porting_msisdns": sorted(
                {r["source_value"] for r in id_rows if r["source_column"] == "port_requests.msisdn"}
            ),
        }
        if self.parallel:
            with ThreadPoolExecutor(max_workers=len(QUERIES)) as pool:
                sections = list(pool.map(lambda s: self._section(s, params), QUERIES))
        else:
            sections = [self._section(s, params) for s in QUERIES]

        identifiers: dict[tuple[str, str], set[str]] = {}
        for r in id_rows:
            identifiers.setdefault((r["id_type"], r["id_value"]), set()).add(r["source_system"])
        tables = {name: rows for s in sections for name, rows in s.tables.items()}
        flags = self._flags(tables, params["crm_ids"])
        timeline = _timeline(tables)
        if date_from or date_to:
            _filter_dates(sections, timeline, date_from, date_to)
            timeline = [e for e in timeline if _in_range(e.at, date_from, date_to)]
        for s in sections:
            s.tables = {
                n: [{k: to_jsonable(v) for k, v in row.items()} for row in rows]
                for n, rows in s.tables.items()
            }
        return Profile(
            customer_id=customer_id,
            crm_ids=params["crm_ids"],
            identifiers=[
                IdentifierInfo(type=t, value=v, systems=sorted(systems))
                for (t, v), systems in sorted(identifiers.items())
            ],
            sections=sections,
            timeline=timeline,
            flags=flags,
        )

    def _section(self, system: str, params: dict) -> Section:
        started = time.perf_counter()
        tables: dict[str, list[dict]] = {}
        queries: list[QueryInfo] = []
        with self._connect() as conn:
            for name, sql, param in QUERIES[system]:
                t0 = time.perf_counter()
                rows = self._rows(conn, sql, {param: params[param]}) if params[param] else []
                tables[name] = [_typed(r) for r in rows]
                queries.append(QueryInfo(name=name, sql=sql, row_count=len(rows), elapsed_ms=_ms(t0)))
            conn.rollback()
        return Section(
            system=system,
            label=SYSTEM_LABELS[system],
            elapsed_ms=_ms(started),
            tables=tables,
            queries=queries,
        )

    def _flags(self, t: dict[str, list[dict]], crm_ids: list[int]) -> list[Flag]:
        flags: list[Flag] = []
        ports = t.get("porting.port_requests", [])
        for swap in t.get("network.sim_swaps", []):
            line = norm_msisdn(swap["msisdn"])
            for port in ports:
                if port["direction"] != "port_out" or norm_msisdn(port["msisdn"]) != line:
                    continue
                gap = port["requested_at"] - swap["swapped_at"]
                if timedelta(0) < gap <= timedelta(hours=48):
                    hours = gap.total_seconds() / 3600
                    flags.append(
                        Flag(
                            severity="high",
                            title="SIM swap followed by port-out",
                            detail=f"SIM swapped ({swap['reason']}, {swap['channel']}) on "
                            f"{swap['swapped_at']:%d %b %Y %H:%M}, port-out to {port['recipient_operator']} "
                            f"requested {hours:.0f} h later ({port['status']}). Known SIM-swap fraud pattern.",
                            line=line,
                        )
                    )
        overdue = [
            i
            for i in t.get("billing.invoices", [])
            if i["status"] != "paid" and i["due_date"] < self.reference_date
        ]
        if overdue:
            total = sum(i["amount_due"] - i["amount_paid"] for i in overdue)
            accounts = sorted({i["account_no"] for i in overdue})
            flags.append(
                Flag(
                    severity="medium",
                    title=f"Overdue balance RM {total:,.2f}",
                    detail=f"{len(overdue)} overdue invoice(s) on {', '.join(accounts)}, oldest due "
                    f"{min(i['due_date'] for i in overdue):%d %b %Y}.",
                )
            )
        for port in ports:
            if port["status"] == "rejected":
                flags.append(
                    Flag(
                        severity="medium" if port["rejection_reason"] == "outstanding_balance" else "info",
                        title=f"Port-out rejected: {port['rejection_reason'].replace('_', ' ')}",
                        detail=f"{port['port_ref']} to {port['recipient_operator']} on "
                        f"{port['requested_at']:%d %b %Y}.",
                        line=norm_msisdn(port["msisdn"]),
                    )
                )
        if len(crm_ids) > 1:
            flags.append(
                Flag(
                    severity="info",
                    title=f"{len(crm_ids)} CRM records for one person",
                    detail=f"CRM ids {', '.join(map(str, crm_ids))} share the same IC; shown together.",
                )
            )
        return flags


# ------------------------------------------------------------------------------ helpers

_DATE_COLUMNS = {
    "date_of_birth",
    "customer_since",
    "opened_on",
    "start_date",
    "end_date",
    "bill_period",
    "due_date",
}
_TIME_COLUMNS = {
    "contact_at", "recorded_at", "paid_at", "activated_at", "deactivated_at", "swapped_at", "first_seen",
    "last_seen", "requested_at", "completed_at",
}  # fmt: skip
_MONEY_COLUMNS = {"amount_due", "amount_paid", "amount"}


def _typed(row: dict[str, Any]) -> dict[str, Any]:
    """SQLite returns dates and money as text or float; make both backends look the same."""
    out = {}
    for k, v in row.items():
        if isinstance(v, str) and k in _TIME_COLUMNS:
            v = datetime.fromisoformat(v)
        elif isinstance(v, str) and k in _DATE_COLUMNS:
            v = date.fromisoformat(v[:10])
        elif k in _MONEY_COLUMNS and v is not None and not isinstance(v, Decimal):
            v = Decimal(str(v)).quantize(Decimal("0.01"))
        out[k] = v
    return out


def _timeline(t: dict[str, list[dict]]) -> list[TimelineEvent]:
    ev: list[TimelineEvent] = []

    def add(at, system, kind, summary, line=None):
        if at is not None:
            ev.append(TimelineEvent(at=to_jsonable(at), system=system, kind=kind, summary=summary, line=line))

    for c in t.get("crm.contact_history", []):
        add(
            c["contact_at"],
            "crm",
            "contact",
            f"{c['channel'].replace('_', ' ')}: {c['reason'].replace('_', ' ')}. {c['notes']}",
        )
    for a in t.get("billing.accounts", []):
        add(
            a["opened_on"],
            "billing",
            "account",
            f"{a['account_type'].title()} account {a['account_no']} opened",
        )
    for s in t.get("billing.subscriptions", []):
        line = norm_msisdn(s["service_no"])
        add(s["start_date"], "billing", "line", f"Line started on {s['plan_name']}", line)
        if s["end_date"]:
            add(s["end_date"], "billing", "line", f"Line ended ({s['status'].replace('_', ' ')})", line)
    for p in t.get("billing.payments", []):
        add(p["paid_at"], "billing", "payment", f"Payment RM {p['amount']:,.2f} via {p['method']}")
    for s in t.get("network.sim_swaps", []):
        add(
            s["swapped_at"],
            "network",
            "sim_swap",
            f"SIM swap ({s['reason']}, {s['channel']})",
            norm_msisdn(s["msisdn"]),
        )
    for a in t.get("network.activations", []):
        if a["activation_type"] != "sim_swap":
            add(
                a["activated_at"],
                "network",
                "activation",
                f"Activated ({a['activation_type'].replace('_', ' ')})",
                norm_msisdn(a["msisdn"]),
            )
    for d in t.get("network.devices", []):
        add(
            d["first_seen"],
            "network",
            "device",
            f"New handset seen: {d['brand']} {d['model']}",
            norm_msisdn(d["msisdn"]),
        )
    for p in t.get("porting.port_requests", []):
        what = (
            "Port-out to " + p["recipient_operator"]
            if p["direction"] == "port_out"
            else "Port-in from " + p["donor_operator"]
        )
        reason = f" ({p['rejection_reason'].replace('_', ' ')})" if p["rejection_reason"] else ""
        add(
            p["requested_at"],
            "porting",
            "port",
            f"{what} requested: {p['status']}{reason}",
            norm_msisdn(p["msisdn"]),
        )
        if p["completed_at"]:
            add(p["completed_at"], "porting", "port", f"{what} completed", norm_msisdn(p["msisdn"]))
    ev.sort(key=lambda e: e.at, reverse=True)
    return ev[:80]


def _in_range(value: str, date_from: date | None, date_to: date | None) -> bool:
    d = value[:10]
    return (not date_from or d >= date_from.isoformat()) and (not date_to or d <= date_to.isoformat())


def _filter_dates(sections: list[Section], timeline, date_from, date_to) -> None:
    """Keep only event rows inside the requested period (reference data such as accounts stays)."""
    event_column = {
        "crm.contact_history": "contact_at",
        "billing.invoices": "bill_period",
        "billing.payments": "paid_at",
        "network.sim_swaps": "swapped_at",
        "network.activations": "activated_at",
        "porting.port_requests": "requested_at",
    }
    for s in sections:
        for name, col in event_column.items():
            if name in s.tables:
                s.tables[name] = [r for r in s.tables[name] if _in_range(str(r[col]), date_from, date_to)]


def _ms(started: float) -> float:
    return round((time.perf_counter() - started) * 1000, 1)


# ------------------------------------------------------------------------------ masking

_COLUMN_MASKS = {
    "full_name": mask_name,
    "account_name": mask_name,
    "name": mask_name,
    "ic_number": mask_ic,
    "id_no": mask_ic,
    "subscriber_id_no": mask_ic,
    "mobile_no": mask_msisdn,
    "service_no": mask_msisdn,
    "msisdn": mask_msisdn,
    "line": mask_msisdn,
    "email": mask_email,
    "date_of_birth": lambda v: f"{str(v)[:4]}-**-**" if v else v,
    "address_line": lambda v: "****" if v else v,
}
_TYPE_MASKS = {"ic": mask_ic, "msisdn": mask_msisdn, "email": mask_email}


def mask_value(column: str, value: Any) -> Any:
    if value is None:
        return None
    return _COLUMN_MASKS.get(column, mask_generic)(value)


def mask_identifier(id_type: str, value: str) -> str:
    if id_type in ("account", "crm_customer_id", "port_ref"):
        return value
    return _TYPE_MASKS.get(id_type, mask_generic)(value)


def mask_result(result: LookupResult, pii: dict[str, set[str]]) -> LookupResult:
    """Copy of ``result`` with every PII value masked (what the UI shows until someone reveals it)."""
    r = result.model_copy(deep=True)
    r.masked = True
    if r.query:
        r.query = mask_identifier(r.detected[0], r.query) if r.detected else mask_generic(r.query)
    for c in r.candidates:
        c.name = mask_name(c.name)
    if r.profile is None:
        return r
    p = r.profile
    for ident in p.identifiers:
        ident.value = mask_identifier(ident.type, ident.value)
    for s in p.sections:
        for name, rows in s.tables.items():
            cols = pii.get(name, set())
            for row in rows:
                for col in cols & row.keys():
                    row[col] = mask_value(col, row[col])
    for item in [*p.timeline, *p.flags]:
        if item.line:
            item.line = mask_msisdn(item.line)
    return r
