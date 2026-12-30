"""Every denial must survive the rollback caused by the error response."""

from __future__ import annotations

import os

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.skipif(not os.getenv("DATABASE_URL"), reason="integration test"),
]


@pytest_asyncio.fixture
async def client():
    from app.db import dispose_engine
    from app.main import app

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t/api", timeout=120) as c:
        yield c
    await dispose_engine()


async def token(client, name: str) -> str:
    r = await client.post(
        "/auth/login", json={"email": f"{name}@meridian.local", "password": "Demo1234!"}
    )
    return r.json()["access_token"]


async def login(client, name: str) -> dict:
    return {"Authorization": f"Bearer {await token(client, name)}"}


async def last_id() -> int:
    from app.db import get_engine

    async with get_engine().connect() as c:
        return (await c.execute(text("SELECT coalesce(max(id), 0) FROM audit_log"))).scalar_one()


async def rows_since(start: int) -> list:
    from app.db import get_engine

    async with get_engine().connect() as c:
        return (
            await c.execute(text("SELECT * FROM audit_log WHERE id > :i ORDER BY id"), {"i": start})
        ).all()


async def test_failed_login_is_recorded(client):
    start = await last_id()
    r = await client.post("/auth/login", json={"email": "ori@meridian.local", "password": "wrong"})
    assert r.status_code == 401
    assert [(x.action, x.outcome) for x in await rows_since(start)] == [("login", "blocked")]


async def test_invalid_token_is_recorded(client):
    start = await last_id()
    assert (await client.get("/documents")).status_code == 401
    r = await client.get("/documents", headers={"Authorization": "Bearer garbage"})
    assert r.status_code == 401
    rows = await rows_since(start)
    assert [(x.action, x.outcome) for x in rows] == [("authenticate", "blocked")] * 2
    assert [x.detail["reason"] for x in rows] == ["missing_token", "invalid_token"]


async def test_reading_another_users_trace_is_recorded(client):
    asked = await client.post("/chat", json={"question": "שעות פעילות"},
                              headers=await login(client, "yuval"))
    headers = await login(client, "ori")
    start = await last_id()
    r = await client.get(f"/traces/{asked.json()['trace_uuid']}", headers=headers)
    assert r.status_code == 404
    assert [(x.action, x.outcome) for x in await rows_since(start)] == [("read_trace", "blocked")]


async def test_forbidden_role_is_recorded(client):
    headers = await login(client, "ori")
    start = await last_id()
    assert (await client.get("/admin/metrics", headers=headers)).status_code == 403
    assert [(x.action, x.outcome) for x in await rows_since(start)] == [("access_denied", "blocked")]


async def test_forbidden_document_is_recorded(client):
    headers = await login(client, "ori")
    start = await last_id()
    assert (await client.get("/documents/HR-003/chunks", headers=headers)).status_code == 404
    [row] = await rows_since(start)
    assert (row.action, row.outcome, row.resource) == ("read_chunks", "blocked", "HR-003")


async def test_self_approval_is_recorded(client):
    from app.db import get_engine

    async with get_engine().connect() as c:
        customer = (await c.execute(text("SELECT full_name FROM customers LIMIT 1"))).scalar_one()
    headers = await login(client, "maya")
    action = (await client.post(
        "/actions", headers=headers,
        json={"action_type": "create_refund", "payload": {"customer_name": customer, "amount": 5000}},
    )).json()
    start = await last_id()
    r = await client.post(f"/actions/{action['id']}/decision", json={"approve": True}, headers=headers)
    assert r.status_code == 403
    assert [(x.action, x.outcome) for x in await rows_since(start)] == [("action:decide", "blocked")]


async def test_a_question_records_the_scope_it_was_answered_from(client):
    headers = await login(client, "ori")
    start = await last_id()
    r = await client.post("/chat", json={"question": "מה טווח השכר של דרגה 7?"}, headers=headers)
    assert r.status_code == 200
    [row] = [x for x in await rows_since(start) if x.action == "retrieve"]
    assert row.detail["allowed_documents"] > 0
    returned = set(row.detail["returned_docs"])
    readable = {d["doc_id"] for d in (await client.get("/documents", headers=headers)).json()}
    assert returned and returned <= readable
    assert not any(d.startswith(("HR-", "FIN-")) for d in returned)


@pytest.mark.parametrize("sql", [
    "UPDATE audit_log SET outcome = 'allowed'", "DELETE FROM audit_log", "TRUNCATE audit_log",
])
async def test_the_database_rejects_changes(client, sql):
    from app.db import get_engine

    await client.post("/auth/login", json={"email": "ori@meridian.local", "password": "wrong"})
    with pytest.raises(DBAPIError, match="append-only"):
        async with get_engine().begin() as c:
            await c.execute(text(sql))


async def test_mcp_uses_database_roles_and_records_denials(client, monkeypatch):
    pytest.importorskip("mcp.server.fastmcp")
    from mcp_server.server import build_server

    start = await last_id()
    # The token claims admin, the database says employee.
    from app.core.security import create_access_token
    from app.db import get_engine

    async with get_engine().connect() as c:
        uid = (await c.execute(
            text("SELECT id FROM users WHERE email = 'ori@meridian.local'"))).scalar_one()
    monkeypatch.setenv("MCP_TOKEN", create_access_token(user_id=uid, email="x", roles=["admin"]))
    out = await build_server().call_tool("run_catalog_query", {"query_name": "refunds_by_status"})
    assert "blocked" in str(out)
    assert [x.outcome for x in await rows_since(start)] == ["blocked"]
