"""Schema introspection + embedding-based retrieval of the tables relevant to a question."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import yaml
from sqlalchemy import Engine, String, Text, inspect, text

from .embeddings import Embedder

log = logging.getLogger(__name__)

MAX_ENUM_VALUES = 15
SKIP_SAMPLE_COLUMNS = ("email", "name", "comment", "sku", "first_name", "last_name", "full_name")


@dataclass
class ColumnInfo:
    name: str
    type: str
    nullable: bool
    primary_key: bool = False
    foreign_key: str | None = None  # "table.column"
    description: str = ""
    values: list[str] | None = None  # distinct values for low-cardinality text columns
    pii: bool = False  # identifies a person: never sampled, hidden from the model in privacy mode
    links: list[str] = field(default_factory=list)  # documented joins without a foreign key

    def render(self) -> str:
        parts = [f"  {self.name} {self.type}"]
        if self.primary_key:
            parts.append("PRIMARY KEY")
        if self.foreign_key:
            parts.append(f"REFERENCES {self.foreign_key}")
        if not self.nullable and not self.primary_key:
            parts.append("NOT NULL")
        line = " ".join(parts)
        notes = []
        if self.description:
            notes.append(self.description)
        if self.pii:
            notes.append("PII")
        if self.links:
            notes.append("LINKS " + ", ".join(self.links))
        if self.values:
            notes.append("values: " + ", ".join(f"'{v}'" for v in self.values))
        return f"{line}  -- {' | '.join(notes)}" if notes else line


@dataclass
class TableInfo:
    name: str
    description: str
    columns: list[ColumnInfo]
    row_count: int | None = None

    def render(self) -> str:
        header = f"TABLE {self.name}"
        if self.row_count is not None:
            header += f" ({self.row_count:,} rows)"
        lines = [header]
        if self.description:
            lines.append(f"  -- {self.description}")
        lines.extend(c.render() for c in self.columns)
        return "\n".join(lines)

    def summary(self) -> str:
        return f"{self.name}: {self.description}" if self.description else self.name

    def doc(self) -> str:
        cols = "; ".join(f"{c.name} {c.description}".strip() for c in self.columns)
        return f"Table {self.name}. {self.description} Columns: {cols}"


@dataclass
class RetrievedTable:
    name: str
    score: float


@dataclass
class SchemaCatalog:
    tables: dict[str, TableInfo]
    pinned: list[str] = field(default_factory=list)  # always in the prompt, whatever retrieval returns
    _embedder: Embedder | None = field(default=None, repr=False)
    _table_matrix: np.ndarray | None = field(default=None, repr=False)
    _column_matrix: np.ndarray | None = field(default=None, repr=False)
    _column_owner: list[str] = field(default_factory=list, repr=False)

    # ------------------------------------------------------------------ construction
    @classmethod
    def from_engine(
        cls,
        engine: Engine,
        descriptions_path: Path | None = None,
        sample_values: bool = True,
        include_tables: list[str] | None = None,
    ) -> SchemaCatalog:
        """Introspect the database and merge in the business descriptions.

        Without a ``schemas:`` list in the descriptions file, the default schema is read and tables keep
        their bare names. With one, every table, foreign table and (materialized) view of those schemas is
        read and named ``schema.table``.
        """
        raw: dict = {}
        if descriptions_path and Path(descriptions_path).exists():
            raw = yaml.safe_load(Path(descriptions_path).read_text(encoding="utf-8")) or {}
        descriptions: dict = raw.get("tables", {}) or {}
        schemas: list[str] | None = raw.get("schemas")
        links = _parse_joins(raw.get("joins") or [])

        insp = inspect(engine)
        if include_tables:
            names = list(include_tables)
        elif schemas:
            names = [f"{schema}.{t}" for schema in schemas for t in sorted(_relations(insp, schema))]
        else:
            names = sorted(insp.get_table_names())
        tables: dict[str, TableInfo] = {}
        with engine.connect() as conn:
            for qualified in names:
                schema, tname = qualified.split(".", 1) if "." in qualified else (None, qualified)
                tdesc = descriptions.get(qualified, {}) or {}
                col_desc = tdesc.get("columns", {}) or {}
                pk = set(
                    _safe({}, insp.get_pk_constraint, tname, schema=schema).get("constrained_columns") or []
                )
                fks = {}
                for fk in _safe([], insp.get_foreign_keys, tname, schema=schema):
                    target = (
                        f"{fk.get('referred_schema') or schema}.{fk['referred_table']}"
                        if schema
                        else fk["referred_table"]
                    )
                    for local, remote in zip(fk["constrained_columns"], fk["referred_columns"], strict=False):
                        fks[local] = f"{target}.{remote}"
                cols = []
                for c in insp.get_columns(tname, schema=schema):
                    meta = col_desc.get(c["name"], "")
                    if not isinstance(meta, dict):
                        meta = {"description": meta}
                    col = ColumnInfo(
                        name=c["name"],
                        type=str(c["type"]),
                        nullable=bool(c.get("nullable", True)),
                        primary_key=c["name"] in pk,
                        foreign_key=fks.get(c["name"]),
                        description=str(meta.get("description", "") or "").strip(),
                        pii=bool(meta.get("pii", False)),
                        links=links.get(f"{qualified}.{c['name']}", []),
                    )
                    if (
                        sample_values
                        and isinstance(c["type"], String | Text)
                        and not col.primary_key
                        and not col.pii
                        and not any(s in col.name for s in SKIP_SAMPLE_COLUMNS)
                    ):
                        col.values = _distinct_values(conn, _quote(schema, tname), col.name)
                    cols.append(col)
                row_count = conn.execute(text(f"SELECT COUNT(*) FROM {_quote(schema, tname)}")).scalar()
                tables[qualified] = TableInfo(
                    name=qualified,
                    description=str(tdesc.get("description", "") or "").strip(),
                    columns=cols,
                    row_count=row_count,
                )
        pinned = [t for t in raw.get("always_include") or [] if t in tables]
        return cls(tables=tables, pinned=pinned)

    @property
    def schemas(self) -> set[str]:
        return {n.split(".", 1)[0] for n in self.tables if "." in n}

    def column(self, qualified_column: str) -> ColumnInfo | None:
        table, _, col = qualified_column.rpartition(".")
        t = self.tables.get(table)
        return next((c for c in t.columns if c.name == col), None) if t else None

    def pii_columns(self) -> dict[str, set[str]]:
        """Table name -> names of its PII columns."""
        return {n: {c.name for c in t.columns if c.pii} for n, t in self.tables.items()}

    # ------------------------------------------------------------------ retrieval
    def build_index(self, embedder: Embedder) -> None:
        self._embedder = embedder
        names = list(self.tables)
        self._table_matrix = embedder.embed_documents([self.tables[n].doc() for n in names])
        col_docs, owners = [], []
        for n in names:
            for c in self.tables[n].columns:
                col_docs.append(f"{n}.{c.name}: {c.description}".strip())
                owners.append(n)
        self._column_matrix = embedder.embed_documents(col_docs)
        self._column_owner = owners

    def search(self, query: str, k: int = 4) -> list[RetrievedTable]:
        if self._embedder is None or self._table_matrix is None or self._column_matrix is None:
            raise RuntimeError("call build_index() before search()")
        q = self._embedder.embed_query(query)
        names = list(self.tables)
        table_sims = self._table_matrix @ q
        col_sims = self._column_matrix @ q
        best_col = dict.fromkeys(names, -1.0)
        for owner, s in zip(self._column_owner, col_sims, strict=True):
            best_col[owner] = max(best_col[owner], float(s))
        scored = [
            RetrievedTable(name=n, score=0.6 * float(table_sims[i]) + 0.4 * best_col[n])
            for i, n in enumerate(names)
        ]
        scored.sort(key=lambda r: r.score, reverse=True)
        return scored[:k]

    def search_columns(self, query: str, k: int = 8) -> list[dict]:
        """Best-matching columns for a description ("where is the SIM serial stored?")."""
        if self._embedder is None or self._column_matrix is None:
            raise RuntimeError("call build_index() before search_columns()")
        q = self._embedder.embed_query(query)
        sims = self._column_matrix @ q
        pairs = [(t, c) for t in self.tables for c in self.tables[t].columns]
        order = np.argsort(-sims)[:k]
        return [
            {
                "table": pairs[i][0],
                "column": pairs[i][1].name,
                "description": pairs[i][1].description,
                "pii": pairs[i][1].pii,
                "score": round(float(sims[i]), 3),
            }
            for i in order
        ]

    def related_tables(self, names: list[str]) -> list[str]:
        """Tables directly linked by a foreign key to any of ``names`` (in either direction)."""
        wanted = set(names)
        related: set[str] = set()
        for t in self.tables.values():
            for c in t.columns:
                targets = [c.foreign_key] if c.foreign_key else []
                targets += [link.split(" ")[0] for link in c.links]
                for ref in targets:
                    target = ref.rsplit(".", 1)[0]
                    if target not in self.tables:
                        continue
                    if t.name in wanted and target not in wanted:
                        related.add(target)
                    elif target in wanted and t.name not in wanted:
                        related.add(t.name)
        return sorted(related)

    # ------------------------------------------------------------------ rendering
    def render(self, names: list[str] | None = None) -> str:
        names = names or list(self.tables)
        return "\n\n".join(self.tables[n].render() for n in names if n in self.tables)

    def table_list(self) -> str:
        return "\n".join(f"- {t.summary()}" for t in self.tables.values())


def _quote(schema: str | None, table: str) -> str:
    return f'"{schema}"."{table}"' if schema else f'"{table}"'


def _safe(default, fn, *args, **kwargs):
    """Foreign tables and views have no keys; some dialects raise instead of returning nothing."""
    try:
        return fn(*args, **kwargs) or default
    except Exception:  # noqa: BLE001
        return default


def _relations(insp, schema: str) -> list[str]:
    names = set(insp.get_table_names(schema=schema))
    names |= set(_safe([], insp.get_view_names, schema=schema))
    for getter in ("get_foreign_table_names", "get_materialized_view_names"):
        if hasattr(insp, getter):
            names |= set(_safe([], getattr(insp, getter), schema=schema))
    return sorted(names)


def _parse_joins(joins: list[dict]) -> dict[str, list[str]]:
    """``{left, right, via}`` entries -> column -> rendered links, recorded on both sides."""
    out: dict[str, list[str]] = {}
    for j in joins:
        via = f" via {j['via']}()" if j.get("via") else ""
        out.setdefault(j["left"], []).append(f"{j['right']}{via}")
        out.setdefault(j["right"], []).append(f"{j['left']}{via}")
    return out


def _distinct_values(conn, quoted_table: str, column: str) -> list[str] | None:
    rows = conn.execute(
        text(
            f'SELECT DISTINCT "{column}" FROM {quoted_table} WHERE "{column}" IS NOT NULL LIMIT {MAX_ENUM_VALUES + 1}'
        )
    ).fetchall()
    if len(rows) > MAX_ENUM_VALUES:
        return None
    return sorted(str(r[0]) for r in rows)
