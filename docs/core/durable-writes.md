# Durable writes: crash-safe, exactly once, verified

How a confirmed action (place an order, book a truck, cancel) is carried out so that it
**survives crashes**, **never happens twice**, and is **only reported as done after the
product confirms it**. The decision is recorded in [ADR 0002](../adr/0002-dbos-durable-writes.md).

```text
                 API (FastAPI)                                   Worker (DBOS)
model proposes ─► card + workflow row ─► start workflow ─────────► waits for the decision
                                                                   (database is the truth;
user taps Confirm ─► checks: owner, expiry, live price,            a wake-up only shortens
                     binding hash, daily limit                     the wait; expires alone)
                 ─► card = confirmed, execution recorded
                 ─► login → encrypted vault; wake ───────────────► send once (sent_at first,
                 ─► waits ≤25 s, returns what is known             Idempotency-Key = card id)
                                                                 ► verify: read it back
app polls GET /v1/confirmations/{id} ◄── state in PostgreSQL ◄─── unclear? reconcile: status
                                                                   lookup, growing waits, 24 h
                                                                 ► completed / failed
```

## The pieces

| Piece | Owner | What it does |
|---|---|---|
| Write workflow | `core/orchestration/write_flow.py` | The steps, independent of the engine. Deterministic code; everything outside is a step |
| Steps | `core/orchestration/write_steps.py` | Each step reads the database first and never repeats what is done |
| Business state | `core/orchestration/states.py`, `store.py` | Section 12.3 states. `transition()` is the only change, under a row lock |
| DBOS adapter | `infrastructure/orchestration` | The only module that imports DBOS: worker side (`launch`) and API side (`DbosOrchestrator`) |
| Worker | `python -m cosmicforge_ai.workers` | Runs workflows; on start, recovers this worker's unfinished ones |
| In-process runner | `core/orchestration/inline.py` | Same workflow inside the API. Tests and development only |
| Sending, reconciling | `tools/execution` | `sent_at` before the call; unclear → `unknown`, never resent |
| Verification | `core/verification` | Read the result back. `verified` / `mismatch` (warning) / `unverified` (reconcile) |
| Idempotency | `tools/idempotency` | Outbound key = card id; inbound `Idempotency-Key` on chat and message requests |
| Login hand-over | `security/authentication/delegation.py` | The user's product login for the worker: encrypted, short-lived, per card, never in PostgreSQL |

## What a write tool provides

```python
WriteTool(
    definition,       # name, version, confirmation level, roles, data class, timeouts
    prepare,          # read live facts from the product → the exact proposal for the card
    execute,          # send it, with the Idempotency-Key it is given
    reconcile,        # fallback: find it by matching recent records (if no status lookup)
    verify=...,       # optional: read it back by reference → verified / mismatch / unverified
    status_lookup=..., # optional: the product's record of the idempotency key (preferred)
)
```

The `sandbox` test product (`products/sandbox/tools.py`) is the reference for new products.
Karryam's existing tools work unchanged (their `execute` re-reads, and `reconcile` matches recent
bookings). They move to `verify` plus `status_lookup` when Karryam provides those.

## States the user and HQ see (section 12.3)

`awaiting_confirmation → executing → completed`, with these alternatives:

- `executing → reconciling → completed | failed` when the outcome was unclear;
- `awaiting_confirmation → cancelled` when the user cancelled or a new card replaced it (`CARD_REPLACED`);
- `awaiting_confirmation → expired` when nobody confirmed in time.

Failure codes on the execution:

| Code | Meaning |
|---|---|
| The product's own code | The product refused the write |
| `LOGIN_EXPIRED` | Never sent: the user's login expired first. Nothing changed |
| `TOOL_CHANGED` | Never sent: the action was removed or changed |
| `OUTCOME_UNCONFIRMED` | Still unclear after 24 h; the user is told to check the product |

## Running it

```bash
uv run alembic upgrade head
make worker          # python -m cosmicforge_ai.workers   (start it first: it creates DBOS's tables)
make run             # the API
make sandbox         # optional: the sandbox product's mock backend on :8190
```

- `ASSISTANT_TOKEN_SIGNING_KEY` must be the same for the API and every worker, because the vault key is derived from it.
- Each worker needs its own fixed `WORKER_ID`. Change `WORKFLOW_VERSION` only for incompatible step changes.
- **Only workers on the newest `WORKFLOW_VERSION` take new work** (DBOS registers each version it sees). After a deploy with a new version, old workers only finish their own workflows; new ones go to the new workers. Never run two versions side by side by accident, and in tests share one version across every test that starts a worker.
- Without a worker, new cards are withdrawn with `503 ACTIONS_UNAVAILABLE`. `ORCHESTRATOR=inline` runs everything in the API for quick local tries, but it is not crash-safe.

## Testing it

- `tests/unit/test_write_flow.py`: the workflow's decisions, with scripted steps.
- `tests/unit/test_workflow_states.py`: property-based tests of the transition matrix.
- `tests/integration/test_durable_writes.py`: on PostgreSQL, through the sandbox product:
  verification, reconciliation, the re-run after a crash, a missing login, expiry, replacement
  and inbound idempotency.
- `tests/integration/test_dbos_gate.py`: **the week-1 gate** with the real worker process killed
  mid-step. Needs `TEST_DATABASE_URL` and `TEST_VALKEY_URL`.
