# Universal product adapter contract

**Status:** v1, final for Phase 0 (pending technical-lead approval, AGENTS.md rule 10).
**Normative:** "must" is a requirement. `products/framework` enforces it where code can,
and the tool manifest check (`--check`) and tests enforce the rest.
**For product teams:** the practical guide is [product-onboarding.md](product-onboarding.md).
This document is the contract both sides build against.

Every product (Karryam, CF Meet, HealthNet, Central Admin, the Trading Bot, and future
products) connects the same way. The product owns its business logic and its truth. The
adapter in `products/<product>/` is a thin translation layer that calls the product's
existing API as one user (AGENTS.md principles 1 and 2, code rule 1).

```
model ──proposes──► planner ──► ReadTool.handler ─────────────► product API (as the user)
                           └──► WriteTool.prepare ─► card ─► user confirms
                                                              └► worker: execute ─► verify
                                                                           └► status_lookup / reconcile
product backend ──signed events──► POST /v1/products/events
```

---

## Part A: what the product's API must offer (the five capabilities)

Specification section 11.2. A product is not connected until all five work on staging.

### A1. Per-user identity (`/me`)

| Must | Detail |
|---|---|
| Accept the user's own login token | Bearer token, as the app sends it |
| Return a stable user id, account status and role | Other fields are dropped by the adapter |
| Reject expired or revoked tokens with `401` | Never a `200` with an error body |
| Short-lived tokens | If the token is a JWT with `exp`, the assistant token never outlives it |
| Never an admin or all-users key | CosmicForge acts only as the user (principle 2) |

### A2. Idempotent writes

| Must | Detail |
|---|---|
| Honour `Idempotency-Key` on every write the assistant may do | The key is the confirmation card id (a UUID) |
| Same key again returns the original result | Never a second booking, order or payment |
| Same key with a different body returns `409` or `422` | Never a second write |
| Keep keys at least 24 hours | Reconciliation runs for up to 24 hours |

### A3. Status lookup by idempotency key

| Must | Detail |
|---|---|
| Answer "did the write with key K happen, and what is its id?" | e.g. `GET /bookings?idempotency_key=K` |
| Distinguish "not found" from "can't say now" | `404` or empty result vs `5xx` |
| Be readable by the same user | With the user's token, not an admin key |

CosmicForge asks this before **ever** doing anything else about an unclear write. A write
is never retried blindly (principle 3).

### A4. Signed events (outcome webhooks and identity revocation)

Contract: [`contracts/events/product-event.v1.schema.json`](../../contracts/events/product-event.v1.schema.json),
generated from `products/framework/events.py`. It is sent to `POST /v1/products/events`.

| Field | Required | Meaning |
|---|---|---|
| `event_id` | yes | Unique per event (8–128 chars). A repeat is answered `duplicate` and ignored |
| `type` | yes | One of the types below |
| `occurred_at` | yes | ISO 8601 time at the product |
| `user_id` | yes | The stable id `/me` returns |
| `operation_id` | no | The product's id for the operation |
| `idempotency_key` | no | The `Idempotency-Key` CosmicForge sent, when the operation came from the assistant |
| `reason` | no | A short machine code (e.g. `DRIVER_CANCELLED`), never free text |

| Type | CosmicForge does |
|---|---|
| `operation.completed`, `operation.cancelled`, `operation.failed` | If `idempotency_key` matches an unclear write of that user, its workflow reconciles **now** through the status lookup (A3). The event alone never marks anything done. If the write was already closed as unconfirmed, HQ is alerted. Otherwise it is recorded |
| `identity.signed_out`, `identity.password_changed`, `identity.account_blocked`, `identity.role_changed` | Every assistant token of that user ends at once |

**Authentication:** `Authorization: Bearer <service assertion>`, the same single-use
60-second Ed25519 JWT the product already signs for `POST /v1/auth/token`. The product is
proven by the signature, never by the body. No shared webhook secret is needed. This is a
deliberate deviation from the HMAC option in the onboarding draft (D-06 in
[deviations](../requirements/deviations.md)).

**Delivery:** at least once. Retry with backoff until `202`. Unknown fields are refused
with `422`, so a typo is noticed.

### A5. Staging

Staging URLs for every service the adapter uses; test users for each role; sandbox
payments (and a broker sandbox for the Trading Bot). Staging must match production's API.

---

## Part B: what the adapter must be (CosmicForge side)

### B1. Placement and dependencies

- Code lives in `products/<product>/<domain>/` and is registered in `products/catalog.py`.
- It calls the product only through `products/framework.ProductClient`.
- It computes no price, balance, availability, position or clinical decision (code rule 1).
  Those values come from the product's response, unchanged.

### B2. `ProductClient` behaviour (enforced by the framework)

| Behaviour | Rule |
|---|---|
| Identity | Every call carries the user's own token; one client instance per product service |
| Tracing | `X-Request-ID` on every call, the same id as the inbound request |
| Timeouts | Reads 10 s; writes 20 s |
| Reads | Retried up to 3 times with exponential backoff on timeout, `429` and `5xx` |
| Writes | **Never retried.** A timeout or dropped connection after sending raises `ProductError(outcome_unknown=True)` |
| Errors | Mapped to the shared `ErrorCode` set (below); product messages are kept for the user |
| Logs | Status codes and identifiers only, never request or response bodies (code rule 9) |

Shared error codes (`products/framework/errors.py`): `UNAUTHORIZED`, `FORBIDDEN`,
`NOT_FOUND`, `VALIDATION_FAILED`, `CONFLICT`, `RATE_LIMITED`, `QUOTE_EXPIRED`,
`PRICE_CHANGED`, `INSUFFICIENT_FUNDS`, `UNAVAILABLE`, `TIMEOUT`, `INTERNAL`.

A product-specific `ResponseFormat` unwraps success bodies and error bodies (KarryGo:
`{"success": true, "data": …}` and `{"success": false, "error": {code, message, request_id}}`).

### B3. Tool definitions

Each operation is one tool, declared in code next to its adapter (`tools/registry.ToolDefinition`):

| Field | Rule |
|---|---|
| `name` | `<product>.<module>.<action>`, lower case (e.g. `karryam.hauling.book_truck`) |
| `version` | Increment when the input, output or behaviour changes. A pending card for an older version is never executed (`TOOL_CHANGED`) |
| `kind` | `read` or `write`; it must match the implementation (`ReadTool` or `WriteTool`) |
| `description` | What it does and when to use it, written for the model (≥ 10 characters) |
| `roles`, `scopes` | Who may use it. A user only ever sees tools for their product and role |
| `input_model`, `output_model` | Pydantic models, so the JSON Schemas are exact and validated |
| `confirmation_level` | Reads `L0`. Writes `L1`–`L3`, never `L0`. Money moves need `L2` or `L3` |
| `data_class_out` | The data class of the output; `policy.allowed()` decides whether a model may see it |
| `timeout_ms` | 1–120,000 |
| `moves_money` | True when it charges, pays or refunds |
| `status` | `active`, `dependency_blocked`, `deprecated` or `disabled`; only `active` tools are offered |

### B4. Read tools

`handler(principal, args) → output_model`. A read has no side effects. The output goes
back to the model as data only after `policy.allowed()`.

### B5. Write tools

| Handler | Must |
|---|---|
| `prepare(principal, args) → Proposal` | Read the **current** facts from the product (price, availability, balance) and return the exact payload, the card lines and the amount. No side effects. Runs at card creation **and again at Confirm**. A different payload or amount voids the card (`CARD_CHANGED`) and offers a new one the user must confirm |
| `execute(principal, payload, idempotency_key, amount) → ExecutionResult` | Send the payload unchanged with `Idempotency-Key`. Raise `ProductError` on refusal, with `outcome_unknown=True` when it may have happened |
| `verify(principal, payload, reference) → Verification` | Read the result back. `verified`, `mismatch` (recorded as a warning; the product owns the truth) or `unverified` (goes to reconciliation). Without `verify`, `execute` itself must confirm with the product before returning |
| `status_lookup(principal, payload, key) → ExecutionResult \| None` | Capability A3. Preferred over `reconcile` |
| `reconcile(principal, payload, attempted_at) → ExecutionResult \| None` | Fallback when the product has no status lookup: match recent operations |

The platform guarantees (not the adapter): the card's binding hash; one execution per card;
`sent_at` committed before the call; spending limits; kill switches checked just before
sending; reconciliation with growing waits for 24 hours; then `OUTCOME_UNCONFIRMED`, an HQ
alert, and the user told to check the app.

### B6. The tool manifest

`contracts/tools/<product>.json` is generated from B3–B5 and committed:

```bash
uv run python -m cosmicforge_ai.products.framework.manifest --write   # after changing a tool
uv run python -m cosmicforge_ai.products.framework.manifest --check   # CI
```

`--check` fails when a tool breaks a rule in B3 (name, description, roles, timeout, read/write
consistency, confirmation level) or when the committed manifest differs from the code. A
tool change is therefore always visible in review. Each write records whether it supports
`verify` and `status_lookup`.

---

## Part C: conformance

A product adapter is accepted when:

1. Its manifest passes `--check`.
2. Unit tests cover every tool against a fake of the product's API (see
   `tests/fixtures/karrygo.py`), including refusal, timeout-after-send and
   `outcome_unknown`.
3. It runs end to end on the product's staging with a real user per role: read, card,
   Confirm, execute, verify, reference.
4. A worker killed mid-write recovers with exactly one operation at the product.
5. An `identity.account_blocked` event ends that user's tokens.

The reference implementation is the **sandbox** product (`products/sandbox/`, with its mock
backend `products/sandbox/mock_backend.py`). It implements all five capabilities (A1
`/me`, A2 `Idempotency-Key` with the original result on repeat and `422` on a changed
body, A3 lookup by key, a controllable in-flight hold for crash tests, and `verify`). It
passes checks 1–4 in CI: the DBOS gate (`tests/integration/test_dbos_gate.py`) and
milestone 25.1 (`tests/integration/test_milestone_25_1.py`).
