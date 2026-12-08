import json

from querymind import cli
from querymind.config import get_settings


def test_eval_retrieval_cli_writes_report_and_summary(sqlite_url, tmp_path, monkeypatch, capsys):
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("QUERYMIND_DATABASE_URL", sqlite_url)
    monkeypatch.setenv("QUERYMIND_EMBEDDER", "hash")
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    get_settings.cache_clear()
    try:
        code = cli.main(["eval", "retrieval", "--k", "5", "--out", str(tmp_path)])
    finally:
        get_settings.cache_clear()
    assert code == 0
    report = json.loads((tmp_path / "retrieval_k5.json").read_text())
    assert report["questions"] >= 60
    assert "### Schema retrieval (k=5)" in summary.read_text()
    assert "all_tables_recall" in capsys.readouterr().out


def test_seed_cli(tmp_path, capsys):
    url = f"sqlite:///{(tmp_path / 'seed.sqlite').as_posix()}"
    assert cli.main(["seed", "--database-url", url, "--scale", "0.02"]) == 0
    assert "order_items" in capsys.readouterr().out


def test_agent_eval_warns_instead_of_failing_when_provider_is_unavailable(
    sqlite_url, tmp_path, monkeypatch, capsys
):
    import querymind.evals as evals

    monkeypatch.setenv("QUERYMIND_DATABASE_URL", sqlite_url)
    monkeypatch.setenv("QUERYMIND_EMBEDDER", "hash")
    monkeypatch.setenv("QUERYMIND_LLM_API_KEY", "test-key")
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    skipped = [{"id": "e01", "difficulty": "easy", "skipped": True, "correct": False}]
    monkeypatch.setattr(evals, "eval_agent", lambda *a, **k: evals.summarize(skipped))
    get_settings.cache_clear()
    try:
        code = cli.main(["eval", "agent", "--limit", "1", "--min-score", "0.7", "--out", str(tmp_path)])
    finally:
        get_settings.cache_clear()
    assert code == 0
    assert "::warning::No question could be evaluated" in capsys.readouterr().out
