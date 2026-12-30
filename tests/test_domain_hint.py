"""A domain hint the model invents must not filter out every document."""

from __future__ import annotations

import json

import pytest

from app.llm.base import LLMResponse
from app.llm.gateway import LLMGateway
from app.llm.providers import StubProvider
from app.retrieval.pipeline import understand

pytestmark = pytest.mark.asyncio


class HintProvider(StubProvider):
    def __init__(self, hint) -> None:
        self.hint = hint

    async def complete(self, messages, **_) -> LLMResponse:
        data = {"intent": "knowledge", "domain_hint": self.hint, "expanded_queries": []}
        return LLMResponse(json.dumps(data), "m")


@pytest.mark.parametrize(("hint", "expected"), [
    ("finance", "finance"), ("hr", "hr"), ("public", "public"),
    ("", None), ("stub", None), ("Finance", None), ("כספים", None), (None, None), (["hr"], None),
])
async def test_only_known_domains_become_a_filter(hint, expected):
    u = await understand("question", gateway=LLMGateway(HintProvider(hint)))
    assert u.intent == "knowledge" and u.domain_hint == expected


async def test_the_stub_does_not_filter():
    assert (await understand("question", gateway=LLMGateway(StubProvider()))).domain_hint is None
