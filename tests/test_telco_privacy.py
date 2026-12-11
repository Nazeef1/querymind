import json

import pytest

from querymind.config import Settings
from querymind.guardrail import GuardrailError, check_sql
from querymind.service import build_services
from querymind.telco.hub import sqlite_urls
from querymind.telco.identifiers import msisdn_crm, msisdn_network, msisdn_porting, norm_ic, norm_msisdn
from querymind.telco.privacy import HIDDEN, Vault
from tests.conftest import FakeLLM


def telco_settings(telco_dir, **kw) -> Settings:
    return Settings(
        domain="telco",
        database_url=sqlite_urls(telco_dir.path)["hub"],
        embedder="hash",
        llm_api_key="test-key",
        preview_rows=10,
        **kw,
    )


# ------------------------------------------------------------------------------ vault


def test_vault_tokenizes_identifiers_consistently():
    v = Vault()
    text = "Swap history for 012-345 6789 and +60123456789, IC 850312-14-5671, account ACC12345678"
    out = v.tokenize(text)
    assert out == "Swap history for MSISDN_1 and MSISDN_1, IC IC_1, account ACC12345678"
    assert v.values == {"MSISDN_1": "+60123456789", "IC_1": "850312145671"}
    assert "MSISDN_1: a mobile number" in v.legend()


def test_detokenize_edits_only_string_literals():
    v = Vault()
    v.tokenize("012-345 6789")
    sql = "SELECT * FROM identity.customer_identity WHERE id_value = 'MSISDN_1' AND source_column LIKE '%MSISDN_1%'"
    out = v.detokenize_sql(sql)
    assert out.count("'+60123456789'") == 1 and "'%+60123456789%'" in out
    assert "MSISDN_1" not in out


def test_detokenize_cannot_change_the_query_shape():
    v = Vault(values={"IC_1": "x'; DROP TABLE crm.customers; --"}, types={"IC_1": "ic"})
    out = v.detokenize_sql("SELECT 1 FROM crm.customers WHERE norm_ic(ic_number) = 'IC_1'")
    # the value stays one escaped literal and the result is still a single read-only SELECT
    assert check_sql(out, allowed_tables={"crm.customers"}).tables == {"crm.customers"}
    assert "DROP" in out and out.count("SELECT") == 1


def test_detokenize_rejects_unknown_or_unquoted_tokens():
    v = Vault()
    v.tokenize("012-345 6789")
    with pytest.raises(GuardrailError, match="Unknown token MSISDN_2"):
        v.detokenize_sql("SELECT 1 FROM x WHERE a = 'MSISDN_2'")
    with pytest.raises(GuardrailError, match="quoted string"):
        v.detokenize_sql("SELECT 1 FROM x WHERE a = MSISDN_1")


# ------------------------------------------------------------------------------ PII filter


@pytest.fixture(scope="module")
def services(telco_dir):
    s = build_services(telco_settings(telco_dir), client=FakeLLM([]))
    yield s
    s.engine.dispose()


@pytest.mark.parametrize(
    ("sql", "expected"),
    [
        ("SELECT full_name, state FROM crm.customers", [True, False]),
        ("SELECT * FROM crm.consents", [False, False, False, False, False]),
        ("SELECT c.full_name AS who, COUNT(*) AS n FROM crm.customers c GROUP BY 1", [True, False]),
        (
            "WITH x AS (SELECT full_name AS n, city FROM crm.customers) SELECT upper(n), city FROM x",
            [True, False],
        ),
        ("SELECT s.m FROM (SELECT mobile_no || '' AS m FROM crm.customers) s", [True]),
        ("SELECT account_name FROM billing.accounts UNION SELECT state FROM crm.customers", [True]),
        ("SELECT COUNT(DISTINCT ic_number) AS people FROM crm.customers", [False]),
        ("SELECT (SELECT full_name FROM crm.customers LIMIT 1) AS x", [True]),
        ("SELECT account_no, status FROM billing.accounts", [False, False]),
    ],
)
def test_pii_columns_are_traced_through_the_query(services, sql, expected):
    assert services.agent.pii_filter.pii_columns(sql, len(expected)) == expected


def test_identifiers_in_non_pii_columns_are_scrubbed(services):
    rows = services.agent.pii_filter.filter("SELECT 'x' AS note", ["note"], [["call 012-345 6789 please"]])
    assert rows == [[f"call {HIDDEN} please"]]


# ------------------------------------------------------------------------------ leak test


def _all_text(requests: list[dict]) -> str:
    return json.dumps([r["messages"] for r in requests], default=str)


def test_no_pii_reaches_the_llm(telco_dir):
    data = telco_dir.data
    story = data.stories["sim_swap_port_out"][0]
    e164 = norm_msisdn(story["msisdn"])
    person = next(
        c for c in data.tables["crm"]["customers"] if norm_ic(c["ic_number"]) == norm_ic(story["ic"])
    )
    question = (
        f"Customer {story['ic']} says their line {msisdn_porting(e164[1:])} stopped working. "
        "Show their name, contact details and the SIM swaps on that number."
    )
    find = "SELECT c.customer_id FROM identity.customer_identity c WHERE c.id_type = 'msisdn' AND c.id_value = 'MSISDN_1'"
    script = [
        {"tools": [("run_sql", {"sql": f"SELECT c.full_name, c.ic_number, c.mobile_no, c.email, c.state FROM crm.customers c WHERE c.customer_id IN ({find})"})]},
        {"tools": [("run_sql", {"sql": "SELECT * FROM crm.customers WHERE norm_ic(ic_number) = 'IC_1'"})]},
        {"tools": [("run_sql", {"sql": "WITH x AS (SELECT full_name AS n, mobile_no AS m FROM crm.customers WHERE norm_ic(ic_number) = 'IC_1') SELECT upper(n) AS who, m || '' AS num FROM x"})]},
        {"tools": [("run_sql", {"sql": "SELECT s.swapped_at, s.msisdn, s.old_iccid, s.new_iccid, s.reason FROM network.sim_swaps s WHERE norm_msisdn(s.msisdn) = 'MSISDN_1'"})]},
        {"tools": [("run_sql", {"sql": "SELECT account_name || ' / ' || id_no AS label, account_no FROM billing.accounts WHERE norm_ic(id_no) = 'IC_1'"})]},
        {"tools": [("run_sql", {"sql": "SELECT COUNT(*) AS n FROM crm.customers WHERE norm_ic(ic_number) = 'IC_1'"})]},
        {"tools": [("submit_answer", {"answer": "IC_1 has one SIM swap on MSISDN_1.", "query_number": 4})]},
    ]  # fmt: skip
    llm = FakeLLM(script)
    services = build_services(telco_settings(telco_dir), client=llm)
    resp = services.agent.ask(question)
    services.engine.dispose()

    assert resp.error is None and resp.privacy
    seen = _all_text(llm.requests)
    secrets = {
        story["ic"], norm_ic(story["ic"]), e164, e164[1:], msisdn_crm(e164[1:]), msisdn_network(e164[1:]),
        msisdn_porting(e164[1:]), story["msisdn"], person["full_name"], person["full_name"].upper(),
        person["address_line"],
    }  # fmt: skip
    if person["email"]:
        secrets.add(person["email"])
    leaked = [s for s in secrets if s in seen]
    assert not leaked, f"PII reached the LLM: {leaked}"
    # and no other customer's name either
    names = {c["full_name"] for c in data.tables["crm"]["customers"]}
    assert not [n for n in names if n in seen]

    # the model still got usable feedback: every query ran, found rows, and counts stay visible
    results = [json.loads(m["content"]) for m in llm.requests[-1]["messages"] if m["role"] == "tool"]
    run_results = results[:6]
    assert all(r.get("row_count", 0) >= 1 for r in run_results), run_results
    assert HIDDEN in json.dumps(run_results[0]["rows"])
    assert run_results[0]["rows"][0][4] == person["state"]  # non-PII column kept
    assert run_results[5]["rows"] == [[1]]

    # the UI side gets real values: SQL with the real number, full rows, answer detokenized
    assert e164 in resp.sql and "MSISDN_1" not in resp.sql
    assert resp.rows and resp.answer == f"{norm_ic(story['ic'])} has one SIM swap on {e164}."
    assert resp.tokens == {"IC_1": "ic", "MSISDN_1": "msisdn"}
    sent = llm.requests[-1]["messages"]
    assert resp.model_view[: len(sent)] == sent


def test_privacy_off_sends_the_request_unchanged(telco_dir):
    llm = FakeLLM([{"tools": [("submit_answer", {"answer": "ok"})]}])
    services = build_services(telco_settings(telco_dir, privacy_mode=False), client=llm)
    resp = services.agent.ask("Who owns 012-345 6789?")
    services.engine.dispose()
    assert not resp.privacy and "012-345 6789" in llm.requests[0]["messages"][1]["content"]
    assert "Privacy mode" not in llm.requests[0]["messages"][0]["content"]
