from conftest import FakeLLM

from querymind.service import build_services


def make_agent(settings, script):
    llm = FakeLLM(script)
    services = build_services(settings, client=llm)
    return services.agent, llm


def test_full_tool_loop(settings):
    agent, llm = make_agent(
        settings,
        [
            {"tools": [("search_schema", {"query": "orders by channel"})]},
            {
                "tools": [
                    ("run_sql", {"sql": "SELECT channel, COUNT(*) AS orders FROM orders GROUP BY channel"})
                ]
            },
            {
                "tools": [
                    (
                        "make_chart",
                        {"chart_type": "bar", "x": "channel", "y": "orders", "title": "Orders by channel"},
                    )
                ]
            },
            {
                "tools": [
                    (
                        "submit_answer",
                        {"answer": "Web leads.", "follow_up_questions": ["Revenue by channel?"]},
                    )
                ]
            },
        ],
    )
    resp = agent.ask("How many orders per channel?")
    assert resp.error is None
    assert resp.answer == "Web leads."
    assert resp.columns == ["channel", "orders"] and resp.row_count == 3
    assert resp.chart["mark"]["type"] == "bar"
    assert [s.tool for s in resp.steps] == ["search_schema", "run_sql", "make_chart", "submit_answer"]
    assert resp.usage.llm_calls == 4 and resp.usage.prompt_tokens == 400
    assert resp.follow_up_questions == ["Revenue by channel?"]

    # the system prompt carries retrieved schema; tool results are fed back with matching ids
    first = llm.requests[0]["messages"]
    assert first[0]["role"] == "system" and "TABLE orders" in first[0]["content"]
    last = llm.requests[-1]["messages"]
    tool_msgs = [m for m in last if m["role"] == "tool"]
    assert len(tool_msgs) == 3
    assistant_ids = [c["id"] for m in last if m["role"] == "assistant" for c in m.get("tool_calls", [])]
    assert [m["tool_call_id"] for m in tool_msgs] == assistant_ids


def test_self_corrects_after_sql_error_and_guardrail(settings):
    agent, llm = make_agent(
        settings,
        [
            {"tools": [("run_sql", {"sql": "DELETE FROM orders"})]},
            {"tools": [("run_sql", {"sql": "SELECT nope FROM orders"})]},
            {"tools": [("run_sql", {"sql": "SELECT COUNT(*) AS n FROM orders"})]},
            {"tools": [("submit_answer", {"answer": "There are many orders."})]},
        ],
    )
    resp = agent.ask("How many orders?")
    assert [s.ok for s in resp.steps] == [False, False, True, True]
    assert "guardrail" in resp.steps[0].summary
    assert resp.sql == "SELECT COUNT(*) AS n FROM orders"
    assert resp.rows[0][0] == 1500


def test_answer_can_reference_an_earlier_query(settings):
    agent, _ = make_agent(
        settings,
        [
            {
                "tools": [
                    ("run_sql", {"sql": "SELECT COUNT(*) FROM orders"}),
                    ("run_sql", {"sql": "SELECT COUNT(*) FROM customers"}),
                ]
            },
            {"tools": [("submit_answer", {"answer": "x", "query_number": 1})]},
        ],
    )
    resp = agent.ask("How many orders?")
    assert resp.sql == "SELECT COUNT(*) FROM orders"


def test_invalid_tool_arguments_are_reported(settings):
    agent, _ = make_agent(
        settings,
        [
            {"tools": [("make_chart", {"chart_type": "donut", "x": "a", "y": "b", "title": "t"})]},
            {"tools": [("submit_answer", {"answer": "done", "query_number": 3})]},
            {"tools": [("submit_answer", {"answer": "done"})]},
        ],
    )
    resp = agent.ask("anything")
    assert not resp.steps[0].ok and "chart_type" in resp.steps[0].summary
    assert not resp.steps[1].ok and "query_number" in resp.steps[1].summary
    assert resp.answer == "done" and resp.sql is None


def test_nudges_when_model_replies_without_tools(settings):
    agent, llm = make_agent(
        settings,
        [
            {"content": "Let me think."},
            {"tools": [("submit_answer", {"answer": "ok"})]},
        ],
    )
    resp = agent.ask("question")
    assert resp.answer == "ok"
    assert llm.requests[1]["messages"][-1]["role"] == "user"


def test_gives_up_after_max_steps(settings):
    settings = settings.model_copy(update={"max_agent_steps": 2})
    agent, _ = make_agent(
        settings,
        [{"tools": [("search_schema", {"query": "x"})]}, {"tools": [("search_schema", {"query": "y"})]}],
    )
    resp = agent.ask("question")
    assert resp.answer is None and "Stopped after 2 steps" in resp.error


def test_full_schema_baseline(settings):
    settings = settings.model_copy(update={"schema_retrieval": False})
    agent, llm = make_agent(settings, [{"tools": [("submit_answer", {"answer": "ok"})]}])
    resp = agent.ask("question")
    assert len(resp.retrieved_tables) == 13
    assert llm.requests[0]["messages"][0]["content"].count("TABLE ") == 13


def test_repeated_successful_call_is_not_rerun_and_last_step_forces_answer(settings):
    settings = settings.model_copy(update={"max_agent_steps": 4})
    sql = {"sql": "SELECT COUNT(*) AS n FROM customers"}
    agent, llm = make_agent(
        settings,
        [
            {"tools": [("run_sql", sql)]},
            {"tools": [("run_sql", sql)]},  # identical repeat: blocked with a "move on" message
            {"tools": [("run_sql", sql)]},
            {"tools": [("submit_answer", {"answer": "There are customers."})]},
        ],
    )
    resp = agent.ask("How many customers?")
    assert resp.answer == "There are customers." and resp.error is None
    assert [s.ok for s in resp.steps] == [True, False, False, True]
    assert "already succeeded" in llm.requests[2]["messages"][-1]["content"]
    # only the final allowed step forces submit_answer
    assert [r["tool_choice"] for r in llm.requests[:3]] == ["auto"] * 3
    assert llm.requests[3]["tool_choice"]["function"]["name"] == "submit_answer"


def test_malformed_generation_errors_are_recognised():
    from querymind.agent import _is_malformed_generation

    assert _is_malformed_generation(Exception("Error code: 400 - {'code': 'tool_use_failed'}"))
    assert _is_malformed_generation(Exception("Parsing failed. See 'failed_generation' for more details."))
    assert not _is_malformed_generation(Exception("Error code: 400 - context length exceeded"))
