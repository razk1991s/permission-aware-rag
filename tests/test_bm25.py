"""BM25 ranking against a loaded database, compared with an independent implementation."""

from __future__ import annotations

import math
import os
from collections import Counter

import pytest
import pytest_asyncio
from sqlalchemy import text

from app.config import settings
from app.retrieval.search import lexical_search

pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.skipif(not os.getenv("DATABASE_URL"), reason="integration test"),
]

QUERIES = ["תוך כמה ימי עסקים יש לבצע זיכוי שאושר?", "ריבית פיגורים", "מנהל צוות 15,000"]


@pytest_asyncio.fixture
async def conn():
    from app.db import dispose_engine, get_engine

    async with get_engine().connect() as c:
        yield c
        await c.rollback()
    await dispose_engine()


async def user_id(conn, email: str) -> int:
    return (await conn.execute(text("SELECT id FROM users WHERE email = :e"), {"e": email})).scalar_one()


async def readable_chunks(conn, uid: int) -> dict[int, Counter]:
    """Term counts per chunk the user may read, taken from the tsvector."""
    rows = await conn.execute(
        text(
            """SELECT c.id, t.lexeme, cardinality(t.positions) AS tf
               FROM chunks c JOIN documents d ON d.id = c.document_id
               CROSS JOIN LATERAL unnest(c.tsv_simple) t
               WHERE d.status = 'active' AND EXISTS (
                   SELECT 1 FROM document_acl a JOIN user_roles ur ON ur.role_id = a.role_id
                   WHERE a.document_id = d.id AND ur.user_id = :u AND a.permission = 'read')"""
        ),
        {"u": uid},
    )
    out: dict[int, Counter] = {}
    for r in rows.all():
        out.setdefault(r.id, Counter())[r.lexeme] = r.tf
    return out


def reference_bm25(docs: dict[int, Counter], terms: set[str]) -> dict[int, float]:
    k1, b, n = settings.bm25_k1, settings.bm25_b, len(docs)
    avgdl = sum(sum(d.values()) for d in docs.values()) / n
    scores: dict[int, float] = {}
    for cid, doc in docs.items():
        for term in terms & set(doc):
            df = sum(1 for d in docs.values() if term in d)
            idf = math.log(1 + (n - df + 0.5) / (df + 0.5))
            tf = doc[term]
            scores[cid] = scores.get(cid, 0.0) + idf * tf * (k1 + 1) / (
                tf + k1 * (1 - b + b * sum(doc.values()) / avgdl)
            )
    return scores


@pytest.mark.parametrize("query", QUERIES)
async def test_scores_match_a_reference_implementation(conn, query):
    uid = await user_id(conn, "yuval@meridian.local")
    terms = set(
        (await conn.execute(
            text("SELECT lexeme FROM unnest(to_tsvector('simple', :q))"), {"q": query}
        )).scalars()
    )
    expected = reference_bm25(await readable_chunks(conn, uid), terms)
    hits = await lexical_search(conn, user_id=uid, query=query, limit=10_000)

    assert expected
    assert {h.chunk_id for h in hits} == set(expected)
    for h in hits:
        assert h.bm25_score == pytest.approx(expected[h.chunk_id])
    assert [h.bm25_score for h in hits] == sorted((h.bm25_score for h in hits), reverse=True)


async def test_a_natural_question_matches_without_every_word(conn):
    uid = await user_id(conn, "yuval@meridian.local")
    hits = await lexical_search(conn, user_id=uid, query="זיכוי מילהשלאקיימת")
    assert hits and all("זיכוי" in h.content for h in hits)


async def test_forbidden_documents_neither_match_nor_affect_scores(conn):
    """Statistics are scoped too, so a score cannot hint at a forbidden document."""
    ori = await user_id(conn, "ori@meridian.local")
    query = "מוקד השירות"
    before = {h.chunk_id: h.bm25_score for h in await lexical_search(conn, user_id=ori, query=query)}
    assert before

    await conn.execute(
        text(
            """INSERT INTO chunks (document_id, chunk_index, content)
               SELECT id, 100000, 'מוקד השירות מוקד השירות' FROM documents WHERE doc_id = 'HR-003'"""
        )
    )
    after = {h.chunk_id: h.bm25_score for h in await lexical_search(conn, user_id=ori, query=query)}
    assert after == before


@pytest.mark.parametrize("query", ["", "???", "a'b | c & !d", "x\\y", "FIN-001", "https://a.b/c?d=1&e=2"])
async def test_operators_and_punctuation_are_plain_text(conn, query):
    uid = await user_id(conn, "yuval@meridian.local")
    await lexical_search(conn, user_id=uid, query=query)
