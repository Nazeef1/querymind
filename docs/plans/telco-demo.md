# Plan: QueryMind telco request-handling demo

Status: agreed, not started. Decisions: keep the e-commerce domain, plain HTML/CSS/JS UI (no build), full privacy mode.

## Context

A data-services company handles requests from a Malaysian telco ("find details for customer X"). Staff search
several separate Postgres databases by hand. The CEO wants it faster. This demo shows the recommended solution:
cross-system querying without a full warehouse, a deterministic lookup path for common requests, an LLM agent
for unusual ones, and privacy + audit built in. All data is synthetic; telco/operator names are fictional (never
use the client's or the telco's real brand).

## Architecture

```
 Browser (Lookup · Ask · Audit · Systems)
        │
     FastAPI ──► Audit log (append-only, separate `app` database)
        │
   ┌────┴─────────────────────────┐
   ▼                              ▼
 Lookup lane (no LLM)          Ask lane (agent)
 detect ID type → fixed SQL    tokenize IDs → LLM writes SQL → guardrail
   │                           → put real values back (AST) → run → mask PII for LLM
   └──────────────┬───────────────┘
                  ▼
        hub database (read-only role)
        ├─ customer_identity materialized view + norm_msisdn()/norm_ic()
        └─ postgres_fdw ──► crm_db · billing_db · network_db · porting_db
```

## Steps

1. **Data generator** (new module next to `sample_db.py`, fixed seed). ~5,000 customers, ~8,000 lines, 12 months.
   - `crm_db`: customers (name, IC, DOB, address, state), contact history, consents.
   - `billing_db`: accounts, plans, subscriptions, invoices, payments.
   - `network_db`: sims (ICCID, IMSI), sim_swaps, devices/IMEI, activations.
   - `porting_db`: port requests (donor/recipient operator, status, rejection reason, legacy subscriber id).
   - Realism: MyKad IC `YYMMDD-PB-###G` (real state codes, last digit odd=male/even=female), Malaysian mobile
     prefixes (011–019), mixed Malaysian names.
   - Deliberate mess: MSISDN as `+60123456789` (crm), `0123456789` (billing), `60123456789` (network),
     `+60 12-345 6789` (porting); IC without dashes in billing; legacy IDs in porting; some duplicate CRM records.
   - Planted stories: SIM swap then port-out within 48h (fraud pattern); port-out rejected for unpaid balance;
     duplicate CRM record resolved by identity matching.
   - Generator keeps ground truth of which records are the same person (for identity-matching metrics).

2. **Hub with postgres_fdw.** One Postgres container, databases crm/billing/network/porting/hub/app. Hub imports
   each source into schema `crm`, `billing`, `network`, `porting`. Read-only role on the hub, and user mappings to
   read-only roles on each source (read-only at every layer). Trino = production path, mention in pitch only.
   - `norm_msisdn()` → E.164, `norm_ic()` → digits only.
   - `customer_identity` materialized view: customer_id, IC, MSISDNs, account numbers, ICCIDs, legacy IDs;
     indexed on every identifier. Identifiers only, no full records.

3. **Catalog + guardrail across schemas** (findings from the current code):
   - `schema_catalog.py` uses `inspect(engine).get_table_names()`: default schema only, no foreign tables. Must
     iterate schemas, include `get_foreign_table_names`, name tables `schema.table`.
   - Foreign tables have no FKs and cross-system links never do, but `prompts/system.md` says "Join through
     foreign keys". Add a `joins:` section to the descriptions YAML and render those like FKs.
   - `guardrail.py` checks only `table.name` against `allowed_tables`; must check `schema.table` and reject
     unknown schemas.
   - Add `pii: true` tags on columns in the YAML; never sample distinct values of PII columns.

4. **Lookup lane (no LLM)** `POST /api/lookup {identifier, ticket_ref}`: regex detects IC/MSISDN/account/ICCID →
   resolve through `customer_identity` → ~6 fixed parameterized queries → one profile, each section tagged with
   source system and query time.

5. **Privacy mode (Ask lane)**:
   - a) Tokenize IC/MSISDN/etc. in the request before any LLM call (`MSISDN_1`). The LLM writes SQL with
     `'MSISDN_1'`; after the guardrail, swap real values back by editing the sqlglot AST (injection-safe).
     Note `db.py` runs with `no_parameters=True` / `exec_driver_sql`.
   - b) In `run_sql` results sent to the LLM, PII columns become `<hidden>`; non-PII stays so the agent can still
     self-correct. Full rows go only to the UI.
   - c) UI toggle "What the model saw" shows the redacted conversation.
   - PII-leak test: fake LLM records every message; assert no IC/MSISDN/name appears.
   - Benchmark privacy on vs off and report both.
   - Note in the pitch: gpt-oss-120b is open-weights, so it can be self-hosted in Malaysia; Groq is demo-only.

6. **Ticket intake** `POST /api/intake {text}`: tokenize, then one low-effort LLM call → Pydantic
   {request_type, identifier tokens, date range, fields}. Known type → lookup lane; else → agent.

7. **Audit log**: `app.audit_events`, INSERT-only role. Logs time, operator, ticket ref, lane, masked identifiers,
   SQL, row counts, reveal events. Ticket reference required to search (purpose limitation). PII masked in UI by
   default (`850312-**-****`); "Reveal" asks for a reason and is logged. No real auth: operator dropdown (say so).

8. **UI** (plain HTML/CSS/JS, a few files, no build). Pages: Lookup (search + ticket ref, customer card, four
   source-tagged sections, combined timeline), Ask (textarea, extracted-request chips, answer, table, collapsed
   SQL + trace, "What the model saw"), Audit (filterable table), Systems (databases/tables + "where is X stored?"
   via schema search, no LLM). Style: off-white, one soft accent, pale per-system chips, system font, thin borders.

9. **Evals + domains**: `QUERYMIND_DOMAIN=telco|ecommerce`; shop domain, its benchmark and CI unchanged. Telco
   benchmark ~40 questions with gold SQL (lookups, cross-system, messy IDs). Metrics: identity-matching
   precision/recall, agent accuracy privacy on/off, PII-leak test, lookup latency. Lookup lane and audit are
   telco-only.

10. **README + demo script.** Demo flow: messy systems today → lookup in under a second → pasted ticket →
    "where is X stored?" → privacy view + audit log → unusual request via agent.

## Order and effort (~4–5 days)

1+2 generator, hub, identity view (1 day) · 3 catalog/guardrail (½) · 4 lookup (½) · 5 privacy + leak test (1) ·
6+7 intake + audit (½) · 8 UI (1) · 9+10 evals, CI, README (½–1).

## Risks

- Groq free-tier rate limits in a live demo: use a paid key on demo day; open with the lookup lane (no LLM).
- Cross-system joins may trip the agent: identity view keeps most joins to one table; benchmark shows failures.
- Request types are guessed: if real anonymised examples arrive, reshape data and stories around them.
