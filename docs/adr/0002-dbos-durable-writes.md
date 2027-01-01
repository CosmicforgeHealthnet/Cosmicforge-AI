# 0002. DBOS confirmed for durable writes (week-1 gate passed)

- Status: accepted (pending technical-lead sign-off, AGENTS.md rule 10)
- Date: 2026-12-19
- Supersedes: nothing. Confirms the DBOS choice in ADR 0001.

## Context

ADR 0001 chose DBOS for durable workflows, on condition that it passed the week-1 gate
(System Architecture and Technology Specification, section 5): *a booking workflow
surviving a worker kill mid-step, waiting for a confirmation, and never booking twice*.
If it failed, the fallback was Celery with a PostgreSQL state machine.

Before this change, a confirmed write ran inside the API request. A crash between
confirming and finishing left the write marked `executing` forever. Nothing resumed it,
and reconciliation ran only when the user asked again.

## Test

`dbos` 3.9.0 (MIT), with its own PostgreSQL database. The gate was run against the
product-neutral `sandbox` test product, whose mock backend honours `Idempotency-Key`, offers a
status lookup by key, and can be told to hold a write in flight. Karryam work is
deliberately paused until the core is done.

1. **Spike** (throwaway scripts): 4/4 checks passed on two runs. Recovery after a kill took
   6–8 s.
2. **In the repository**, `tests/integration/test_dbos_gate.py` uses the real worker process
   (`python -m cosmicforge_ai.workers`), which is killed with no warning:

| Check | Result |
|---|---|
| Worker killed while the product call is in flight; the product completes it anyway | ✅ Restarted worker finds it through the status lookup. **1 order, 1 request**: never resent |
| Worker killed while waiting for the user's confirmation | ✅ The restarted worker keeps waiting; Confirm completes it. 1 order |
| Five Confirm taps at once, and a second start of the same workflow | ✅ 1 order |
| Nobody confirms | ✅ The card and workflow expire by themselves; nothing is written |

The full suite (330 tests) passes, including property-based tests of the state machine.

## Decision

- **DBOS is confirmed.** The Celery fallback is not needed.
- Confirmed writes run in a **worker process** that uses DBOS (`infrastructure/orchestration`, the
  only module that imports DBOS). The API starts and wakes workflows through `DBOSClient` and
  never runs them. Business code depends only on the `core/orchestration.Orchestrator`
  interface (AGENTS.md code rule 6).
- **The API decides and the worker carries it out.** On Confirm, the API does every check that
  needs the user: ownership, expiry, live price, binding hash and daily limit. It commits the
  card as `confirmed` and records the execution, then wakes the workflow. The workflow reads
  the decision from the database, so a lost wake-up message can't lose a write.
- **Never resent.** `sent_at` is committed before the product is called. A step that runs again
  after a crash sees it, and reconciles instead of sending again. Unclear outcomes are checked
  with the product's status lookup (or the tool's own reconcile) with growing waits for 24 hours,
  then closed as `failed / OUTCOME_UNCONFIRMED`, and the user is told to check the product.
- **Verified before success.** Write tools may declare `verify`, which reads the result back
  from the product. A mismatch is recorded as a warning (the product owns the truth). An
  unverified result goes to reconciliation.
- **The user's login is handed over, never stored in PostgreSQL.** It goes in an encrypted
  (AES-256-GCM), short-lived Valkey entry per card (`security/authentication/delegation.py`).
  When it has expired, a write that was never sent fails safely as `LOGIN_EXPIRED`, and an unclear one waits until the user is back.
- **Business state** (section 12.3) lives in `workflows`. The only thing that changes it is
  `states.transition`, under a row lock.
- **Inbound idempotency** (`tools/idempotency`): an optional `Idempotency-Key` on starting a chat and
  sending a message. A retry returns the first response.

## Consequences

- **Run a worker** wherever actions are taken: `make worker`, or the `worker` compose service.
  DBOS creates its tables on the worker's first start. Until then, new cards are withdrawn with
  `503 ACTIONS_UNAVAILABLE`, so nothing is half-done.
- **Recovery is per worker.** A restarted worker recovers only the workflows of its own
  `WORKER_ID` and `WORKFLOW_VERSION`. Give each worker a fixed id. If a worker is retired for
  good, its workflows must be recovered by another (`DBOS.recover_workflows([...])`). Change
  `WORKFLOW_VERSION` only for incompatible step changes, and drain old workflows first.
- `ORCHESTRATOR=inline` runs the same workflow in-process. It's for development and tests only,
  is not crash-safe, and the API refuses to start with it in staging or production.
- Products must honour `Idempotency-Key` and offer a status lookup (capabilities 1–2). Karryam's
  existing tools still work unchanged on the new path (their `execute` verifies, and `reconcile`
  matches recent bookings). They should move to `verify` plus `status_lookup` when Karryam
  provides them.
- **Done since (2027-01-01):** worker readiness (a Valkey heartbeat per worker, read by
  `GET /health/workers` and the Compose health check `python -m cosmicforge_ai.workers.health`);
  HQ alerts for writes closed as unconfirmed (an `alert.execution_unresolved` audit event,
  an optional `ALERT_WEBHOOK_URL`, and `GET /v1/admin/executions/unresolved`); product
  outcome events that trigger reconciliation at once (ADR 0008). The gate and milestone 25.1
  now run in CI with Valkey, and a skipped test fails the run.
- **Not done yet:** resending a write when an *authoritative* status lookup proves it never
  arrived; multi-worker recovery coordination (DBOS Conductor, or a recovery job).

## Approval

| Role | Name | Decision | Date |
|---|---|---|---|
| Technical lead | | | |
