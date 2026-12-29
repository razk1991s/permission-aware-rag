# ADR 0013 — Pydantic AI for tool calling, plain Python for the flow

**Status:** Accepted · **Date:** 2026-12-29 · **Deciders:** Raz K. · **Relates to:** ADR 0002, 0007 · **Amends:** ADR 0008

## Context

The agent was a LangGraph graph. The flow is a fixed sequence with one branch, and it used none of what a graph library adds: no loops, no checkpoints, no interrupts (ADR 0008). Tool schemas were written by hand, apart from the functions they described.

## Decision

`app/agent/flow.py` runs the steps as ordinary Python. `app/agent/tool_agent.py` uses Pydantic AI for the one place where the model chooses something: which tool to call and with what arguments.

- The user's identity and roles are passed through `deps`. Tools read them from `RunContext`; the model never sees them.
- Tool schemas come from the functions' type hints, and arguments are validated before a tool runs.
- Model calls still go through the project's gateway (ADR 0007), using a small Pydantic AI `Model` class.

Access control did not move: documents are still filtered inside the retrieval SQL.

## Rationale

`deps` is the rule from ADR 0002 as a library feature: identity comes from the code and not from the model. An `if` is easier to read and debug than a graph with one branch.

## Consequences

**Positive**

- The schema shown to the model cannot drift from the function that runs.
- An invented argument such as `user_id` is rejected before the tool runs.

**Negative**

- The model plans once and does not see tool results, as before. It cannot correct a bad call.
- The gateway adapter is our code and must follow changes in Pydantic AI's `Model` interface, so the version is limited to 2.x.
- There is no built-in way to pause in the middle of a flow. Approvals do not need it (ADR 0008).

## Alternatives considered

| Option | Why rejected |
|---|---|
| **Keep LangGraph** | Works, but its main features were unused here. |
| **Pydantic AI's own Ollama model** | Skips the gateway, and with it the quota, PII removal and fallback. |
| **Let the agent loop freely over tools** | Harder to predict and test, and tool results could steer the next call. |

## Revisit when

- Questions need several dependent tool calls, where each depends on the previous result.
- A flow must pause and resume in the middle of a tool chain.
