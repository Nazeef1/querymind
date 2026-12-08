from conftest import FakeLLM
from fastapi.testclient import TestClient

from querymind.api import create_app
from querymind.service import build_services


def client_for(settings, script=None, agent=True):
    services = build_services(settings, client=FakeLLM(script or []))
    if not agent:
        services.agent, services.agent_error = None, "No LLM API key configured."
    return TestClient(create_app(services))


def test_health_and_schema(settings):
    with client_for(settings) as c:
        h = c.get("/health").json()
        assert h["status"] == "ok" and h["tables"] == 13 and h["llm"] == "ready"
        schema = c.get("/api/schema").json()
        assert {t["name"] for t in schema["tables"]} >= {"orders", "customers"}


def test_ask(settings):
    script = [
        {"tools": [("run_sql", {"sql": "SELECT segment, COUNT(*) AS n FROM customers GROUP BY segment"})]},
        {"tools": [("submit_answer", {"answer": "Consumers dominate."})]},
    ]
    with client_for(settings, script) as c:
        body = c.post("/api/ask", json={"question": "Customers per segment?"}).json()
        assert body["answer"] == "Consumers dominate."
        assert body["columns"] == ["segment", "n"]
        assert body["sql"].startswith("SELECT segment")


def test_ask_validation_and_disabled_llm(settings):
    with client_for(settings) as c:
        assert c.post("/api/ask", json={"question": ""}).status_code == 422
    with client_for(settings, agent=False) as c:
        resp = c.post("/api/ask", json={"question": "How many orders?"})
        assert resp.status_code == 503
        assert "API key" in resp.json()["detail"]


def test_index_page(settings):
    with client_for(settings) as c:
        resp = c.get("/")
        assert resp.status_code == 200 and "QueryMind" in resp.text
