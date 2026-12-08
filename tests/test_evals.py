from conftest import FakeLLM

from querymind.cli import DEFAULT_BENCHMARK
from querymind.db import QueryResult, SQLExecutor
from querymind.evals import eval_agent, eval_retrieval, load_benchmark, results_match
from querymind.guardrail import check_sql
from querymind.sample_db import metadata
from querymind.service import build_services


def r(columns, rows):
    return QueryResult(sql="", columns=columns, rows=rows, row_count=len(rows), truncated=False, elapsed_ms=0)


def test_results_match_ignores_order_names_and_extra_columns():
    gold = r(["channel", "count"], [["web", 3], ["mobile", 2]])
    assert results_match(gold, r(["n", "ch"], [[2, "mobile"], [3, "web"]]))
    assert results_match(gold, r(["ch", "n", "share"], [["web", 3, 0.6], ["mobile", 2, 0.4]]))
    assert results_match(r(["x"], [[1.004]]), r(["y"], [["1.0"]]))
    assert results_match(r(["d"], [["2025-01-01"]]), r(["d"], [["2025-01-01T00:00:00"]]))


def test_results_match_rejects_differences():
    gold = r(["channel", "count"], [["web", 3], ["mobile", 2]])
    assert not results_match(gold, r(["ch", "n"], [["web", 2], ["mobile", 3]]))  # values swapped
    assert not results_match(gold, r(["ch"], [["web"], ["mobile"]]))  # missing column
    assert not results_match(gold, r(["ch", "n"], [["web", 3]]))  # missing row
    assert not results_match(r(["a", "b"], [[1, 2], [2, 1]]), r(["a", "b"], [[1, 2], [1, 2]]))


def test_benchmark_file_is_valid():
    items = load_benchmark(DEFAULT_BENCHMARK)
    assert len(items) >= 60
    assert {i.difficulty for i in items} == {"easy", "medium", "hard"}
    tables = set(metadata.tables)
    for item in items:
        check_sql(item.sql, dialect="postgres", allowed_tables=tables)


def test_retrieval_eval_runs(settings):
    services = build_services(settings)
    report = eval_retrieval(services.catalog, load_benchmark(DEFAULT_BENCHMARK), k=4)
    assert 0 < report["all_tables_recall"] <= 1
    assert report["questions"] >= 60


def test_agent_eval_scores_correct_and_wrong_answers(settings):
    script = [
        {"tools": [("run_sql", {"sql": "SELECT COUNT(*) AS customers FROM customers"})]},
        {"tools": [("submit_answer", {"answer": "ok"})]},
        {"tools": [("run_sql", {"sql": "SELECT COUNT(*) FROM orders"})]},
        {"tools": [("submit_answer", {"answer": "wrong"})]},
    ]
    services = build_services(settings, client=FakeLLM(script))
    items = [i for i in load_benchmark(DEFAULT_BENCHMARK) if i.id in ("e01", "e02")]
    report = eval_agent(services.agent, SQLExecutor(services.engine, max_rows=10_000), items)
    assert [rec["correct"] for rec in report["records"]] == [True, False]
    assert report["execution_accuracy"] == 0.5


def test_provider_errors_are_skipped_not_scored():
    from querymind.evals import is_provider_error, summarize

    assert is_provider_error("LLM request failed: RateLimitError: Error code: 429 - tokens per day")
    assert not is_provider_error("LLM request failed: BadRequestError: invalid tool call")
    assert not is_provider_error("agent stopped after 10 steps")
    base = {"latency_s": 1.0, "llm_calls": 2, "prompt_tokens": 100}
    records = [
        {"id": "a", "difficulty": "easy", "correct": True, "skipped": False, **base},
        {"id": "b", "difficulty": "easy", "correct": False, "skipped": False, **base},
        {"id": "c", "difficulty": "hard", "correct": False, "skipped": True, **base},
    ]
    report = summarize(records)
    assert report["questions"] == 2 and report["skipped_provider_errors"] == 1
    assert report["execution_accuracy"] == 0.5 and "hard" not in report["by_difficulty"]
    assert len(report["records"]) == 3
