"""Agent flow: the fixed order of steps for one question, in plain Python.

    understand ─┬─ knowledge → retrieve ───────────────────────────┐
                ├─ data      → run tools ──────────────────────────┤
                ├─ hybrid    → retrieve → extract policy → tools ──┤
                └─ chitchat ───────────────────────────────────────┤
                                                                   ▼
                                                               generate

The code decides the order. The model only classifies the question, chooses
tools (Pydantic AI, see tool_agent.py) and writes the answer. Every run ends
with a `stop_reason`, which is saved in the trace.
"""

from __future__ import annotations

import re
import time

from sqlalchemy.ext.asyncio import AsyncConnection

from app.agent.state import AgentState
from app.agent.tool_agent import AgentDeps, run_tools
from app.config import settings
from app.llm.gateway import LLMGateway, get_gateway
from app.rag.answer import generate_answer
from app.retrieval.pipeline import RetrievalResult, retrieve, understand

# Thresholds extracted from procedures and their policy_facts names.
_THRESHOLD_PATTERNS = [
    ("breach_days", re.compile(r"בתוך\s+(\d+)\s+ימי\s+עסקים")),
    ("escalation_days", re.compile(r"בתוך\s+(\d+)\s+יום\s+ממועד\s+האישור\s+תועבר")),
    ("compensation_days", re.compile(r"בתוך\s+(\d+)\s+יום\s+ממועד\s+האישור\s+תזכה")),
    ("compensation_amount", re.compile(r"פיצוי\s+אוטומטי\s+בסך\s+([\d,]+)")),
]



async def run_agent(
    state: AgentState, conn: AsyncConnection, gateway: LLMGateway | None = None
) -> AgentState:
    """Answer one question. Each step reads the state and adds its results to it."""
    gateway = gateway or get_gateway()

    await _understand(state, gateway)
    intent = state["intent"]

    if intent in {"knowledge", "hybrid"}:
        await _retrieve(state, conn, gateway)
    if intent == "hybrid":
        state["policy_facts"] = _extract_policy(state["retrieval"])
    if intent in {"data", "hybrid"}:
        await _use_tools(state, conn, gateway)

    await _generate(state, gateway)
    return state


# ------------------------------------------------------------------ Steps
async def _understand(state: AgentState, gateway: LLMGateway) -> None:
    t0 = time.perf_counter()
    u = await understand(state["question"], gateway=gateway, user_id=state["user_id"])
    known = {"knowledge", "data", "hybrid", "chitchat"}
    state["intent"] = u.intent if u.intent in known else "knowledge"
    state["domain_hint"] = u.domain_hint
    state["queries"] = u.queries
    state["stage_latencies"]["understanding"] = int((time.perf_counter() - t0) * 1000)


async def _retrieve(state: AgentState, conn: AsyncConnection, gateway: LLMGateway) -> None:
    t0 = time.perf_counter()
    result = await retrieve(
        conn,
        user_id=state["user_id"],
        question=state["question"],
        domain=state.get("domain_hint"),
        gateway=gateway,
        use_understanding=False,     # Already performed in the understand step.
    )
    result.understanding.queries = state.get("queries") or [state["question"]]
    state["retrieval"] = result
    state["stage_latencies"].update(
        {"retrieval": int((time.perf_counter() - t0) * 1000), **result.stage_latencies}
    )


def _extract_policy(result: RetrievalResult) -> dict[str, dict]:
    """מחלץ ספים מספריים מהקטעים שנשלפו.

    זה השלב שהופך שאלה משולבת לאמיתית: הסף 14 מגיע מהמסמך, ומשם
    הוא נכנס כפרמטר לשאילתה — במקום להיות מקודד בקוד.
    """
    facts: dict[str, dict] = {}
    for cand in result.candidates:
        for key, pattern in _THRESHOLD_PATTERNS:
            m = None if key in facts else pattern.search(cand.content)
            if m:
                facts[key] = {
                    "value": float(m.group(1).replace(",", "")),
                    "source": cand.citation,
                    "doc_id": cand.doc_id,
                    "chunk_id": cand.chunk_id,
                }
    return facts


async def _use_tools(state: AgentState, conn: AsyncConnection, gateway: LLMGateway) -> None:
    if time.perf_counter() - state["started_at"] > settings.max_wall_clock_seconds:
        return      # Out of time: answer from what was already retrieved.

    # Identity comes from the login, through deps. The model cannot set it.
    deps = AgentDeps(
        conn=conn,
        user_id=state["user_id"],
        roles=frozenset(state["roles"]),
        allowed_doc_ids=frozenset(state["allowed_doc_ids"]),
        started_at=state["started_at"],
    )
    state["tool_results"] = await run_tools(
        state["question"],
        deps=deps,
        facts={key: fact["value"] for key, fact in state["policy_facts"].items()},
        gateway=gateway,
    )
    state["tool_calls"] = len(state["tool_results"])


async def _generate(state: AgentState, gateway: LLMGateway) -> None:
    result = state.get("retrieval")
    tool_results = state.get("tool_results") or []

    # --- אין שליפה, רק כלים: מרכיבים תשובה מהנתונים ---
    if result is None or not result.candidates:
        if tool_results:
            state.update(_answer_from_tools(tool_results))
            return
        state.update({
            "answer": "לא מצאתי מידע מספק במסמכים המורשים לך כדי לענות על השאלה.",
            "refused": True,
            "refusal_reason": "אין קטעים מורשים ואין תוצאות כלים",
            "citations": [],
            "stop_reason": "no_context",
        })
        return

    answer = await generate_answer(result, user_id=state["user_id"], gateway=gateway)

    text = answer.text
    if tool_results and not answer.refused:
        text = f"{text}\n\n{_render_tool_results(tool_results)}"

    state.update({
        "answer": text,
        "citations": [c.__dict__ for c in answer.citations],
        "served_chunk_ids": answer.served_chunk_ids,
        "refused": answer.refused,
        "refusal_reason": answer.refusal_reason,
        "groundedness": answer.groundedness,
        "hallucination_flag": answer.hallucination_flag,
        "injection_detected": answer.injection_detected,
        "stage_latencies": {**state.get("stage_latencies", {}), **answer.stage_latencies},
        "stop_reason": answer.stop_reason,
    })


# ------------------------------------------------------------------ עזר
def _render_tool_results(results: list[dict]) -> str:
    lines: list[str] = []
    for r in results:
        if r["status"] == "blocked":
            lines.append(f"⛔ {r['tool']}: {r['message']}")
        elif r["status"] == "failed":
            lines.append(f"⚠️ {r['tool']}: {r['message']}")
        elif r["status"] == "empty":
            lines.append(f"○ {r['tool']}: לא נמצאו תוצאות")
        elif r["tool"] == "query_database" and isinstance(r["data"], list):
            lines.append(f"נתונים ({len(r['data'])} שורות):")
            for row in r["data"][:10]:
                lines.append("  · " + " | ".join(f"{k}: {v}" for k, v in row.items()))
            if len(r["data"]) > 10:
                lines.append(f"  … ועוד {len(r['data']) - 10} שורות")
        elif r["tool"] == "calculate" and isinstance(r["data"], dict):
            lines.append(f"חישוב: {r['data']['expression']} = {r['data']['result']}")
    return "\n".join(lines)


def _answer_from_tools(tool_results: list[dict]) -> dict:
    blocked = [r for r in tool_results if r["status"] == "blocked"]
    if blocked and not any(r["status"] == "ok" for r in tool_results):
        return {
            "answer": "הפעולה נחסמה: " + "; ".join(r["message"] or "" for r in blocked),
            "refused": True,
            "refusal_reason": "כל הכלים נחסמו בהרשאות",
            "citations": [],
            "stop_reason": "blocked",
        }
    rendered = _render_tool_results(tool_results)
    return {
        "answer": rendered or "לא התקבלו תוצאות.",
        "refused": not rendered,
        "citations": [],
        "stop_reason": "completed",
    }
