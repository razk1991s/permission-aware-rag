"""The refusal threshold must work with the real reranker, not only the CI fallback."""

from __future__ import annotations

import math

import pytest

from app.retrieval import rerank as module
from app.retrieval.pipeline import RetrievalResult, Understanding
from app.retrieval.search import Candidate


class Logit(float):
    def sigmoid(self) -> float:
        return 1 / (1 + math.exp(-self))


class FakeCrossEncoder:
    """Like sentence-transformers: applies a sigmoid unless told otherwise."""

    def __init__(self, logit: float) -> None:
        self.logit = Logit(logit)

    def predict(self, pairs, *, activation_fn=Logit.sigmoid, show_progress_bar=False):
        return [activation_fn(self.logit) for _ in pairs]


@pytest.mark.parametrize(("logit", "refused"), [(-9.0, True), (-2.0, True), (0.0, False), (4.0, False)])
def test_score_is_one_sigmoid_of_the_logit(monkeypatch, logit, refused):
    monkeypatch.setattr(module, "_model", FakeCrossEncoder(logit))
    c = Candidate(1, 1, 0, "FIN-001", "t", None, None, "content")
    out = module.rerank("hello", [c], enabled=True)

    assert out.model != "lexical-fallback"
    assert out.candidates[0].rerank_score == pytest.approx(Logit(logit).sigmoid())
    result = RetrievalResult("hello", Understanding(), out.candidates, out.candidates, out.model)
    assert result.below_threshold is refused
