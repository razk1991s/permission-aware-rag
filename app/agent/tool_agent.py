"""The Pydantic AI agent that chooses and runs tools.

Who decides what:

- The **model** picks a tool and fills in its arguments.
- The **code** supplies who is asking, through `deps`. The model never sees the
  user, their roles or their documents, so it cannot change them.

Pydantic AI checks the arguments against each function's type hints before the
function runs. A wrong or extra argument is rejected, and the tool does not run.
"""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass, field
from typing import Any

from pydantic_ai import Agent, RunContext
from pydantic_ai.messages import (
    ModelMessage,
    ModelResponse,
    TextPart,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
)
from pydantic_ai.models import Model, ModelRequestParameters
from pydantic_ai.settings import ModelSettings
from pydantic_ai.usage import UsageLimits

from app.agent import tools
from app.agent.query_catalog import catalog_for_prompt
from app.agent.tools import ToolContext, ToolResult
from app.config import settings
from app.llm.gateway import LLMGateway

log = logging.getLogger(__name__)


@dataclass
class AgentDeps(ToolContext):
    """What the code hands to every tool. None of it is a tool argument."""

    started_at: float = field(default_factory=time.perf_counter)
    seen_calls: dict[str, int] = field(default_factory=dict)


tool_agent = Agent(deps_type=AgentDeps, retries=settings.max_tool_calls)


# ------------------------------------------------------------------ Tools
# `sequential=True`: all tools share one database connection, so one at a time.
@tool_agent.tool(sequential=True)
async def search_documents(
    ctx: RunContext[AgentDeps], query: str, domain: str | None = None, top_k: int | None = None
) -> dict:
    """Search organizational procedures and return source citations. domain: finance, hr or public."""
    return await _run(ctx, tools.search_documents, query=query, domain=domain, top_k=top_k)


@tool_agent.tool(sequential=True)
async def query_database(
    ctx: RunContext[AgentDeps], query_name: str, params: dict[str, Any] | None = None
) -> dict:
    """Run a prepared catalog query against operational data, by name. Never SQL."""
    return await _run(ctx, tools.query_database, query_name=query_name, params=params)


@tool_agent.tool(sequential=True)
async def calculate(ctx: RunContext[AgentDeps], expression: str) -> dict:
    """Perform simple arithmetic, for example '4200 * 0.028'."""
    return await _run(ctx, tools.calculate, expression=expression)


@tool_agent.tool(sequential=True)
async def escalate_to_human(ctx: RunContext[AgentDeps], reason: str) -> dict:
    """Use when there is not enough information to answer."""
    return await _run(ctx, tools.escalate_to_human, reason=reason)


async def _run(ctx: RunContext[AgentDeps], fn, **args) -> dict:
    """Apply the limits, then run the tool with the identity taken from deps."""
    deps, name = ctx.deps, fn.__name__

    if time.perf_counter() - deps.started_at > settings.max_wall_clock_seconds:
        return ToolResult(name, "failed", message="Time limit reached").to_dict()

    signature = f"{name}:{json.dumps(args, sort_keys=True, ensure_ascii=False)}"
    deps.seen_calls[signature] = deps.seen_calls.get(signature, 0) + 1
    if deps.seen_calls[signature] > settings.max_same_tool_calls:
        return ToolResult(name, "blocked", message="The same call was repeated too many times").to_dict()

    try:
        return (await fn(deps, **args)).to_dict()
    except Exception as exc:  # noqa: BLE001
        log.exception("tool %s crashed", name)
        return ToolResult(name, "failed", message=str(exc)).to_dict()


# ------------------------------------------------------------------ Model
PLAN_SCHEMA = {
    "type": "object",
    "properties": {
        "calls": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "tool": {"type": "string"},
                    "args": {"type": "object"},
                    "why": {"type": "string"},
                },
                "required": ["tool", "args"],
            },
        }
    },
    "required": ["calls"],
}

PLAN_PROMPT = """Choose which tools to use to answer the question. Return JSON only.

Available tools:
{tools}

{request}"""


class GatewayModel(Model):
    """Connects Pydantic AI to the project's own model gateway.

    Every model call must go through the gateway (ADR 0007), which applies the
    quota, PII removal and fallback. The model is asked once: it returns the
    list of calls, and the run ends after they finish. Tool results are not sent
    back to it, so text inside a result cannot make it choose another tool.
    """

    def __init__(self, gateway: LLMGateway, user_id: int) -> None:
        super().__init__()
        self._gateway = gateway
        self._user_id = user_id

    @property
    def model_name(self) -> str:
        return self._gateway.resolve("routing").primary

    @property
    def system(self) -> str:
        return "gateway"

    async def request(
        self,
        messages: list[ModelMessage],
        model_settings: ModelSettings | None,
        model_request_parameters: ModelRequestParameters,
    ) -> ModelResponse:
        already_planned = any(isinstance(m, ModelResponse) for m in messages)
        calls = [] if already_planned else await self._plan(messages, model_request_parameters)
        return ModelResponse(parts=calls or [TextPart("done")], model_name=self.model_name)

    async def _plan(
        self, messages: list[ModelMessage], params: ModelRequestParameters
    ) -> list[ToolCallPart]:
        request = next(p.content for p in messages[0].parts if isinstance(p, UserPromptPart))
        schemas = [
            {"name": t.name, "description": t.description, "parameters": t.parameters_json_schema}
            for t in params.function_tools
        ]
        try:
            resp = await self._gateway.complete(
                task="routing",
                messages=[{
                    "role": "user",
                    "content": PLAN_PROMPT.format(
                        tools=json.dumps(schemas, ensure_ascii=False, indent=2), request=request
                    ),
                }],
                user_id=self._user_id,
                json_schema=PLAN_SCHEMA,
            )
            plan = json.loads(resp.text).get("calls") or []
            return [
                ToolCallPart(tool_name=str(c["tool"]), args=c.get("args") or {})
                for c in plan[: settings.max_tool_calls]
            ]
        except Exception as exc:  # noqa: BLE001
            log.warning("tool planning failed: %s", exc)
            return []


# ------------------------------------------------------------------ Entry point
REQUEST_PROMPT = """Queries available to query_database:
{queries}

Facts already extracted from procedures (use them as parameters; do not invent numbers):
{facts}

Instructions:
- Use at most {budget} tools.
- For query_database, use only query names from the list above.
- If a threshold or number from a procedure is missing, do not guess. Use escalate_to_human.

Question: {question}"""


async def run_tools(
    question: str, *, deps: AgentDeps, facts: dict[str, Any], gateway: LLMGateway
) -> list[dict]:
    """Let the model choose tools for the question, run them, and return their results in order."""
    run = await tool_agent.run(
        REQUEST_PROMPT.format(
            queries=json.dumps(catalog_for_prompt(set(deps.roles)), ensure_ascii=False, indent=2),
            facts=json.dumps(facts, ensure_ascii=False),
            budget=settings.max_tool_calls,
            question=question,
        ),
        model=GatewayModel(gateway, deps.user_id),
        deps=deps,
        usage_limits=UsageLimits(request_limit=2, tool_calls_limit=settings.max_tool_calls),
    )

    results: list[dict] = []
    for message in run.all_messages():
        for part in message.parts:
            if not isinstance(part, ToolReturnPart):
                continue
            if part.outcome == "success":
                results.append(part.content)
            else:
                # Unknown tool or invalid arguments: rejected before the tool ran.
                results.append(
                    ToolResult(part.tool_name, "failed", message="Unknown tool or invalid arguments").to_dict()
                )
    return results
