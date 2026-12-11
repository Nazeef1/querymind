"""Command line interface: ``querymind seed | ask | serve | eval``."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from .config import PROJECT_ROOT, get_settings

DEFAULT_BENCHMARK = PROJECT_ROOT / "evals" / "benchmark.yaml"
TELCO_BENCHMARK = PROJECT_ROOT / "evals" / "telco_benchmark.yaml"


def cmd_seed(args) -> int:
    from .db import make_engine
    from .sample_db import create_and_seed

    url = args.database_url or get_settings().database_url
    counts = create_and_seed(make_engine(url), scale=args.scale, seed=args.seed, reader_role=args.reader_role)
    for table, n in counts.items():
        print(f"{table:<22}{n:>8,}")
    return 0


def cmd_telco_seed(args) -> int:
    from .telco import hub

    if args.sqlite:
        data = hub.seed_sqlite(args.sqlite, scale=args.scale, seed=args.seed)
        urls = hub.sqlite_urls(args.sqlite)
    else:
        admin = args.admin_url or os.environ.get("QUERYMIND_ADMIN_URL")
        if not admin:
            print("Pass --admin-url (a superuser URL) or --sqlite DIR.", file=sys.stderr)
            return 2
        data = hub.seed_postgres(admin, scale=args.scale, seed=args.seed, fdw_host=args.fdw_host)
        urls = hub.postgres_urls(admin)
    for table, n in data.counts().items():
        print(f"{table:<28}{n:>8,}")
    print("\nSettings for the telco API (.env):")
    print("QUERYMIND_DOMAIN=telco")
    print(f"QUERYMIND_DATABASE_URL={urls['hub']}")
    print(f"QUERYMIND_AUDIT_WRITE_URL={urls['audit_write']}")
    print(f"QUERYMIND_AUDIT_READ_URL={urls['audit_read']}")
    return 0


def cmd_telco_stories(args) -> int:
    from .telco.generator import generate

    data = generate(scale=args.scale, seed=args.seed)
    for name, items in data.stories.items():
        print(f"\n{name} ({len(items)})")
        for item in items[: args.limit]:
            print("  " + json.dumps({k: v for k, v in item.items() if k != "person"}, default=str))
    return 0


def cmd_ask(args) -> int:
    from .service import build_services

    services = build_services(get_settings())
    if services.agent is None:
        print(services.agent_error, file=sys.stderr)
        return 2
    resp = services.agent.ask(args.question)
    if args.json:
        print(resp.model_dump_json(indent=2))
        return 0 if resp.error is None else 1
    print(f"\nRetrieved tables: {', '.join(resp.retrieved_tables)}")
    for step in resp.steps:
        print(f"  {'+' if step.ok else 'x'} {step.tool}: {step.summary}")
    if resp.sql:
        print(f"\nSQL:\n{resp.sql}\n")
    if resp.columns:
        print(" | ".join(resp.columns))
        for row in resp.rows[:20]:
            print(" | ".join(str(v) for v in row))
        if resp.row_count > 20:
            print(f"... {resp.row_count - 20} more rows")
    print(f"\nAnswer: {resp.answer}" if resp.answer else f"\nError: {resp.error}")
    return 0 if resp.error is None else 1


def cmd_serve(args) -> int:
    import uvicorn

    uvicorn.run("querymind.api:app", host=args.host, port=args.port, reload=args.reload)
    return 0


def cmd_eval(args) -> int:
    from .db import SQLExecutor
    from .evals import eval_agent, eval_retrieval, load_benchmark, validate_gold, write_report
    from .service import build_services

    settings = get_settings()
    if args.no_retrieval:
        settings = settings.model_copy(update={"schema_retrieval": False})
    if args.privacy:
        settings = settings.model_copy(update={"privacy_mode": args.privacy == "on"})
    if args.kind in ("identity", "latency"):
        return _telco_eval(args, settings)
    items = load_benchmark(args.benchmark or (TELCO_BENCHMARK if settings.is_telco else DEFAULT_BENCHMARK))
    if args.per_level:
        # balanced subset: the first N questions of each difficulty (cheaper runs on rate-limited keys)
        seen: dict[str, int] = {}
        subset = []
        for item in items:
            seen[item.difficulty] = seen.get(item.difficulty, 0) + 1
            if seen[item.difficulty] <= args.per_level:
                subset.append(item)
        items = subset
    if args.limit:
        items = items[: args.limit]
    services = build_services(settings)
    gold_exec = SQLExecutor(
        services.engine,
        max_rows=20_000,
        statement_timeout_ms=60_000,
        allowed_tables=set(services.catalog.tables),
    )

    if args.kind == "gold":
        problems = validate_gold(gold_exec, items)
        print(f"{len(items) - len(problems)}/{len(items)} gold queries OK")
        for p in problems:
            print(f"  {p['id']}: {p['problem']}")
        return 1 if problems else 0

    if args.kind == "retrieval":
        report = eval_retrieval(
            services.catalog, items, k=args.k or settings.schema_top_k, dialect=services.executor.dialect
        )
        print(json.dumps({k: v for k, v in report.items() if k != "misses"}, indent=2))
        for m in report["misses"]:
            print(f"  miss {m['id']}: {m['missing']}")
        path = write_report(report, args.out, f"retrieval_k{report['k']}")
        print(f"report: {path}")
        _step_summary(
            [
                f"### Schema retrieval (k={report['k']})",
                "",
                "| metric | value |",
                "|---|---|",
                f"| questions | {report['questions']} |",
                f"| all gold tables retrieved | {report['all_tables_recall']:.1%} |",
                f"| mean table recall | {report['mean_table_recall']:.1%} |",
            ]
        )
        if args.min_score is not None and report["all_tables_recall"] < args.min_score:
            print(f"FAILED: all-tables recall {report['all_tables_recall']} < {args.min_score}")
            return 1
        return 0

    if services.agent is None:
        print(services.agent_error, file=sys.stderr)
        return 2
    report = eval_agent(services.agent, gold_exec, items, sleep_s=args.sleep)
    report["config"] = {
        "model": settings.llm_model,
        "schema_retrieval": settings.schema_retrieval,
        "schema_top_k": settings.schema_top_k,
        "embedder": settings.embedder,
    }
    if settings.is_telco:
        report["config"]["privacy_mode"] = settings.privacy_mode
    name = f"agent_{'retrieval' if settings.schema_retrieval else 'fullschema'}"
    if settings.is_telco:
        name = f"telco_{name}_privacy_{'on' if settings.privacy_mode else 'off'}"
    path = write_report(report, args.out, name)
    print(json.dumps({k: v for k, v in report.items() if k != "records"}, indent=2))
    print(f"report: {path}")
    failed = (
        ", ".join(r["id"] for r in report["records"] if not r["correct"] and not r.get("skipped")) or "none"
    )
    skipped = report["skipped_provider_errors"]
    _step_summary(
        [
            f"### Agent execution accuracy: {report['execution_accuracy']:.1%}",
            "",
            f"model `{settings.llm_model}`, schema retrieval {'on' if settings.schema_retrieval else 'off'}"
            + (f", privacy mode {'on' if settings.privacy_mode else 'off'}" if settings.is_telco else ""),
            "",
            "| difficulty | n | accuracy |",
            "|---|---|---|",
            *(f"| {d} | {v['n']} | {v['accuracy']:.1%} |" for d, v in report["by_difficulty"].items()),
            "",
            f"avg latency {report['avg_latency_s']}s, avg LLM calls {report['avg_llm_calls']}, "
            f"avg prompt tokens {report['avg_prompt_tokens']}",
            "",
            f"failed: {failed}",
            *([f"skipped (LLM provider errors such as rate limits): {skipped}"] if skipped else []),
        ]
    )
    if report["questions"] == 0:
        # Every question hit a provider error (rate limit or outage): nothing was measured, so this
        # says nothing about the code. Warn instead of failing the gate. Auth errors are not provider
        # errors, so a missing or invalid key still fails below.
        message = (
            "No question could be evaluated: the LLM provider is rate limited or unavailable. Re-run later."
        )
        print(f"::warning::{message}" if os.environ.get("GITHUB_ACTIONS") else f"WARNING: {message}")
        return 0
    if args.min_score is not None and report["execution_accuracy"] < args.min_score:
        print(f"FAILED: execution accuracy {report['execution_accuracy']} < {args.min_score}")
        return 1
    return 0


def _telco_eval(args, settings) -> int:
    from datetime import date

    from .evals import write_report
    from .telco.evals import eval_identity, eval_latency
    from .telco.generator import generate
    from .telco.hub import make_hub_engine

    if not settings.is_telco:
        print("identity and latency evals need QUERYMIND_DOMAIN=telco", file=sys.stderr)
        return 2
    engine = make_hub_engine(settings.database_url)
    if args.kind == "identity":
        report = eval_identity(engine, generate(scale=args.scale, seed=args.seed))
        links, dupes = report["links"], report["duplicates"]
        print(json.dumps(report, indent=2))
        lines = [
            "### Identity matching",
            "",
            "| metric | precision | recall |",
            "|---|---|---|",
            f"| identifier links | {links['precision']:.2%} | {links['recall']:.2%} |",
            f"| duplicate CRM records | {dupes['precision']:.2%} | {dupes['recall']:.2%} |",
        ]
        score = min(links["precision"], links["recall"])
    else:
        report = eval_latency(engine, date.fromisoformat(settings.reference_date), n=args.n)
        print(json.dumps(report, indent=2))
        lines = [
            "### Lookup latency",
            "",
            f"{report['lookups']} lookups: p50 {report['p50_ms']} ms, p95 {report['p95_ms']} ms, max {report['max_ms']} ms",
        ]
        score = (
            1.0
            if report["status"].get("found", 0) + report["status"].get("ambiguous", 0) == report["lookups"]
            else 0.0
        )
    path = write_report(report, args.out, f"telco_{args.kind}")
    print(f"report: {path}")
    _step_summary(lines)
    engine.dispose()
    if args.min_score is not None and score < args.min_score:
        print(f"FAILED: {score} < {args.min_score}")
        return 1
    return 0


def _step_summary(lines: list[str]) -> None:
    """Append markdown lines to the GitHub Actions job summary when running in CI."""
    target = os.environ.get("GITHUB_STEP_SUMMARY")
    if target:
        with open(target, "a", encoding="utf-8") as fh:
            fh.writelines(line + os.linesep for line in [*lines, ""])


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):  # model output can contain non-cp1252 characters on Windows
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    p = argparse.ArgumentParser(prog="querymind", description=__doc__)
    sub = p.add_subparsers(dest="command", required=True)

    s = sub.add_parser("seed", help="create and load the sample e-commerce database")
    s.add_argument("--database-url", help="owner connection URL (defaults to QUERYMIND_DATABASE_URL)")
    s.add_argument("--scale", type=float, default=1.0)
    s.add_argument("--seed", type=int, default=42)
    s.add_argument("--reader-role", default="querymind_reader", help="Postgres role to grant SELECT to")
    s.set_defaults(func=cmd_seed)

    t = sub.add_parser("telco", help="telco demo: build the databases, list the planted stories")
    tsub = t.add_subparsers(dest="telco_command", required=True)
    ts = tsub.add_parser("seed", help="drop and rebuild the four source databases, the hub and the audit db")
    ts.add_argument("--admin-url", help="superuser URL of the Postgres server (or QUERYMIND_ADMIN_URL)")
    ts.add_argument("--sqlite", metavar="DIR", help="build SQLite files in DIR instead (tests, no Docker)")
    ts.add_argument(
        "--fdw-host", help="address the hub uses to reach the sources (default: the server's own)"
    )
    ts.add_argument("--scale", type=float, default=1.0)
    ts.add_argument("--seed", type=int, default=7)
    ts.set_defaults(func=cmd_telco_seed)
    tst = tsub.add_parser("stories", help="print the identifiers of the planted demo stories")
    tst.add_argument("--scale", type=float, default=1.0)
    tst.add_argument("--seed", type=int, default=7)
    tst.add_argument("--limit", type=int, default=3)
    tst.set_defaults(func=cmd_telco_stories)

    a = sub.add_parser("ask", help="ask a question from the terminal")
    a.add_argument("question")
    a.add_argument("--json", action="store_true")
    a.set_defaults(func=cmd_ask)

    v = sub.add_parser("serve", help="run the API and web UI")
    v.add_argument("--host", default="127.0.0.1")
    v.add_argument("--port", type=int, default=8000)
    v.add_argument("--reload", action="store_true")
    v.set_defaults(func=cmd_serve)

    e = sub.add_parser("eval", help="run benchmark evaluations")
    e.add_argument("kind", choices=["gold", "retrieval", "agent", "identity", "latency"])
    e.add_argument("--benchmark", type=Path, help="benchmark file (default: the domain's benchmark)")
    e.add_argument("--limit", type=int)
    e.add_argument("--per-level", type=int, help="first N questions of each difficulty (easy/medium/hard)")
    e.add_argument("--k", type=int, help="tables to retrieve (retrieval eval)")
    e.add_argument("--no-retrieval", action="store_true", help="baseline: put the full schema in the prompt")
    e.add_argument("--min-score", type=float, help="exit non-zero below this score (CI regression gate)")
    e.add_argument("--sleep", type=float, default=0.0, help="seconds between questions (rate limits)")
    e.add_argument("--out", type=Path, default=Path("reports"))
    e.add_argument("--privacy", choices=["on", "off"], help="telco: privacy mode for the agent eval")
    e.add_argument(
        "--scale", type=float, default=1.0, help="telco identity eval: generator scale used to seed"
    )
    e.add_argument("--seed", type=int, default=7, help="telco identity eval: generator seed used to seed")
    e.add_argument("--n", type=int, default=200, help="telco latency eval: number of lookups")
    e.set_defaults(func=cmd_eval)

    args = p.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
