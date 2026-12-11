from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from querymind.config import Settings
from querymind.db import make_engine
from querymind.sample_db import create_and_seed


@pytest.fixture(scope="session")
def sqlite_url(tmp_path_factory) -> str:
    path = tmp_path_factory.mktemp("db") / "querymind.sqlite"
    url = f"sqlite:///{path.as_posix()}"
    create_and_seed(make_engine(url), scale=0.1)
    return url


@pytest.fixture
def settings(sqlite_url) -> Settings:
    return Settings(
        database_url=sqlite_url, embedder="hash", llm_api_key="test-key", max_rows=50, preview_rows=10
    )


def tool_call(name: str, args: dict, call_id: str | None = None):
    return SimpleNamespace(
        id=call_id or f"call_{name}",
        type="function",
        function=SimpleNamespace(name=name, arguments=json.dumps(args)),
    )


class FakeLLM:
    """Stands in for an OpenAI-compatible client: replays a scripted list of assistant turns."""

    def __init__(self, script: list[dict]):
        self.script = list(script)
        self.requests: list[dict] = []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    def _create(self, **kwargs):
        self.requests.append({**kwargs, "messages": list(kwargs["messages"])})
        if not self.script:
            raise AssertionError("FakeLLM script exhausted")
        turn = self.script.pop(0)
        calls = [
            tool_call(name, args, f"call_{len(self.requests)}_{i}")
            for i, (name, args) in enumerate(turn.get("tools", []))
        ]
        message = SimpleNamespace(content=turn.get("content"), tool_calls=calls or None)
        usage = SimpleNamespace(prompt_tokens=100, completion_tokens=20)
        return SimpleNamespace(choices=[SimpleNamespace(message=message)], usage=usage)


@pytest.fixture(scope="session")
def telco_dir(tmp_path_factory):
    """The telco hub as SQLite files (500 people): the same schemas and identity view as Postgres."""
    from querymind.telco.hub import seed_sqlite

    folder = tmp_path_factory.mktemp("telco")
    data = seed_sqlite(folder, scale=0.1)
    return SimpleNamespace(path=folder, data=data)
