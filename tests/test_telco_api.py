import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import DBAPIError

from querymind.api import create_app
from querymind.service import build_services
from querymind.telco.identifiers import norm_ic, norm_msisdn
from querymind.telco.intake import rule_extract
from tests.conftest import FakeLLM
from tests.test_telco_privacy import telco_settings

OP = "aisyah.rahman"


@pytest.fixture
def make_client(telco_dir):
    made = []

    def _make(script=None, **settings):
        llm = FakeLLM(script or [])
        services = build_services(telco_settings(telco_dir, **settings), client=llm)
        made.append(services)
        return TestClient(create_app(services)), llm

    yield _make
    for s in made:
        s.engine.dispose()


@pytest.fixture
def story(telco_dir):
    return telco_dir.data.stories["sim_swap_port_out"][0]


def _audit(client, **params):
    return client.get("/api/audit", params={"operator": OP, **params}).json()["events"]


def test_lookup_needs_a_ticket_and_a_known_operator(make_client, story):
    client, _ = make_client()
    with client:
        assert client.post("/api/lookup", json={"identifier": story["ic"], "operator": OP}).status_code == 422
        bad_op = {"identifier": story["ic"], "operator": "mallory", "ticket_ref": "TCK-1"}
        assert client.post("/api/lookup", json=bad_op).status_code == 422


def test_lookup_is_masked_logged_and_revealable(make_client, story):
    client, _ = make_client()
    with client:
        r = client.post(
            "/api/lookup", json={"identifier": story["ic"], "operator": OP, "ticket_ref": "TCK-100"}
        )
        assert r.status_code == 200
        body = r.json()
        text = r.text
        assert body["result"]["status"] == "found" and body["result"]["masked"]
        assert story["ic"] not in text and norm_ic(story["ic"]) not in text
        assert norm_msisdn(story["msisdn"]) not in text

        events = _audit(client, ticket_ref="tck-100")
        lookup = next(e for e in events if e["lane"] == "lookup")
        assert lookup["operator"] == OP and lookup["action"] == "lookup:found"
        assert lookup["identifiers"].endswith("-**-****") and story["ic"] not in str(events)
        assert ":crm_ids" in lookup["sql_text"] and lookup["row_count"] > 0

        reveal = {"result_id": body["result_id"], "operator": OP, "ticket_ref": "TCK-100"}
        assert client.post("/api/reveal", json={**reveal, "reason": "short"}).status_code == 422
        other = {**reveal, "ticket_ref": "TCK-999", "reason": "customer called to verify identity"}
        assert client.post("/api/reveal", json=other).status_code == 404  # other ticket
        ok = client.post("/api/reveal", json={**reveal, "reason": "customer called to verify identity"})
        assert ok.status_code == 200 and story["ic"] in ok.text
        logged = next(e for e in _audit(client, ticket_ref="TCK-100") if e["lane"] == "reveal")
        assert (
            logged["reason"] == "customer called to verify identity" and logged["action"] == "reveal:lookup"
        )


def test_audit_log_is_append_only(make_client, story):
    client, _ = make_client()
    with client:
        client.post("/api/lookup", json={"identifier": story["ic"], "operator": OP, "ticket_ref": "TCK-200"})
        audit = client.app.state.services.telco.audit
        with audit.write_engine.begin() as conn, pytest.raises(DBAPIError, match="append-only"):
            conn.exec_driver_sql("DELETE FROM audit_events")
        with audit.write_engine.begin() as conn, pytest.raises(DBAPIError, match="append-only"):
            conn.exec_driver_sql("UPDATE audit_events SET operator = 'nobody'")
        assert _audit(client, ticket_ref="TCK-200")


def test_intake_routes_known_requests_to_the_lookup_lane(make_client, story):
    text = f"Hi team, pls send SIM swap history for {story['msisdn']} from 2026-01-01 to 2026-11-30. Thanks"
    script = [
        {"tools": [("record_request", {"request_type": "sim_swap_history", "identifiers": ["MSISDN_1"],
                                       "date_from": "2026-01-01", "date_to": "2026-11-30",
                                       "fields": ["sim swaps"], "summary": "SIM swap history for MSISDN_1"})]}
    ]  # fmt: skip
    client, llm = make_client(script)
    with client:
        r = client.post("/api/intake", json={"text": text, "operator": OP, "ticket_ref": "TCK-300"})
        body = r.json()
    assert r.status_code == 200
    assert body["result"]["route"] == "lookup" and body["result"]["method"] == "llm"
    assert body["result"]["focus"] == ["network.sim_swaps", "network.sims"]
    assert body["lookup"]["status"] == "found" and body["lookup"]["profile"]["flags"]
    assert len(llm.requests) == 1  # one LLM call, then no LLM
    sent = str(llm.requests[0]["messages"])
    assert story["msisdn"] not in sent and norm_msisdn(story["msisdn"]) not in sent and "MSISDN_1" in sent
    assert story["msisdn"] not in r.text


def test_intake_sends_unusual_requests_to_the_agent(make_client):
    script = [
        {
            "tools": [
                ("record_request", {"request_type": "other", "identifiers": [], "summary": "count swaps"})
            ]
        },
        {"tools": [("run_sql", {"sql": "SELECT COUNT(*) AS n FROM network.sim_swaps"})]},
        {"tools": [("submit_answer", {"answer": "There were N swaps."})]},
    ]
    client, _ = make_client(script)
    with client:
        body = client.post(
            "/api/intake",
            json={"text": "How many SIM swaps were done in total?", "operator": OP, "ticket_ref": "TCK-301"},
        ).json()
    assert body["result"]["route"] == "agent" and body["ask"]["row_count"] == 1
    lanes = {e["lane"] for e in _audit(client, ticket_ref="TCK-301")}
    assert {"intake", "ask"} <= lanes


def test_intake_falls_back_to_rules_when_the_llm_fails(make_client, story):
    client, _ = make_client([])  # empty script: the fake LLM raises on the first call
    text = f"Need the billing statement for {story['account_no']}"
    with client:
        tsvc = client.app.state.services.telco
        tsvc.intake.agent.client.chat.completions.create = _raise_api_error
        body = client.post("/api/intake", json={"text": text, "operator": OP, "ticket_ref": "TCK-302"}).json()
    assert body["result"]["method"] == "rules" and body["result"]["route"] == "lookup"
    assert body["result"]["extracted"]["request_type"] == "billing_statement"


def _raise_api_error(**_):
    import httpx
    import openai

    raise openai.APIConnectionError(request=httpx.Request("POST", "https://example.invalid"))


def test_rule_extract():
    r = rule_extract("Port-out history for MSISDN_1 between 2026-03-01 and 2026-06-30 please")
    assert (r.request_type, r.identifiers) == ("porting_history", ["MSISDN_1"])
    assert str(r.date_from) == "2026-03-01" and str(r.date_to) == "2026-06-30"
    assert rule_extract("How many customers ported out last month?").request_type == "other"


def test_ask_masks_rows_and_answer_but_keeps_model_view(make_client, story):
    script = [
        {"tools": [("run_sql", {"sql": "SELECT full_name, mobile_no, state FROM crm.customers WHERE norm_ic(ic_number) = 'IC_1'"})]},
        {"tools": [("submit_answer", {"answer": "IC_1 lives in the state shown."})]},
    ]  # fmt: skip
    client, _ = make_client(script)
    with client:
        r = client.post(
            "/api/ask",
            json={"question": f"Where does {story['ic']} live?", "operator": OP, "ticket_ref": "TCK-400"},
        )
    body = r.json()["result"]
    assert story["ic"] not in r.text and norm_ic(story["ic"]) not in r.text
    assert body["rows"][0][1].startswith("+60") and "***" in body["rows"][0][1]
    assert body["privacy"] and any("IC_1" in str(m.get("content")) for m in body["model_view"])
    event = next(e for e in _audit(client, ticket_ref="TCK-400") if e["lane"] == "ask")
    assert "'IC_1'" in event["sql_text"] and event["identifiers"] == "IC_1 (ic)"


def test_systems_and_where_is(make_client):
    client, _ = make_client()
    with client:
        systems = client.get("/api/systems").json()["systems"]
        assert [s["schema"] for s in systems] == ["identity", "crm", "billing", "network", "porting"]
        hits = client.get("/api/systems/search", params={"q": "SIM serial number ICCID"}).json()["matches"]
    assert any(h["column"] in ("iccid", "old_iccid", "new_iccid") for h in hits[:3])
    assert client.get("/health").json()["domain"] == "telco"
