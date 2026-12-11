"""Privacy mode for the agent: the LLM never sees a real identifier or a PII value.

* ``Vault`` replaces identifiers in the request with tokens (``MSISDN_1``, ``IC_1`` ...) before any LLM
  call. The model writes SQL with the tokens as string literals; after the guardrail has approved that
  SQL, ``Vault.detokenize_sql`` puts the real values back by editing string literals in the parsed tree,
  so a value can never change the shape of the query.
* ``PiiFilter`` replaces PII in query results before they go back to the model. A result column is
  PII when its value traces back (through aliases, CTEs, subqueries and unions) to a column tagged
  ``pii`` in the descriptions file. A second pass hides anything that still looks like an identifier.
  Non-PII columns stay, so the model can still check row counts and fix its own SQL.

Full results go only to the UI. Account numbers and port references are business references, not
personal identifiers, so they are not tokenized (the descriptions file does not tag them as PII either).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError
from sqlglot.optimizer.qualify import qualify
from sqlglot.optimizer.scope import Scope, build_scope

from ..guardrail import GuardrailError
from ..schema_catalog import SchemaCatalog
from .identifiers import find_identifiers

HIDDEN = "<hidden>"

TOKENIZED_TYPES = {
    "ic": ("IC", "an IC or passport number, digits and letters only (compare with norm_ic(column))"),
    "msisdn": (
        "MSISDN",
        "a mobile number in E.164 form like +60123456789 (compare with norm_msisdn(column))",
    ),
    "iccid": ("ICCID", "a SIM serial number (ICCID)"),
    "imsi": ("IMSI", "a network subscriber identity (IMSI)"),
    "imei": ("IMEI", "a handset serial number (IMEI)"),
    "legacy_id": ("LEGACY", "a legacy subscriber id like SUB123456789"),
    "email": ("EMAIL", "an email address"),
}
TOKEN_RE = re.compile(r"\b(?:IC|MSISDN|ICCID|IMSI|IMEI|LEGACY|EMAIL)_\d+\b")


@dataclass
class Vault:
    """Token <-> real value for one request. The same value always gets the same token."""

    values: dict[str, str] = field(default_factory=dict)  # token -> normalized value
    types: dict[str, str] = field(default_factory=dict)  # token -> identifier type

    def tokenize(self, text: str) -> str:
        out, pos = [], 0
        for ident in find_identifiers(text):
            if ident.type not in TOKENIZED_TYPES:
                continue
            out.append(text[pos : ident.start])
            out.append(self._token_for(ident.type, ident.value))
            pos = ident.end
        out.append(text[pos:])
        return "".join(out)

    def _token_for(self, id_type: str, value: str) -> str:
        for token, v in self.values.items():
            if v == value and self.types[token] == id_type:
                return token
        prefix = TOKENIZED_TYPES[id_type][0]
        n = 1 + sum(1 for t in self.types.values() if t == id_type)
        token = f"{prefix}_{n}"
        self.values[token] = value
        self.types[token] = id_type
        return token

    def legend(self) -> str:
        if not self.values:
            return ""
        lines = [f"- {t}: {TOKENIZED_TYPES[self.types[t]][1]}" for t in self.values]
        return (
            "\n\n(Privacy mode: identifiers in this request were replaced by tokens. Use a token as a string "
            "literal in SQL, exactly as written, and the system substitutes the real value:\n"
            + "\n".join(lines)
            + ")"
        )

    def detokenize_sql(self, sql: str, dialect: str = "postgres") -> str:
        """Replace tokens inside string literals with their values by editing the syntax tree."""
        if not TOKEN_RE.search(sql):
            return sql
        tree = sqlglot.parse_one(sql, read=dialect)
        for node in tree.find_all(exp.Column, exp.Identifier):
            if TOKEN_RE.fullmatch(node.name or ""):
                raise GuardrailError(f"Write tokens as quoted string literals, e.g. '{node.name}'.")
        for lit in list(tree.find_all(exp.Literal)):
            if not lit.is_string:
                continue
            value = lit.this

            def swap(m: re.Match) -> str:
                if m.group(0) not in self.values:
                    raise GuardrailError(
                        f"Unknown token {m.group(0)}. Only tokens from the request can be used."
                    )
                return self.values[m.group(0)]

            new = TOKEN_RE.sub(swap, value)
            if new != value:
                lit.replace(exp.Literal.string(new))
        return tree.sql(dialect=dialect)

    def detokenize_text(self, text: str) -> str:
        return TOKEN_RE.sub(lambda m: self.values.get(m.group(0), m.group(0)), text or "")


class PiiFilter:
    """Hides PII in query results before they are shown to the model."""

    def __init__(self, catalog: SchemaCatalog, dialect: str = "postgres"):
        self.dialect = dialect
        self.pii = {name.lower(): cols for name, cols in catalog.pii_columns().items()}
        self.all_pii_names = {c for cols in self.pii.values() for c in cols}
        schema: dict[str, dict[str, dict[str, str]]] = {}
        for name, table in catalog.tables.items():
            db, _, tname = name.rpartition(".")
            schema.setdefault(db or "public", {})[tname] = {c.name: "text" for c in table.columns}
        self.schema = schema

    # ------------------------------------------------------------------ which output columns are PII
    def pii_columns(self, sql: str, n_columns: int) -> list[bool]:
        try:
            tree = sqlglot.parse_one(sql, read=self.dialect)
            tree = qualify(
                tree, schema=self.schema, dialect=self.dialect, validate_qualify_columns=False, identify=False
            )
            scope = build_scope(tree)
            if scope is None:
                raise SqlglotError("no scope")
            flags = self._scope_flags(scope)
        except (SqlglotError, KeyError, ValueError, AttributeError):
            return [True] * n_columns  # cannot tell: hide everything that is not a plain count
        if len(flags) != n_columns:
            return [True] * n_columns
        return flags

    def _scope_flags(self, scope: Scope) -> list[bool]:
        expr = scope.expression
        if isinstance(expr, exp.SetOperation):
            branches = [self._scope_flags(s) for s in scope.set_operation_scopes]
            return [any(col) for col in zip(*branches, strict=False)]
        flags = []
        for proj in expr.selects:
            if (
                isinstance(proj, exp.Star)
                or proj.find(exp.Star)
                and not isinstance(proj.unalias(), exp.Count)
            ):
                flags.append(True)
                continue
            flags.append(self._expr_is_pii(proj, scope))
        return flags

    def _expr_is_pii(self, proj: exp.Expression, scope: Scope) -> bool:
        if isinstance(proj.unalias(), exp.Count):
            return False  # counting people is fine; listing them is not
        return any(self._column_is_pii(col, scope) for col in proj.find_all(exp.Column))

    def _column_is_pii(self, col: exp.Column, scope: Scope) -> bool:
        source = scope.sources.get(col.table) if col.table else None
        if isinstance(source, exp.Table):
            table = f"{source.db}.{source.name}".lower() if source.db else source.name.lower()
            return col.name in self.pii.get(table, set())
        if isinstance(source, Scope):
            inner = source.expression
            if isinstance(inner, exp.SetOperation):
                return any(self._named_output_is_pii(s, col.name) for s in source.set_operation_scopes)
            return self._named_output_is_pii(source, col.name)
        # unresolved (scalar subquery, correlated reference ...): judge by name, conservatively
        return col.name in self.all_pii_names

    def _named_output_is_pii(self, scope: Scope, name: str) -> bool:
        for proj in scope.expression.selects:
            if proj.alias_or_name == name:
                return self._expr_is_pii(proj, scope)
        return True

    # ------------------------------------------------------------------ apply
    def filter(self, sql: str, columns: list[str], rows: list[list[Any]]) -> list[list[Any]]:
        flags = self.pii_columns(sql, len(columns))
        out = []
        for row in rows:
            out.append(
                [HIDDEN if flag and v is not None else _scrub(v) for v, flag in zip(row, flags, strict=True)]
            )
        return out


def _scrub(value: Any) -> Any:
    """Second line of defence: hide identifiers that reached a non-PII column (string_agg, casts ...)."""
    if value is None or isinstance(value, bool):
        return value
    s = str(value)
    hits = [i for i in find_identifiers(s) if i.type in TOKENIZED_TYPES]
    if not hits:
        return value
    if not isinstance(value, str):
        return HIDDEN
    for ident in sorted(hits, key=lambda i: i.start, reverse=True):
        s = s[: ident.start] + HIDDEN + s[ident.end :]
    return s
