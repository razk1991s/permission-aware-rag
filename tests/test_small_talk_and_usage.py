"""Greetings are answered, and each question is charged only for its own tokens."""

from __future__ import annotations

import asyncio
import json

import pytest

from app.agent.graph import build_graph
from app.agent.state import new_state
from app.llm.base import LLMResponse
from app.llm.gateway import LLMGateway, summarize_calls, track_calls
from app.llm.providers import StubProvider

pytestmark = pytest.mark.asyncio


class ChitchatProvider(StubProvider):
    async def complete(self, messages, **_) -> LLMResponse:
        await asyncio.sleep(0)      # Let concurrent requests interleave.
        text = json.dumps({"intent": "chitchat", "expanded_queries": []})
        return LLMResponse(text, "m", prompt_tokens=len(messages[0]["content"]), completion_tokens=1)


async def ask(gateway: LLMGateway, question: str) -> tuple[dict, dict]:
    state = new_state(question=question, user_id=1, roles={"employee"}, allowed_doc_ids={1}, thread_id="t")
    with track_calls() as calls:
        # No connection: small talk must not reach the database.
        final = await build_graph(None, gateway).ainvoke(state)
    return final, summarize_calls(calls)


@pytest.mark.parametrize(("question", "start"), [("hello", "Hello"), ("שלום", "שלום")])
async def test_a_greeting_is_answered_not_refused(question, start):
    final, _ = await ask(LLMGateway(ChitchatProvider()), question)
    assert final["answer"].startswith(start)
    assert not final["refused"] and not final["citations"]
    assert final["stop_reason"] == "completed"


async def test_usage_counts_only_the_current_question():
    gw = LLMGateway(ChitchatProvider())
    _, alone = await ask(gw, "hello")
    results = await asyncio.gather(*(ask(gw, "hello" + "x" * n) for n in (0, 10, 20)))
    used = [u["prompt_tokens"] for _, u in results]
    assert [u["calls"] for _, u in results] == [1, 1, 1]
    assert [t - alone["prompt_tokens"] for t in used] == [0, 10, 20]
    assert gw.usage()["calls"] == 4
