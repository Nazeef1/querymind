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
        descriptions: dict = {}
        if descriptions_path and Path(descriptions_path).exists():
            descriptions = (yaml.safe_load(Path(descriptions_path).read_text(encoding="utf-8")) or {}).get(
                "tables", {}
            )

        insp = inspect(engine)
        names = include_tables or sorted(insp.get_table_names())
        tables: dict[str, TableInfo] = {}
        with engine.connect() as conn:
            for tname in names:
                tdesc = descriptions.get(tname, {}) or {}
                col_desc = tdesc.get("columns", {}) or {}
                pk = set(insp.get_pk_constraint(tname).get("constrained_columns") or [])
                fks = {}
                for fk in insp.get_foreign_keys(tname):
                    for local, remote in zip(fk["constrained_columns"], fk["referred_columns"], strict=False):
                        fks[local] = f"{fk['referred_table']}.{remote}"
                cols = []
                for c in insp.get_columns(tname):
                    col = ColumnInfo(
                        name=c["name"],
                        type=str(c["type"]),
                        nullable=bool(c.get("nullable", True)),
                        primary_key=c["name"] in pk,
                        foreign_key=fks.get(c["name"]),
                        description=str(col_desc.get(c["name"], "") or ""),
                    )
                    if (
                        sample_values
                        and isinstance(c["type"], String | Text)
                        and not col.primary_key
                        and not any(s in col.name for s in SKIP_SAMPLE_COLUMNS)
                    ):
                        col.values = _distinct_values(conn, tname, col.name)
                    cols.append(col)
                row_count = conn.execute(text(f'SELECT COUNT(*) FROM "{tname}"')).scalar()
                tables[tname] = TableInfo(
                    name=tname,
                    description=str(tdesc.get("description", "") or "").strip(),
                    columns=cols,
                    row_count=row_count,
                )
        return cls(tables=tables)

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

    def related_tables(self, names: list[str]) -> list[str]:
        """Tables directly linked by a foreign key to any of ``names`` (in either direction)."""
        wanted = set(names)
        related: set[str] = set()
        for t in self.tables.values():
            for c in t.columns:
                if not c.foreign_key:
                    continue
                target = c.foreign_key.split(".")[0]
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


def _distinct_values(conn, table: str, column: str) -> list[str] | None:
    rows = conn.execute(
        text(
            f'SELECT DISTINCT "{column}" FROM "{table}" WHERE "{column}" IS NOT NULL LIMIT {MAX_ENUM_VALUES + 1}'
        )
    ).fetchall()
    if len(rows) > MAX_ENUM_VALUES:
        return None
    return sorted(str(r[0]) for r in rows)
