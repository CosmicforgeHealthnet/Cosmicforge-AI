# Secrets (Infisical), tracing (Langfuse), alerts and health: operations guide

Decisions: ADR 0007 (Infisical, Langfuse), ADR 0006 (provider health), ADR 0002 (worker
readiness, alerts).

## Secrets from Infisical

1. In Infisical, create a project `cosmicforge-ai` with environments `staging` and `prod`.
2. Add every secret there (never in Git, images or logs): `ASSISTANT_TOKEN_SIGNING_KEY`,
   `POSTGRES_PASSWORD`, provider keys (`GROQ_API_KEY`, `TOGETHER_API_KEY`,
   `FIREWORKS_API_KEY`, `OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, `GEMINI_API_KEY`,
   `OPENROUTER_API_KEY`), `LANGFUSE_SECRET_KEY`, `ALERT_WEBHOOK_URL`, `GOOGLE_MAPS_API_KEY`.
   Non-secret settings (models, route orders) may live there too.
3. Create one **machine identity** per environment (Universal Auth) with **read** access to
   that environment only.
4. The stack's `.env` on the server keeps only:

   ```
   INFISICAL_CLIENT_ID=…
   INFISICAL_CLIENT_SECRET=…
   INFISICAL_PROJECT_ID=…
   INFISICAL_ENVIRONMENT=staging        # or prod
   # INFISICAL_SITE_URL=https://eu.infisical.com   # region or self-hosted
   COMPOSE_FILE=… COMPOSE_PROJECT_NAME=… (stack layout, not secrets)
   ```

5. Check before starting: `docker compose run --rm api python -m cosmicforge_ai.observability.config_check`.

On start-up, each process logs `secrets loaded from Infisical: N added`. In staging and
production it refuses to start if Infisical can't be reached. Values set by Compose
(`DATABASE_URL`, `VALKEY_URL`) win over Infisical.

**Rotation:** change the value in Infisical, then `docker compose up -d` (processes read
secrets at start). Rotating `ASSISTANT_TOKEN_SIGNING_KEY` ends all assistant tokens and
makes staff MFA secrets unreadable (ADR 0003): plan an MFA reset.

## Tracing in Langfuse

Set `LANGFUSE_HOST`, `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY`. Each chat turn is a
trace, and each model call within it is a generation, with route, model, tokens, cost,
latency, outcome and failovers (a failed generation followed by one on another route). No
prompt or reply text is sent. Users appear as one-way hashes.

## Alerts

Always an audit event (`alert.<kind>`); with `ALERT_WEBHOOK_URL`, also a JSON POST
(`{"alert", "target_type", "target_id", "details", "at", "source"}`), e.g. to a Slack
incoming webhook or an on-call tool.

| Alert | Meaning | Do |
|---|---|---|
| `alert.execution_unresolved` | A confirmed write could not be confirmed with the product after ~24 h of reconciliation | Check it in the product (by `target_id` = idempotency key); tell the user. List: `GET /v1/admin/executions/unresolved` |
| `alert.execution_outcome_reported` | The product later reported the outcome of such a write | Settle it against the product's record |
| `budget.reached` | A provider or product budget was reached | Traffic moved to the next route, or the product is refused until tomorrow |

## Health endpoints for monitoring

| Endpoint | 200 when | Alert on |
|---|---|---|
| `GET /health/live` | The API process runs | Down |
| `GET /health/ready` | PostgreSQL and Valkey answer | 503 |
| `GET /health/workers` | At least one worker's heartbeat is < 30 s old | 503: confirmed actions wait |
| `GET /v1/admin/models/routes` (staff) | Circuit state per model route | Any route `open` for long |

From a shell: `python -m cosmicforge_ai.models.router --probe` (free, no tokens).
