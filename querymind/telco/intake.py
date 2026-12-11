"""Ticket intake: a pasted request in, a structured request and an answer out.

The text is tokenized first, so the one LLM call that classifies it never sees a real identifier.
Known request types about one customer go to the lookup lane (no further LLM calls); anything else
goes to the agent. When the LLM is unavailable, keyword rules classify the request instead, so the
deterministic lane keeps working.
"""

from __future__ import annotations

import json
import logging
import re
from datetime import date
from typing import Literal

import openai
from pydantic import BaseModel, Field, ValidationError

from ..agent import AskResponse, QueryMindAgent
from ..config import Settings
from ..tools import _schema
from .identifiers import Identifier, classify, find_identifiers
from .lookup import LookupResult, LookupService
from .privacy import Vault

log = logging.getLogger(__name__)

RequestType = Literal[
    "customer_profile",
    "sim_swap_history",
    "porting_history",
    "billing_statement",
    "contact_history",
    "device_history",
    "other",
]

# which profile tables answer each request type (the UI highlights them)
FOCUS: dict[str, list[str]] = {
    "customer_profile": [],
    "sim_swap_history": ["network.sim_swaps", "network.sims"],
    "porting_history": ["porting.port_requests"],
    "billing_statement": ["billing.invoices", "billing.payments"],
    "contact_history": ["crm.contact_history"],
    "device_history": ["network.devices"],
}


class ExtractedRequest(BaseModel):
    request_type: RequestType = Field(
        description="customer_profile: general details of one customer. sim_swap_history, porting_history, "
        "billing_statement, contact_history, device_history: that history for one customer. other: anything "
        "else (several customers, statistics, unusual questions)."
    )
    identifiers: list[str] = Field(
        default_factory=list,
        description="Customer identifiers in the request, copied exactly: tokens like MSISDN_1 or IC_1, "
        "account numbers like ACC12345678, port references like MNP-261109-24451.",
    )
    date_from: date | None = Field(default=None, description="Start of the requested period (YYYY-MM-DD).")
    date_to: date | None = Field(default=None, description="End of the requested period (YYYY-MM-DD).")
    fields: list[str] = Field(default_factory=list, max_length=8, description="What the requester asks for.")
    summary: str = Field(description="The request in one short sentence, using the tokens.")


class IntakeResult(BaseModel):
    tokenized_text: str
    extracted: ExtractedRequest
    method: Literal["llm", "rules"]
    route: Literal["lookup", "agent", "none"]
    reason: str
    focus: list[str] = Field(default_factory=list)
    lookup: LookupResult | None = None
    ask: AskResponse | None = None
    llm_calls: int = 0


SYSTEM = """You file data requests that a mobile operator sends to its data team.
Read the request and call record_request once. Identifiers were replaced by tokens (MSISDN_1, IC_1 ...);
copy tokens, account numbers and port references exactly as written. Use ISO dates. Today is {today}.
"Last 3 months" ends today. Pick 'other' when the request is about several customers or needs analysis
rather than one customer's records."""

TOOL = {
    "type": "function",
    "function": {
        "name": "record_request",
        "description": "Record the structured request.",
        "parameters": _schema(ExtractedRequest),
    },
}

_RULES: list[tuple[str, str]] = [
    (r"sim[\s-]?(swap|replace)|esim|iccid", "sim_swap_history"),
    (r"\bport(ing|ed)?\b|mnp", "porting_history"),
    (r"bill|invoice|payment|statement|outstanding|arrears", "billing_statement"),
    (r"contact|call log|complain|interaction", "contact_history"),
    (r"device|handset|imei|phone model", "device_history"),
    (r"profile|details|subscriber info|kyc|registered", "customer_profile"),
]
_DATE = re.compile(r"\b(20\d{2}-\d{2}-\d{2})\b")


def rule_extract(tokenized: str) -> ExtractedRequest:
    low = tokenized.lower()
    rtype = next((t for pattern, t in _RULES if re.search(pattern, low)), "other")
    idents = re.findall(r"\b(?:IC|MSISDN|ICCID|IMSI|IMEI|LEGACY|EMAIL)_\d+\b", tokenized)
    idents += [i.raw for i in find_identifiers(tokenized) if i.type in ("account", "port_ref")]
    dates = sorted(date.fromisoformat(d) for d in _DATE.findall(tokenized))
    if re.search(r"how many|count|total|average|top \d+|all customers|trend", low):
        rtype = "other"
    return ExtractedRequest(
        request_type=rtype,
        identifiers=list(dict.fromkeys(idents)),
        date_from=dates[0] if dates else None,
        date_to=dates[-1] if len(dates) > 1 else None,
        summary=tokenized.strip().splitlines()[0][:200] if tokenized.strip() else "",
    )


class IntakeService:
    def __init__(self, settings: Settings, lookup: LookupService, agent: QueryMindAgent | None):
        self.settings = settings
        self.lookup = lookup
        self.agent = agent

    def extract(self, tokenized: str) -> tuple[ExtractedRequest, str, int]:
        if self.agent is None:
            return rule_extract(tokenized), "rules", 0
        extra = (
            {"reasoning_effort": self.settings.intake_reasoning_effort}
            if self.settings.llm_reasoning_effort not in (None, "", "none")
            else {"reasoning_effort": "none"}
            if self.settings.llm_reasoning_effort == "none"
            else {}
        )
        try:
            completion = self.agent.client.chat.completions.create(
                model=self.settings.llm_model,
                messages=[
                    {
                        "role": "system",
                        "content": SYSTEM.format(today=self.settings.reference_date or date.today()),
                    },
                    {"role": "user", "content": tokenized},
                ],
                tools=[TOOL],
                tool_choice={"type": "function", "function": {"name": "record_request"}},
                temperature=0,
                **extra,
            )
            call = completion.choices[0].message.tool_calls[0]
            return ExtractedRequest.model_validate(json.loads(call.function.arguments)), "llm", 1
        except (
            openai.APIError,
            ValidationError,
            json.JSONDecodeError,
            IndexError,
            TypeError,
            AttributeError,
        ) as e:
            log.warning("intake LLM call failed, using keyword rules: %s", e)
            return rule_extract(tokenized), "rules", 1

    def handle(self, text: str) -> IntakeResult:
        vault = Vault()
        tokenized = vault.tokenize(text)
        extracted, method, calls = self.extract(tokenized + vault.legend())
        # identifiers back to real values (never trust the model with them: only tokens from the vault count)
        idents: list[Identifier] = []
        for ref in extracted.identifiers:
            if ref in vault.values:
                idents.append(Identifier(vault.types[ref], vault.values[ref], ref))
            elif ref in text:
                idents += classify(ref)
        result = IntakeResult(
            tokenized_text=tokenized,
            extracted=extracted,
            method=method,
            route="none",
            reason="",
            llm_calls=calls,
            focus=FOCUS.get(extracted.request_type, []),
        )
        if extracted.request_type != "other" and idents:
            matches = {c for c, _ in self.lookup.resolve(idents)}
            if len(matches) == 1:
                result.route, result.reason = (
                    "lookup",
                    f"Known request type '{extracted.request_type}' for one customer.",
                )
                result.lookup = self.lookup.lookup(
                    customer_id=matches.pop(), date_from=extracted.date_from, date_to=extracted.date_to
                )
                result.lookup.query = idents[0].raw
                return result
            if not matches:
                result.route, result.reason = (
                    "lookup",
                    "Known request type, but no customer has that identifier.",
                )
                result.lookup = LookupResult(query=idents[0].raw, status="not_found", message=result.reason)
                return result
            result.reason = f"The identifiers point to {len(matches)} different customers; "
        if self.agent is None:
            result.reason += "This needs the agent, but the LLM is not configured."
            return result
        result.route = "agent"
        result.reason += (
            "Unusual request: answered by the agent."
            if extracted.request_type == "other"
            else "Sent to the agent."
        )
        result.ask = self.agent.ask(text)
        result.llm_calls += result.ask.usage.llm_calls
        return result
