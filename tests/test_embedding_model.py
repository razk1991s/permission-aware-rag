"""Vectors from another embedding model are never searched, and ingestion repairs them."""

from __future__ import annotations

import os

import pytest
import pytest_asyncio
from sqlalchemy import text

from app.config import settings
from app.ingestion.embedder import embed_query
from app.ingestion.pipeline import count_stale_embeddings, reembed_stale_documents
from app.retrieval.search import vector_search

pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.skipif(not os.getenv("DATABASE_URL"), reason="integration test"),
    pytest.mark.skipif(settings.embedding_provider != "stub", reason="needs the stub embedder"),
]


@pytest_asyncio.fixture
async def conn():
    from app.db import dispose_engine, get_engine

    async with get_engine().connect() as c:
        yield c
        await c.rollback()
    await dispose_engine()


async def search(conn) -> list[str]:
    uid = (await conn.execute(
        text("SELECT id FROM users WHERE email = 'yuval@meridian.local'"))).scalar_one()
    hits = await vector_search(conn, user_id=uid, query_vector=embed_query("זיכוי"), limit=200)
    # Sorted: chunks with equal scores come back in no fixed order.
    return sorted(h.doc_id for h in hits)


@pytest.mark.parametrize("model", ["BAAI/bge-m3", None])
async def test_other_vectors_are_skipped_until_embedded_again(conn, model):
    await reembed_stale_documents(conn)
    before = await search(conn)
    assert "FIN-001" in before

    await conn.execute(
        text("UPDATE documents SET embedding_model = :m WHERE doc_id = 'FIN-001'"), {"m": model})
    assert "FIN-001" not in await search(conn)
    assert await count_stale_embeddings(conn) == 1

    assert await reembed_stale_documents(conn) == 1
    assert await count_stale_embeddings(conn) == 0
    assert await search(conn) == before
