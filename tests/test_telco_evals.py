from datetime import date

from querymind.config import PROJECT_ROOT
from querymind.embeddings import HashingEmbedder
from querymind.evals import eval_retrieval, load_benchmark
from querymind.guardrail import tables_in_query
from querymind.schema_catalog import SchemaCatalog
from querymind.telco.evals import eval_identity, eval_latency
from querymind.telco.hub import make_hub_engine, sqlite_urls


def test_identity_matching_scores(telco_dir):
    engine = make_hub_engine(sqlite_urls(telco_dir.path)["hub"])
    report = eval_identity(engine, telco_dir.data)
    engine.dispose()
    assert report["links"]["precision"] == 1.0
    assert report["links"]["recall"] > 0.99
    assert report["duplicates"]["precision"] == 1.0
    # the planted IC typo on a duplicate record is the one pair the index cannot merge
    assert report["duplicates"]["merged_pairs"] == report["duplicates"]["true_pairs"] - 1
    base = report["exact_match_baseline"]
    assert base["network sim -> billing line (number)"]["exact"] == 0.0
    assert base["network sim -> billing line (number)"]["normalized"] == 1.0


def test_lookup_latency_eval(telco_dir):
    engine = make_hub_engine(sqlite_urls(telco_dir.path)["hub"])
    report = eval_latency(engine, date(2026, 11, 30), n=18)
    engine.dispose()
    assert report["lookups"] == 18 and report["p95_ms"] >= report["p50_ms"] > 0
    assert set(report["status"]) <= {"found", "ambiguous"}


def test_identity_index_is_always_in_the_prompt(telco_dir):
    engine = make_hub_engine(sqlite_urls(telco_dir.path)["hub"])
    cat = SchemaCatalog.from_engine(engine, PROJECT_ROOT / "data" / "telco_descriptions.yaml")
    engine.dispose()
    assert cat.pinned == ["identity.customer_identity"]
    cat.build_index(HashingEmbedder())
    items = load_benchmark(PROJECT_ROOT / "evals" / "telco_benchmark.yaml")
    report = eval_retrieval(cat, items, k=1)
    assert not any("identity.customer_identity" in m["missing"] for m in report["misses"])


def test_telco_benchmark_only_uses_catalog_tables(telco_dir):
    engine = make_hub_engine(sqlite_urls(telco_dir.path)["hub"])
    cat = SchemaCatalog.from_engine(
        engine, PROJECT_ROOT / "data" / "telco_descriptions.yaml", sample_values=False
    )
    engine.dispose()
    items = load_benchmark(PROJECT_ROOT / "evals" / "telco_benchmark.yaml")
    assert len(items) >= 35
    for item in items:
        assert tables_in_query(item.sql) <= set(cat.tables), item.id
