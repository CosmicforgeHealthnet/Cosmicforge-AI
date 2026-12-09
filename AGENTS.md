# Engineering rules for CosmicForge AI

These rules apply to every contributor and every AI coding assistant working in this repository. The full specification is in `docs/requirements/`; the repository map is `docs/architecture/REPO_STRUCTURE.md`. That map is the target layout: a folder is created only when its work starts, so an owner below may not exist yet. When it doesn't, create it at the path given here, not somewhere else.

## What this repository is

The single home of all CosmicForge AI code. Products (Karryam, CF Meet, HealthNet, Central Admin, the Trading Bot and future products) only consume it. No AI code is written inside product repositories.

## Non-negotiable principles

1. Products own the truth. Prices, balances, availability, bookings, payments, market positions and clinical records come only from product APIs. Adapters never compute them.
2. The AI acts as the user, never as a superuser. Every product call runs with access scoped to one user and one operation.
3. Every write is confirmed at the required level (L0–L3; HQ R0–R4), carries an idempotency key, and is verified with the product before success is reported. Unknown outcomes are reconciled before any retry; writes are never blindly retried.
4. Context never leaks between products or tenants.
5. Health data never enters AI memory or training. CF Meet end-to-end encrypted content is never accessible. SOS never routes through the AI.
6. The model proposes; deterministic policy decides what may execute.
7. No single model provider is a point of failure. Every routing profile has a primary route and at least two fallbacks on different providers.
8. No model call sits in the trading order path. The Automated Trading Agent only operates certified strategies inside an approved mandate.
9. New infrastructure is introduced only when a measured limit is reached and recorded in an architecture decision record (`docs/adr/`).

## Single owners

| Concern | Owner |
| --- | --- |
| Understanding, planning, replies | `core/intelligence` |
| Workflow state, retries, reconciliation, compensation | `core/orchestration` |
| Verifying results | `core/verification` |
| Confirmation cards and approvals | `tools/confirmations` |
| Idempotency | `tools/idempotency` |
| Inbound authentication | `security/authentication` |
| Permissions, confirmation levels, spending limits, HQ risk classes | `security/authorization` |
| Who a person or tenant is; account linking | `identity` |
| What data may be used for what | `policy` (`policy.allowed()`) |
| Calling a product | `products/<product>` via `products/framework` |
| AI-initiated notifications | `proactive` (delivered through the product's own service) |
| Agent behaviour | `configs/agents/*.yaml`, run by `agents/framework` |
| Model access, routing and failover | `models/gateway`, `models/failover` |
| Market numbers (prices, fundamentals, news) | `markets/data` |
| Trading risk checks and halts | `trading/risk` |
| Trading mandates | `trading/mandates` |
| Placing and cancelling orders | `trading/orders`, the only caller of `products/trading_bot/orders` |

Other packages import these owners; they never re-implement them.

## Code rules

1. Product adapters are thin. Nothing in `products/` computes a price, balance, availability, position or clinical decision.
2. `workers/` and `gateway/api/routers/` contain no business logic; they call modules.
3. No module reads another module's tables; use its repository functions.
4. Every data movement calls `policy.allowed()`.
5. Every model is used only after it passes `models/benchmark`, and its license is recorded in the model registry.
6. Business logic does not depend on FastAPI, DBOS or any AI provider; infrastructure adapters implement interfaces defined by the application or domain layer.
7. A module starts as a few files and becomes sub-packages only when it grows past roughly 500 lines.
8. No secrets in code, images or logs. Secrets come from Infisical at runtime.
9. Logs carry identifiers, never message content.
10. Changes to orchestration, confirmations, idempotency, security, policy and the trading risk engine need technical-lead approval and must pass the safety suites.

## Workflow

- Trunk-based development on `main`; short-lived `feature/*` and `fix/*` branches merged after review and green CI.
- Run `make lint test` before opening a pull request.
- Update `docs/traceability.csv` when you implement a requirement.
