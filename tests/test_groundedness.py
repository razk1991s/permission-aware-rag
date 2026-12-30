"""An answer the judge does not support must never reach the user."""

from __future__ import annotations

import json

import pytest

from app.llm.base import LLMResponse
from app.rag.answer import generate_answer
from app.retrieval.pipeline import RetrievalResult, Understanding
from app.retrieval.search import Candidate
from app.security.prompt_guard import REFUSAL_TEXT

pytestmark = pytest.mark.asyncio


class FakeGateway:
    def __init__(self, *scores: float) -> None:
        self.scores = list(scores)
        self.generations = 0
        self.judged = ""

    async def complete(self, *, task: str, messages: list[dict], **_) -> LLMResponse:
        if task == "judge":
            self.judged = messages[0]["content"]
            return LLMResponse(json.dumps({"grounded": True, "score": self.scores.pop(0)}), "judge")
        self.generations += 1
        return LLMResponse(f"answer {self.generations} [S1]", "generator")


def retrieval() -> RetrievalResult:
    c = Candidate(1, 1, 0, "FIN-001", "t", None, None, "content", rerank_score=0.9)
    return RetrievalResult("q", Understanding(), [c], [c], "test")


async def test_low_score_twice_is_refused():
    gw = FakeGateway(0.1, 0.2)
    a = await generate_answer(retrieval(), gateway=gw)
    assert a.refused and a.text == REFUSAL_TEXT and not a.citations
    assert a.stop_reason == "low_groundedness"
    assert a.hallucination_flag and a.groundedness == 0.2
    assert gw.generations == 2


async def test_a_supported_retry_is_shown():
    a = await generate_answer(retrieval(), gateway=FakeGateway(0.1, 0.9))
    assert not a.refused and a.text == "answer 2 [S1]" and a.groundedness == 0.9


async def test_a_supported_answer_is_shown_at_once():
    gw = FakeGateway(0.9)
    a = await generate_answer(retrieval(), gateway=gw)
    assert not a.refused and gw.generations == 1 and a.served_chunk_ids == [1]


async def test_the_judge_sees_every_chunk_the_answer_was_written_from():
    chunks = [
        Candidate(i, 1, i, "FIN-001", "t", None, None, f"start{i} {'x' * 1700} end{i}", rerank_score=0.9)
        for i in range(1, 6)
    ]
    gw = FakeGateway(0.9)
    a = await generate_answer(RetrievalResult("q", Understanding(), chunks, chunks, "test"), gateway=gw)
    assert a.served_chunk_ids == [1, 2, 3, 4, 5]
    assert all(f"end{i}" in gw.judged for i in a.served_chunk_ids)
