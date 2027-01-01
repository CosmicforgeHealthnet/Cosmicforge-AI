# 0007. Infisical for secrets and Langfuse for AI tracing, as built

- Status: accepted (pending technical-lead sign-off, AGENTS.md rule 10)
- Date: 2027-01-01
- Implements: ADR 0001 ("Langfuse for AI tracing; Infisical for secrets")

## Context

ADR 0001 chose both, but until now secrets came from each stack's `.env` file and there was
no AI tracing beyond the `usage_records` table.

## Decision

### Infisical (`shared/config/secrets.py`)

- Each process (API, worker, every CLI) signs in to Infisical with a **machine identity**
  (Universal Auth) before its settings are read. It fetches the project's secrets for its
  environment and path, with imports and secret references expanded, into its own process
  environment. Nothing is written to disk and no CLI wrapper is needed in the image.
- Configured by `INFISICAL_CLIENT_ID`, `INFISICAL_CLIENT_SECRET`, `INFISICAL_PROJECT_ID`,
  `INFISICAL_ENVIRONMENT` (+ optional `INFISICAL_SECRET_PATH`, `INFISICAL_SITE_URL` for
  self-hosting). These four are the only values left in a stack's `.env`.
- A variable already in the process environment wins. Compose sets the few values that
  depend on the stack itself (`DATABASE_URL` to the `postgres` service, `VALKEY_URL`).
- **Fails closed** in staging and production: a configured Infisical that can't be reached
  stops the process at start-up. Development carries on with its `.env`.
- Only secret names and counts are logged.

We chose direct REST over the Python SDK: two documented calls, no new dependency, and
the same code in the API, the worker and the CLIs.

### Langfuse (`observability/tracing.py`)

- A second **usage sink** next to the database recorder. Every model call is already
  metered at one point (`MeteredRoute`), so every call is traced the same way, with nothing
  to forget.
- Each call is a Langfuse *generation* (route, model, start and end, input and output
  tokens, cost, outcome, error code) in a *trace* per chat turn, workflow or request.
  Sessions group a chat.
- **No prompt or reply text is ever sent** (code rule 9). The user is a one-way hash of
  product and account. Health traffic carries no user or session at all.
- Batched in the background (50 calls or 2 s). If Langfuse is down, the batch is dropped
  with a warning; answers are never slowed.
- Configured by `LANGFUSE_HOST`, `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY` (self-hosted
  Langfuse or Langfuse Cloud, EU region preferred). Unset = off.

Content-level debugging (seeing prompts) is deliberately out of scope. It would need a
separate, access-controlled, short-retention decision.

## Consequences

- Deployment: create one Infisical machine identity per environment with read access to
  that environment only, and put its four values in the stack's `.env`. Move every other
  secret from `.env` into Infisical. Steps: `docs/security/secrets-and-observability.md`.
- The configuration check warns when Infisical or Langfuse isn't configured, and refuses
  production without Infisical.
