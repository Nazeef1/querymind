"""Benchmark harness.

* ``validate_gold``      - every gold query runs and returns rows (no LLM, runs in CI on every push).
* ``eval_retrieval``     - does schema retrieval surface every table the gold query needs? (no LLM)
* ``eval_agent``         - execution accuracy: run the agent, execute its SQL and the gold SQL, compare results.
"""

from __future__ import annotations

import itertools
import json
import time
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import yaml

from .agent import QueryMindAgent
from .db import QueryResult, SQLExecutor
from .guardrail import tables_in_query
from .schema_catalog import SchemaCatalog

PROVIDER_ERRORS = ("RateLimitError", "APIConnectionError", "APITimeoutError", "InternalServerError")
MAX_CONSECUTIVE_PROVIDER_ERRORS = 3


def is_provider_error(error: str | None) -> bool:
    """True for failures of the LLM provider (rate limits, outages) rather than of the agent.
    Such questions are reported as skipped instead of being scored as wrong answers."""
    return bool(error) and error.startswith("LLM request failed") and any(e in error for e in PROVIDER_ERRORS)


@dataclass
class BenchmarkItem:
    id: str
    question: str
    sql: str
    difficulty: str = "medium"
    tags: list[str] = field(default_factory=list)


def load_benchmark(path: str | Path) -> list[BenchmarkItem]:
    raw = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    items = [
        BenchmarkItem(**{k: v for k, v in q.items() if k in BenchmarkItem.__dataclass_fields__})
        for q in raw["questions"]
    ]
    ids = [i.id for i in items]
    dupes = [k for k, v in Counter(ids).items() if v > 1]
    if dupes:
        raise ValueError(f"duplicate benchmark ids: {dupes}")
    return items


# ---------------------------------------------------------------------------------------------
# Result comparison
# ---------------------------------------------------------------------------------------------


def _norm(v: Any) -> Any:
    if isinstance(v, bool):
        return int(v)
    if isinstance(v, int | float):
        return round(float(v), 2)
    if isinstance(v, str):
        s = v.strip()
        try:
            return round(float(s), 2)
        except ValueError:
            pass
        # treat '2024-01-01T00:00:00' and '2024-01-01' as the same day
        if len(s) >= 19 and s[10] == "T" and s.endswith("00:00:00"):
            return s[:10]
        return s.casefold()
    return v


def results_match(gold: QueryResult, pred: QueryResult) -> bool:
    """Execution match, insensitive to row order, column order, column names and extra predicted columns.

    Each gold column must map to a distinct predicted column so that the multiset of projected rows
    is identical. Numbers are compared after rounding to 2 decimals.
    """
    if len(gold.rows) != len(pred.rows):
        return False
    if not gold.rows:
        return True
    g_cols = [[_norm(r[i]) for r in gold.rows] for i in range(len(gold.columns))]
    p_cols = [[_norm(r[i]) for r in pred.rows] for i in range(len(pred.columns))]
    if len(p_cols) < len(g_cols):
        return False

    def key(col):
        return sorted(col, key=repr)

    p_keys = [key(c) for c in p_cols]
    candidates = []
    for gc in g_cols:
        gk = key(gc)
        cands = [j for j, pk in enumerate(p_keys) if pk == gk]
        if not cands:
            return False
        candidates.append(cands)

    gold_rows = Counter(zip(*g_cols, strict=True))
    for combo in itertools.islice(itertools.product(*candidates), 5000):
        if len(set(combo)) != len(combo):
            continue
        pred_rows = Counter(zip(*(p_cols[j] for j in combo), strict=True))
        if pred_rows == gold_rows:
            return True
    return False


# ---------------------------------------------------------------------------------------------
# Evals
# ---------------------------------------------------------------------------------------------


def validate_gold(executor: SQLExecutor, items: list[BenchmarkItem]) -> list[dict[str, Any]]:
    problems = []
    for item in items:
        try:
            res = executor.execute(item.sql)
            if res.row_count == 0:
                problems.append({"id": item.id, "problem": "gold query returned no rows"})
            elif res.truncated:
                problems.append({"id": item.id, "problem": "gold query result truncated"})
        except Exception as e:  # noqa: BLE001
            problems.append({"id": item.id, "problem": str(e)})
    return problems


def eval_retrieval(
    catalog: SchemaCatalog, items: list[BenchmarkItem], k: int, dialect: str = "postgres"
) -> dict[str, Any]:
    full_hits, table_recalls, misses = 0, [], []
    for item in items:
        gold_tables = tables_in_query(item.sql, dialect=dialect)
        retrieved = {h.name for h in catalog.search(item.question, k=k)} | set(catalog.pinned)
        found = gold_tables & retrieved
        table_recalls.append(len(found) / len(gold_tables))
        if found == gold_tables:
            full_hits += 1
        else:
            misses.append({"id": item.id, "missing": sorted(gold_tables - retrieved)})
    n = len(items)
    return {
        "k": k,
        "questions": n,
        "all_tables_recall": round(full_hits / n, 4),
        "mean_table_recall": round(sum(table_recalls) / n, 4),
        "misses": misses,
    }


def eval_agent(
    agent: QueryMindAgent,
    gold_executor: SQLExecutor,
    items: list[BenchmarkItem],
    sleep_s: float = 0.0,
) -> dict[str, Any]:
    records = []
    consecutive_provider_errors = 0
    for item in items:
        if consecutive_provider_errors >= MAX_CONSECUTIVE_PROVIDER_ERRORS:
            print(f"[SKIP] {item.id}: provider keeps failing (rate limit or outage)", flush=True)
            records.append({"id": item.id, "difficulty": item.difficulty, "skipped": True, "correct": False})
            continue
        t0 = time.perf_counter()
        resp = agent.ask(item.question)
        rec: dict[str, Any] = {
            "id": item.id,
            "difficulty": item.difficulty,
            "question": item.question,
            "gold_sql": item.sql,
            "pred_sql": resp.sql,
            "error": resp.error,
            "steps": len(resp.steps),
            "llm_calls": resp.usage.llm_calls,
            "prompt_tokens": resp.usage.prompt_tokens,
            "completion_tokens": resp.usage.completion_tokens,
            "latency_s": round(time.perf_counter() - t0, 2),
            "correct": False,
            "skipped": False,
        }
        if is_provider_error(resp.error):
            rec["skipped"] = True
            consecutive_provider_errors += 1
            records.append(rec)
            print(f"[SKIP] {item.id}: {resp.error[:160]}", flush=True)
            continue
        consecutive_provider_errors = 0
        if resp.sql:
            try:
                gold = gold_executor.execute(item.sql)
                pred = gold_executor.execute(resp.sql)
                rec["correct"] = results_match(gold, pred)
            except Exception as e:  # noqa: BLE001
                rec["error"] = f"comparison failed: {e}"
        records.append(rec)
        print(f"[{'PASS' if rec['correct'] else 'FAIL'}] {item.id}: {item.question}", flush=True)
        if sleep_s:
            time.sleep(sleep_s)
    return summarize(records)


def summarize(records: list[dict[str, Any]]) -> dict[str, Any]:
    """Metrics over the questions that were actually answered; provider failures are only counted."""
    all_records = records
    records = [r for r in all_records if not r.get("skipped")]
    n = len(records)
    by_diff: dict[str, list[bool]] = defaultdict(list)
    for r in records:
        by_diff[r["difficulty"]].append(r["correct"])
    return {
        "questions": n,
        "skipped_provider_errors": len(all_records) - n,
        "execution_accuracy": round(sum(r["correct"] for r in records) / n, 4) if n else 0.0,
        "by_difficulty": {
            d: {"n": len(v), "accuracy": round(sum(v) / len(v), 4)} for d, v in sorted(by_diff.items())
        },
        "avg_latency_s": round(sum(r["latency_s"] for r in records) / n, 2) if n else 0.0,
        "avg_llm_calls": round(sum(r["llm_calls"] for r in records) / n, 2) if n else 0.0,
        "avg_prompt_tokens": round(sum(r["prompt_tokens"] for r in records) / n) if n else 0,
        "records": all_records,
    }


def write_report(report: dict[str, Any], out_dir: str | Path, name: str) -> Path:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    path = out / f"{name}.json"
    path.write_text(
        json.dumps(
            report, indent=2, default=lambda o: asdict(o) if hasattr(o, "__dataclass_fields__") else str(o)
        )
    )
    return path
