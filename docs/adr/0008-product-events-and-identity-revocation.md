# 0008. Product events: outcome webhooks and identity revocation

- Status: accepted (pending technical-lead sign-off, AGENTS.md rule 10)
- Date: 2027-01-01

## Context

Capability 4 of spec 11.2 (numbered 6 in the onboarding checklist): products send signed
events for completed, cancelled and failed operations, and for identity changes (sign-out
everywhere, password change, blocked account), after which "we end that user's assistant
tokens at once". The contract was undefined, and there was no receiving endpoint or
per-user revocation.

## Decision

- **Contract:** `contracts/events/product-event.v1.schema.json`, generated from
  `products/framework/events.ProductEvent`. Seven event types (`operation.completed`,
  `operation.cancelled`, `operation.failed`, `identity.signed_out`,
  `identity.password_changed`, `identity.account_blocked`, `identity.role_changed`).
  Unknown fields are refused. Identifiers and short codes only, no free text.
- **Endpoint:** `POST /v1/products/events` returns `202 {status, action}`.
- **Authentication:** the product's **service assertion** (Ed25519, 60 s, single use), the
  key it already uses for the token exchange. We chose this over an HMAC shared secret:
  there is no new secret to distribute and rotate, keys are revocable per `kid`, and there is
  replay protection (deviation D-06).
- **At most once:** de-duplicated by `(product, event_id)` for 7 days in Valkey.
- **Identity events** set a per-user revocation marker. Every assistant token of that
  user issued at or before that second is refused. The product decides whether the user may
  sign in again; a later exchange works. The marker lives for the token TTL + 60 s.
- **Outcome events** never mark a write done by themselves (the product owns the truth, and
  is asked through its status lookup). If the `idempotency_key` matches an unclear write of
  the **same user**, its workflow is woken to reconcile now. If it was already closed as
  unconfirmed, HQ gets an `alert.execution_outcome_reported` so a person can settle it.
  Other outcomes are recorded.
- Every event is written to the audit log.

## Consequences

- Product teams implement one signed POST per event (they already sign assertions).
- Revocation costs one extra Valkey read per assistant-token request. It fails closed if
  Valkey is down.
- Tests: `tests/integration/test_product_events.py` (revocation end to end, duplicates,
  signature and contract) and `test_confirmations.py::test_an_outcome_event_reconciles_*`.
