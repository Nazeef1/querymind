# Telco request-handling demo

A mobile operator sends a data-services team requests like "send the SIM swap history for this number" or
"why was this customer's port-out rejected?". The answers sit in several separate PostgreSQL databases
(CRM, billing, network inventory, number porting), each written by a different system with its own habits,
and staff search them one by one by hand.

This demo shows a faster way that keeps control of personal data:

- **Query across systems without building a warehouse.** A hub database reads the four sources through
  `postgres_fdw`. An identity index links every identifier of a customer, however each system writes it.
- **A deterministic lane for common requests.** An identifier goes in and a one-page profile comes out in
  tens of milliseconds, with no LLM involved.
- **An LLM agent for unusual requests,** in privacy mode: it never sees a real identifier or a personal value.
- **Audit by default.** Every access needs a ticket reference and is logged to an append-only table.
  Personal data stays masked on screen until someone reveals it with a reason, and the reveal is logged too.

All data is synthetic, generated from a fixed seed. The operators (Merbok Mobile, Kenari Telecom, Tiung
Mobile, Helang Cellular, Bayan Connect) and all people, numbers and addresses are fictional.

![Lookup: one customer across four systems, masked, with a SIM-swap fraud flag](img/telco-lookup.png)

## Architecture

```
 Browser (Lookup · Ask · Audit · Systems)
        │
     FastAPI ──► audit log (append-only, separate app_db: INSERT-only and SELECT-only roles)
        │
   ┌────┴─────────────────────────┐
   ▼                              ▼
 Lookup lane (no LLM)          Ask lane (agent, privacy mode)
 detect ID type → fixed SQL    tokenize IDs → LLM writes SQL → guardrail
   │                           → put real values back (AST) → run → hide PII from the LLM
   └──────────────┬───────────────┘
                  ▼
        hub_db (read-only role)
        ├─ identity.customer_identity (materialized view) + norm_msisdn() / norm_ic()
        └─ postgres_fdw ──► crm_db · billing_db · network_db · porting_db  (each via its own read-only role)
```

### The data and its mess

`querymind telco seed` generates about 5,000 people with 7,700 lines over twelve months (Dec 2025 to Nov
2026; "today" is 2026-11-30), with realistic MyKad numbers (birth date, state code, odd/even gender digit),
Malaysian mobile prefixes and mixed Malaysian names. The systems disagree the way real ones do:

| | CRM | Billing | Network | Porting |
|---|---|---|---|---|
| mobile number | `mobile_no` `+60123456789` | `service_no` `0123456789` | `msisdn` `60123456789` | `msisdn` `+60 12-345 6789` |
| IC | `ic_number` `850312-14-5671` | `id_no` `850312145671` | none | `subscriber_id_no` as typed |
| other ids | customer id (duplicates) | account `ACC…` | ICCID, IMSI, IMEI | port ref `MNP-…`, legacy `SUB…` |

Three stories are planted for the demo: SIM swaps followed by a port-out within 48 hours (a known fraud
pattern), port-outs rejected for an unpaid balance, and people registered twice in CRM. A few records carry
a mistyped IC, so identity matching has something it cannot fix. `querymind telco stories` prints the
identifiers.

### Hub and identity index

The hub imports each source with `IMPORT FOREIGN SCHEMA` into a schema of the same name, so one query can
join `crm.customers` with `billing.accounts`. `norm_msisdn()` and `norm_ic()` normalize identifiers (and
match the Python functions of the same name). `identity.customer_identity` holds one row per (customer,
identifier, source), with the identifier both normalized and exactly as the source stores it, indexed on
both. It matches on IC first and falls back to the mobile number when billing has a mistyped IC.

Access is read-only at every layer: the API connects as `hub_reader` (SELECT only, read-only transactions),
the hub reaches each source through a user mapping to that source's own read-only role, and `REVOKE
CONNECT` keeps every other role out of the telco databases.

At larger scale, Trino (or Starburst) does the same federation with a cost-based optimizer across many
engines. `postgres_fdw` keeps the demo to a single Postgres server.

### Lookup lane

`POST /api/lookup {identifier, ticket_ref, operator}` classifies what was typed (IC, mobile number in any
format, account, ICCID, IMSI, IMEI, port ref, legacy id), resolves it through the identity index, then
runs fixed parameterized queries per system, one thread per system. The filters use each system's own
stored format (taken from the identity index), so they reach the source database as plain equality
conditions. The profile has a section per system with its row counts, timing and SQL, a combined
timeline, and flags:

- SIM swap followed by a port-out request within 48 hours
- overdue balance, with the amount and the oldest due date
- rejected port-outs and the reason
- several CRM records for one person

### Privacy mode (Ask lane)

1. Identifiers in the request become tokens (`MSISDN_1`, `IC_1`, `ICCID_1` …) before any LLM call.
2. The model writes SQL with the tokens as string literals. After the guardrail approves it, the real
   values are put back by editing string literals in the parsed sqlglot tree, so a value can never change
   the query's shape. The rewritten SQL is checked again before it runs.
3. Query results sent back to the model hide PII. A result column is PII when its value traces back
   through aliases, CTEs, subqueries and unions to a column tagged `pii: true` in
   `data/telco_descriptions.yaml`. A regex pass then hides identifiers that reach other columns
   (`string_agg`, casts). Counts and non-PII columns stay, so the model can still correct its own SQL.
4. The full result goes only to the UI, masked until revealed. "What the model saw" shows the exact
   messages the LLM received.

Account numbers and port references are business references and stay in clear text. Names typed in free
text are not detected: lookups and intake work from identifiers.

The model, `gpt-oss-120b`, has open weights, so it can be self-hosted in Malaysia and no customer request
needs to leave the country. Groq is used here for the demo only.

### Ticket intake

`POST /api/intake {text}` tokenizes a pasted request, then makes one low-effort LLM call that files it as a
typed request (Pydantic): request type, identifier tokens, period, fields. Known types about one customer
go to the lookup lane, with the relevant section highlighted. Anything else goes to the agent. If the LLM is
unavailable (rate limits on demo day), keyword rules classify the request instead.

### Audit and purpose limitation

Lookups, asks, intakes and reveals need a ticket reference. Each one writes to `app_db.audit_events`: time,
operator, ticket, lane, masked identifiers, the SQL (parameterized for lookups, tokenized for the agent),
row count and duration. The API writes with a role that can only INSERT and reads with one that can only
SELECT, and a trigger rejects UPDATE, DELETE and TRUNCATE even for the owner. Results leave the server
masked (`850312-**-****`, `+6012-***-6789`). `POST /api/reveal` returns the raw result kept server-side for
30 minutes, only with a reason and the same ticket, and logs it.

There is no real authentication in the demo: the operator is picked from a list, and the UI says so.

## Run it

```bash
docker compose --profile telco up --build     # Postgres, telco seed, API on http://localhost:8010
# on OpenAI instead of Groq (reads OPENAI_API_KEY from .env):
docker compose -f docker-compose.yml -f docker-compose.openai.yml --profile telco up --build
```

Or locally, with Postgres from `docker compose up -d db`:

```bash
querymind telco seed --admin-url postgresql+psycopg://querymind:querymind@localhost:5433/querymind
# then set the four variables it prints (see .env.example) and
querymind serve --port 8010
```

`querymind telco seed --sqlite DIR` builds the same layout as SQLite files (no FDW): the unit tests use it.

| endpoint | |
|---|---|
| `POST /api/lookup` | identifier or customer_id, ticket_ref, operator, optional date range |
| `POST /api/ask` | question, ticket_ref, operator: the agent in privacy mode |
| `POST /api/intake` | pasted request text, ticket_ref, operator |
| `POST /api/reveal` | result_id, reason, same ticket_ref |
| `GET /api/audit` | filter by ticket, operator, lane (the view is logged) |
| `GET /api/systems`, `/api/systems/search?q=` | every table and column; "where is X stored?" without an LLM |

## Results

From `querymind eval identity | latency | retrieval | agent` against the Postgres hub (scale 1.0, seed 7).

**Identity matching** against the generator's ground truth:

| | precision | recall |
|---|---|---|
| identifier links (50,278 identifiers, 9 types) | 100.00% | 99.95% |
| duplicate CRM records (110 pairs) | 100.00% | 99.09% |

The misses are the planted typos: four billing accounts whose IC is mistyped and whose numbers CRM does not
know, and one duplicate CRM record with a mistyped IC. Precision is 100% because the only planted errors
are typos that lose links. The data has no recycled numbers or shared family lines yet.

The same joins written as exact text matches, without normalization:

| link | exact match | normalized |
|---|---|---|
| billing account → CRM customer (IC) | 4.1% (passports only) | 99.4% |
| network SIM → billing line (number) | 0.0% | 100% |
| port request → billing line (number) | 0.0% | 100% |

**Lookup latency**: 300 lookups of random identifiers in every type and stored format, across four
databases through `postgres_fdw` on a laptop (Docker Desktop): p50 27.5 ms, p95 41.4 ms, max 107 ms.

**Schema retrieval** on the 38-question telco benchmark: 97.4% of questions get every table they need
with k=5 (`identity.customer_identity` is always included as the join hub). The one miss (`th05`) leaves out
`porting.port_requests`; the model can still fetch it with `search_schema`.

**Agent execution accuracy** on the full 38-question benchmark, `gpt-6-luna` on OpenAI with reasoning off
(`querymind eval agent --privacy on|off`). OpenAI does not accept function tools together with reasoning on
this model through Chat Completions, so these figures are for its non-reasoning mode:

| privacy mode | correct | easy | medium | hard | avg LLM calls | avg prompt tokens | avg latency | cost |
|---|---|---|---|---|---|---|---|---|
| on | 37 / 38 (97.4%) | 12 / 12 | 15 / 16 | 10 / 10 | 2.1 | 7.7K | 3.8 s | $0.03 |
| off | 37 / 38 (97.4%) | 12 / 12 | 15 / 16 | 10 / 10 | 2.1 | 7.1K | 4.0 s | $0.03 |

Privacy mode costs no accuracy here and about 8% more prompt tokens. Both modes miss the same question
(`tm08`): the model joins `crm.customers` on the identity index's internal person id instead of the CRM
id values, so it lists only one of the two CRM records. One gold query (`tm10`) returned the operator code
where the question asks for the operator; it now returns the name, and the model's saved SQL was rescored
against it without new LLM calls.

`openai/gpt-oss-120b` on Groq's free tier, a 6-question subset (2 per level), before the daily token limit:
6 / 6 with privacy on, 5 / 5 with privacy off (one more question skipped on a rate-limit error).

**PII leak test** (`tests/test_telco_privacy.py`): a recording fake LLM drives the agent through queries
that try to pull personal data in different shapes (`SELECT *`, aliases, CTEs, concatenation, scalar
subqueries). The test asserts that no IC, mobile number in any format, email, address or customer name
reaches the model, that the queries still ran and returned rows, and that counts stay visible.

## Demo script (about 10 minutes)

Set a ticket reference (e.g. `TCK-1042`) and an operator in the header first. The examples below are for
the default seed. The "Try" buttons on the Lookup page and the examples on the Ask page find them in the
data, so they also work with another seed.

1. **Messy systems today** (Systems page). Four databases, and the same mobile number stored four ways.
   Open `crm.customers`, `billing.subscriptions` and `network.sims` and compare the number columns. This
   is what staff search by hand today, one system at a time.
2. **Lookup in under a second** (Lookup page). Type `0193814454`. One profile from all four systems in
   well under 100 ms, with a red flag: SIM swapped on 8 Nov, port-out requested 29 hours later, and the
   customer's complaint call the day after the port completed. Try `+60 16-232 2481` (porting's format) and `105001` (a duplicate CRM record, shown
   merged with the original).
3. **A pasted ticket** (Ask page, "Rejected port-out"). One LLM call files it as a billing statement
   request for `IC_1` over the last six months, then the lookup lane answers it: overdue balance
   RM 1,270.08 and the port-out rejected for it. Open "What the LLM received": the IC is a token.
4. **Where is X stored?** (Systems page). Search "SIM serial number" or "consent to share data with
   partners". The answer comes from the catalog, with no LLM.
5. **Privacy and audit.** Back on the profile, everything personal is masked. "Reveal personal data" asks
   for a reason. Then open the Audit page: the lookup, the intake and the reveal with its reason, each with
   masked identifiers, the SQL and timings, all under the ticket reference.
6. **An unusual request** (Ask page, "Fraud pattern (agent)"). "How many SIM swaps were followed by a
   port-out within 48 hours, per month in 2026?" The agent joins network and porting itself (8 cases).
   Open "What the model saw": tokens and `<hidden>`, never a number.

Closing points: the lookup lane covers the common requests at no LLM cost. The agent handles the rest
without seeing personal data. Every access is tied to a ticket. The production path is Trino for
federation, a self-hosted model in Malaysia, SSO with roles in place of the operator list, and a retention
policy for the audit log.

## Limitations

- Synthetic data: the request types are guesses until real (anonymised) examples are available. The
  generator and the stories are built to be reshaped around them.
- Identity matching is rule-based (normalized IC, then mobile number). Real data needs probabilistic
  matching (names, dates of birth, addresses), with the identity index kept as the place that stores the result.
- No authentication or role-based access: the operator dropdown stands in for SSO.
- The materialized view is refreshed at seed time; production needs a refresh schedule or CDC.
