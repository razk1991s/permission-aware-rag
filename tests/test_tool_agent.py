"""The Pydantic AI tool agent: the model chooses tools, the code decides who is asking."""

from __future__ import annotations

import json
import os

import pytest
import pytest_asyncio
from sqlalchemy import text

from app.config import settings
from app.llm.base import LLMResponse
from app.llm.gateway import LLMGateway
from app.llm.providers import StubProvider

pytestmark = pytest.mark.asyncio
needs_db = pytest.mark.skipif(not os.getenv("DATABASE_URL"), reason="integration test")


class PlanningProvider(StubProvider):
    """Stands in for a model that classifies the question and asks for the given tool calls."""

    def __init__(self, calls: list[dict], intent: str = "data") -> None:
        self.calls, self.intent, self.plan_prompts = calls, intent, []

    async def complete(self, messages, *, model, json_schema=None, **kw) -> LLMResponse:
        properties = (json_schema or {}).get("properties", {})
        if "calls" in properties:
            self.plan_prompts.append(messages[-1]["content"])
            return LLMResponse(text=json.dumps({"calls": self.calls}), model=model)
        if "intent" in properties:
            return LLMResponse(
                text=json.dumps({"intent": self.intent, "expanded_queries": []}), model=model
            )
        return await super().complete(messages, model=model, json_schema=json_schema, **kw)


@pytest_asyncio.fixture
async def conn():
    from app.db import dispose_engine, get_engine

    async with get_engine().connect() as c:
        yield c
        await c.rollback()
    await dispose_engine()


async def run(calls, *, conn=None, user_id=1, roles=("employee",)):
    from app.agent.tool_agent import AgentDeps, run_tools

    provider = PlanningProvider(calls)
    deps = AgentDeps(conn=conn, user_id=user_id, roles=frozenset(roles), allowed_doc_ids=frozenset())
    results = await run_tools("question", deps=deps, facts={}, gateway=LLMGateway(provider))
    return results, provider


async def user(conn, name: str) -> int:
    q = text("SELECT id FROM users WHERE email = :e")
    return (await conn.execute(q, {"e": f"{name}@meridian.local"})).scalar_one()


def calc(expression: str) -> dict:
    return {"tool": "calculate", "args": {"expression": expression}}


# ------------------------------------------------------------------ Without a database
async def test_model_never_sees_identity_fields():
    _, provider = await run([])
    prompt = provider.plan_prompts[0]
    assert "query_name" in prompt                       # The schemas are really there.
    for hidden in ("user_id", "roles", "allowed_doc_ids"):
        assert hidden not in prompt


async def test_model_is_asked_once_and_results_keep_order():
    results, provider = await run([calc("1+1"), calc("2+2"), calc("3+3")])
    assert [r["data"]["result"] for r in results] == [2, 4, 6]
    assert len(provider.plan_prompts) == 1


async def test_unknown_tool_and_wrong_arguments_do_not_run():
    results, _ = await run(
        [{"tool": "drop_tables", "args": {}}, {"tool": "calculate", "args": {}}, calc("1+1")]
    )
    assert sorted((r["tool"], r["status"]) for r in results) == [
        ("calculate", "failed"), ("calculate", "ok"), ("drop_tables", "failed"),
    ]


async def test_limits():
    repeated, _ = await run([calc("1+1")] * 3)
    assert [r["status"] for r in repeated] == ["ok", "ok", "blocked"]

    many, _ = await run([calc(f"{i}+1") for i in range(settings.max_tool_calls + 4)])
    assert len(many) == settings.max_tool_calls


async def test_model_failure_means_no_tools():
    from app.agent.tool_agent import AgentDeps, run_tools

    class Broken(StubProvider):
        async def complete(self, *a, **kw):
            raise RuntimeError("model is down")

    deps = AgentDeps(conn=None, user_id=1, roles=frozenset(), allowed_doc_ids=frozenset())
    assert await run_tools("q", deps=deps, facts={}, gateway=LLMGateway(Broken())) == []


# ------------------------------------------------------------------ With a database
@needs_db
async def test_search_tool_uses_the_logged_in_user(conn):
    call = [{"tool": "search_documents", "args": {"query": "טבלת שכר דרגה 7 שכר מינימום"}}]

    async def docs(name, role):
        results, _ = await run(call, conn=conn, user_id=await user(conn, name), roles=[role])
        return {d["doc_id"] for d in results[0]["data"] or []}

    assert "HR-003" in await docs("dana", "hr")
    assert not any(d.startswith("HR") for d in await docs("ori", "employee"))


@needs_db
async def test_model_cannot_pass_another_identity(conn):
    args = {"query": "שכר", "user_id": await user(conn, "dana")}
    results, _ = await run(
        [{"tool": "search_documents", "args": args}], conn=conn, user_id=await user(conn, "ori")
    )
    assert [r["status"] for r in results] == ["failed"]
    assert results[0]["data"] is None


@needs_db
async def test_database_tool_is_blocked_by_role(conn):
    call = [{"tool": "query_database",
             "args": {"query_name": "open_refunds_older_than", "params": {"days": 14}}}]
    blocked, _ = await run(call, conn=conn, user_id=await user(conn, "ori"), roles=["employee"])
    allowed, _ = await run(call, conn=conn, user_id=await user(conn, "yuval"), roles=["finance"])
    assert blocked[0]["status"] == "blocked"
    assert allowed[0]["status"] == "ok"


@needs_db
async def test_hybrid_question_passes_the_procedure_number_to_the_tools(conn):
    from app.agent.flow import run_agent
    from app.agent.state import new_state

    provider = PlanningProvider(
        [{"tool": "query_database",
          "args": {"query_name": "open_refunds_older_than", "params": {"days": 14}}}],
        intent="hybrid",
    )
    state = new_state(
        question="בתוך כמה ימי עסקים יבוצע זיכוי שאושר ואילו בקשות בחריגה?",
        user_id=await user(conn, "yuval"), roles={"finance"}, allowed_doc_ids=set(), thread_id="t",
    )
    final = await run_agent(state, conn, LLMGateway(provider))
    assert final["policy_facts"]["breach_days"]["value"] == 14
    assert '"breach_days": 14' in provider.plan_prompts[0]
    assert final["tool_results"][0]["status"] == "ok"
    assert not final["refused"] and final["citations"]
