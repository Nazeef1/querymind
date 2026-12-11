# QueryMind

**Ask questions about a database in plain English and get back an answer, the SQL that produced it, the result table and a chart.**

QueryMind is a tool-using LLM agent for analytics. For each question, embeddings pick the relevant tables, so only that part of the schema goes into the prompt. The model then explores and queries the database through function calls. Every query passes a read-only SQL guardrail before it touches PostgreSQL. The final answer comes back as structured JSON validated with Pydantic.

```
question ──► schema retrieval (embeddings over table + column descriptions)
                 │  top-k table definitions + one-line list of all tables
                 ▼
            LLM with tools ──► search_schema   semantic search for more tables
                 ▲   │      ──► describe_tables full columns, keys, known values
                 │   │      ──► run_sql         guardrail ► read-only txn ► PostgreSQL
                 │   │      ──► make_chart      validated Vega-Lite spec from the last result
                 └───┘      ──► submit_answer   Pydantic-validated final answer
```

![QueryMind answering "Show monthly revenue for 2025 as a line chart": answer, Vega-Lite chart, SQL, result table and agent trace](docs/img/ui.png)

<sub>Screenshot of the local web UI. This run used `openai/gpt-oss-20b`; the default model is `openai/gpt-oss-120b`.</sub>

## Features

- **Function-calling agent** (`querymind/agent.py`). It runs a loop with five tools. Arguments are validated with Pydantic before a tool runs. Tool errors go back to the model so it can fix its own SQL (bad column, guardrail rejection, empty result). The step budget is bounded, and the full trace is returned with each answer. A repeated call that already succeeded is not run again (the model is told to finish instead), the last step forces `submit_answer`, and malformed generations rejected by the provider are retried once.
- **Schema retrieval** (`querymind/schema_catalog.py`). Tables and columns are introspected from the live database and merged with business descriptions (`data/schema_descriptions.yaml`). They are embedded with `bge-small-en-v1.5`, which runs locally through ONNX via fastembed. Low-cardinality text columns are enumerated, so the model filters on `status = 'delivered'` instead of guessing.
- **Read-only SQL guardrail**, three layers deep:
  1. `querymind/guardrail.py` parses every query with sqlglot. It allows exactly one `SELECT` (CTEs, unions and window functions are fine). It rejects DML/DDL anywhere in the tree (including data-modifying CTEs), `SELECT INTO`, `FOR UPDATE`, `COPY`/`SET`/`GRANT`, dangerous functions (`pg_sleep`, `pg_read_file`, `dblink`, …), system catalogs, and any table not in the catalog.
  2. `querymind/db.py` runs the query inside `SET TRANSACTION READ ONLY` with a `statement_timeout`, streams at most `max_rows`, and always rolls back.
  3. The API connects as `querymind_reader`, a Postgres role with `SELECT` only (`docker/initdb/01-reader-role.sql`).
- **Charts.** `make_chart` turns the last result into a Vega-Lite spec (bar, horizontal bar, line, area, scatter, pie). It checks that the columns exist and that the y-axis is numeric, then detects temporal x-axes. The web UI renders the spec with vega-embed.
- **Evaluation harness** (`querymind/evals.py`) with a 64-question benchmark (20 easy, 24 medium, 20 hard) and gold SQL:
  - `eval gold`: every gold query executes and returns rows.
  - `eval retrieval`: are all of the gold query's tables in the retrieved top-k? This needs no LLM.
  - `eval agent`: execution accuracy. The agent's SQL and the gold SQL both run, and their results are compared, ignoring row order, column order and names, with numbers rounded to 2 decimals.
- **FastAPI service + web UI**, Docker image with the embedding model baked in, and docker-compose that seeds a sample database.
- **CI (GitHub Actions).** Lint and unit tests run on every push. A Postgres job runs the gold-query and retrieval-recall checks. A regression-eval workflow reruns the agent benchmark whenever the prompt, tools, agent loop, schema descriptions or benchmark change, and fails below the threshold in `evals/thresholds.json`. Pull requests run a balanced 15-question subset (`--per-level 5`) to fit free-tier rate limits; a manual run can cover all 64.

## Results

Schema retrieval on the 64-question benchmark (`querymind eval retrieval --k K`). The metric is the share of questions where *every* table used by the gold SQL is retrieved:

| embedder | k=3 | k=4 | k=5 |
|---|---|---|---|
| hashing (lexical, no model) | 82.8% | 85.9% | 87.5% |
| `bge-small-en-v1.5` (default) | 82.8% | 90.6% | **93.8%** |

With k=5 the prompt carries 5 of the 13 table definitions, plus a one-line summary of every table. The model can fetch anything missing with `search_schema` / `describe_tables`.

Agent execution accuracy with `openai/gpt-oss-120b` on Groq (`querymind eval agent --per-level 3`, a balanced subset of 3 easy, 3 medium and 3 hard questions):

| difficulty | correct |
|---|---|
| easy | 3 / 3 |
| medium | 3 / 3 |
| hard | 2 / 3 |
| **total** | **8 / 9 (88.9%)** |

Averages per question: 2.4 LLM calls, 5.6K prompt tokens, 37 s. The latency is mostly waiting on the free tier's 8K tokens-per-minute limit. The one miss (`h03`, "which month of 2024 had the highest revenue") found the right month but returned it as `'2024-12'`, while the gold query returns the date `2024-12-01`. The comparator is deliberately strict, so it counts as wrong.

The subset is small because a full 64-question run needs about 420K tokens and the free tier allows 200K tokens a day. With a paid key, run `querymind eval agent` for the whole benchmark, and `querymind eval agent --no-retrieval` for the full-schema baseline. Questions that fail because of provider errors (rate limits, outages) are reported as skipped, not scored as wrong.

## Telco request-handling demo

`QUERYMIND_DOMAIN=telco` turns QueryMind into a tool for a data team that answers customer-data requests
from a mobile operator whose data sits in four separate PostgreSQL databases (CRM, billing, network,
porting), each storing identifiers in its own format. Details, results and a demo script are in
[docs/telco-demo.md](docs/telco-demo.md).

- **Federated hub**: one Postgres server, `postgres_fdw` into each source through read-only roles, and an
  identity index that links every identifier of a customer across systems (precision 100%, recall 99.95%
  against the generator's ground truth; exact-text joins without normalization link 0-4%).
- **Lookup lane, no LLM**: an IC, a mobile number in any format, an account, ICCID, IMEI or port ref goes
  in, and a profile from all four systems comes out, with fraud and arrears flags (p50 28 ms, p95 41 ms).
- **Privacy mode for the agent**: identifiers become tokens before the LLM, real values go back into the
  SQL by editing the syntax tree after the guardrail, and PII columns come back to the model as `<hidden>`.
  A leak test checks that no identifier or name reaches the model. On the 38-question telco benchmark the
  agent scores 37/38 with privacy mode on and off alike (`gpt-6-luna`).
- **Ticket intake**: a pasted request is filed by one LLM call and routed to the lookup lane or the agent.
- **Audit**: every access needs a ticket reference and goes to an append-only log; personal data stays
  masked until revealed with a logged reason.

```bash
docker compose --profile telco up --build     # http://localhost:8010
```

![Telco demo: a pasted ticket answered by the agent in privacy mode](docs/img/telco-agent.png)

## Quick start (Docker)

```bash
cp .env.example .env          # add your GROQ_API_KEY (free key at console.groq.com)
docker compose up --build     # starts Postgres, seeds the sample data, starts the API
open http://localhost:8000
```

The sample database is a synthetic e-commerce dataset generated from a fixed seed. It has 13 tables: customers, regions, products, categories, suppliers, orders, order_items, payments, reviews, marketing_campaigns, employees, support_tickets and inventory, with about 15K orders and 26K order lines.

## Local development

```bash
python -m venv .venv && source .venv/bin/activate     # Windows: .venv\Scripts\activate
pip install -e ".[dev,embeddings]"
docker compose up -d db                               # Postgres on localhost:5433
querymind seed --database-url postgresql+psycopg://querymind:querymind@localhost:5433/querymind
cp .env.example .env                                  # set GROQ_API_KEY

querymind ask "Which 5 product subcategories generated the most revenue?"
querymind serve --reload                              # http://127.0.0.1:8000
pytest -q                                             # unit tests use SQLite and a scripted fake LLM
```

### Evaluations

```bash
querymind eval gold                      # gold SQL sanity check
querymind eval retrieval --k 5           # schema retrieval recall (no LLM)
querymind eval agent                     # execution accuracy with schema retrieval
querymind eval agent --no-retrieval      # baseline: full schema in the prompt
querymind eval agent --limit 10 --sleep 2   # quick run that stays under free-tier rate limits
```

Reports are written to `reports/*.json` with per-question SQL, correctness, latency and token usage.

## API

| method | path | description |
|---|---|---|
| `POST` | `/api/ask` | `{"question": "..."}` returns the answer, SQL, columns, rows, chart spec, agent trace and token usage |
| `GET` | `/api/schema` | tables, columns and descriptions |
| `GET` | `/health` | status, table count, LLM readiness |
| `GET` | `/` | web UI |

The telco domain replaces `/api/ask` with a version that needs a ticket reference and an operator, and adds
`/api/lookup`, `/api/intake`, `/api/reveal`, `/api/audit` and `/api/systems` (see [docs/telco-demo.md](docs/telco-demo.md)).

## Configuration

All settings are environment variables (see `querymind/config.py` and `.env.example`):

| variable | default | |
|---|---|---|
| `GROQ_API_KEY` / `QUERYMIND_LLM_API_KEY` | | API key for the LLM endpoint |
| `QUERYMIND_LLM_BASE_URL` | `https://api.groq.com/openai/v1` | any OpenAI-compatible endpoint with tool calling |
| `QUERYMIND_LLM_MODEL` | `openai/gpt-oss-120b` | |
| `QUERYMIND_LLM_REASONING_EFFORT` | `medium` | for reasoning models; empty for models without the option |
| `QUERYMIND_DATABASE_URL` | | SQLAlchemy URL, ideally a read-only role |
| `QUERYMIND_SCHEMA_TOP_K` | `5` | tables retrieved into the prompt |
| `QUERYMIND_SCHEMA_RETRIEVAL` | `true` | `false` puts the whole schema in the prompt |
| `QUERYMIND_EMBEDDER` | `fastembed` | `hash` skips the model download |
| `QUERYMIND_MAX_ROWS` | `500` | row cap per query |
| `QUERYMIND_STATEMENT_TIMEOUT_MS` | `10000` | per-query timeout |
| `QUERYMIND_REFERENCE_DATE` | | fixed "today" for relative dates on static data |
| `QUERYMIND_DOMAIN` | `ecommerce` | `telco` for the telco demo |
| `QUERYMIND_PRIVACY_MODE` | `true` | telco: tokenize identifiers and hide PII from the LLM |
| `QUERYMIND_AUDIT_WRITE_URL` / `QUERYMIND_AUDIT_READ_URL` | | telco: INSERT-only and SELECT-only roles on the audit db |

To point QueryMind at your own database, set `QUERYMIND_DATABASE_URL`, write a descriptions file in the format of `data/schema_descriptions.yaml`, and set `QUERYMIND_DESCRIPTIONS_PATH` to it.

## Deployment

`.github/workflows/deploy.yml` builds the image, pushes it to Amazon ECR and starts an AWS App Runner deployment, with the database on Amazon RDS for PostgreSQL. Setup steps are in [docs/deploy-aws.md](docs/deploy-aws.md).

## Project layout

```
querymind/
  agent.py           tool-calling loop, response model
  tools.py           tool schemas (from Pydantic models) and executors
  guardrail.py       sqlglot-based read-only validation
  db.py              read-only executor with timeout and row cap
  schema_catalog.py  introspection, descriptions, embedding retrieval
  charts.py          Vega-Lite chart builder
  evals.py           benchmark harness
  api.py, cli.py     FastAPI app and command line
  prompts/system.md  system prompt (changes trigger the regression eval)
  sample_db.py       synthetic dataset generator
  telco/             telco demo: generator, hub (postgres_fdw + identity index), lookup lane,
                     privacy mode, intake, audit log, API routes, identity and latency evals
  static/telco/      telco UI (plain HTML, CSS, JS)
data/schema_descriptions.yaml, data/telco_descriptions.yaml
evals/benchmark.yaml, evals/telco_benchmark.yaml, evals/thresholds.json
```

## License

MIT
