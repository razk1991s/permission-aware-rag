# ADR 0012 — Commit denials to the audit log in their own transaction

**Status:** Accepted · **Date:** 2026-12-28 · **Deciders:** Raz K. · **Amends:** ADR 0002

## Context

Each request runs in one transaction. A denial wrote its audit row and then raised an `HTTPException`, which rolled the transaction back together with the row. Failed logins and 401/403/404 denials were therefore never stored. ADR 0002 also states that the application cannot modify the log, but nothing enforced it.

## Decision

1. `audit()` commits rows with `outcome='blocked'` in a separate transaction. Other rows stay in the request transaction, so an action that rolls back is not reported as done.
2. Missing or rejected tokens and inactive users are recorded as `authenticate`. Opening another user's trace is recorded as `read_trace`.
3. Every retrieval records the scope applied: how many documents the user may read, and which ones were returned.
4. A trigger rejects `UPDATE`, `DELETE` and `TRUNCATE` on `audit_log`.
5. The MCP server reuses the agent's `query_database` tool and loads roles from the database, so its denials are recorded and a revoked role stops working at once.

## Consequences

- A denial briefly uses a second pooled connection.
- A question about a forbidden document appears as a `retrieve` row with the user's scope, not as `blocked`. Detecting that a forbidden document *would* have matched requires searching it, which ADR 0002 rules out.
- The trigger stops application code, not the table owner. Production should still use a separate role without those grants.
