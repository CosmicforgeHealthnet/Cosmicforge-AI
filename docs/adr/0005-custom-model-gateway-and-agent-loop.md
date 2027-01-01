# 0005. Our own model gateway and agent loop instead of LiteLLM and Pydantic AI

- Status: **proposed: needs technical-lead approval** (deviation D-01 and D-02 from ADR 0001)
- Date: 2027-01-01
- Amends: ADR 0001 ("Pydantic AI for agents; LiteLLM beneath the CosmicForge router")

## Context

ADR 0001 named Pydantic AI for agents and LiteLLM beneath the router. During weeks 1–2
both were tried (Dependabot still opens `litellm` and `pydantic-ai` update branches from
that period) and then replaced with small in-house code. The Phase 0 audit asks us to
integrate them or get this approved. This ADR records why, and asks for that approval.

What the platform needs from these two layers is narrow and safety-critical:

1. **The model proposes; deterministic code decides** (AGENTS.md principle 6). A write tool
   must never run from a model call. It may only become a confirmation card.
2. **Policy before every model call:** kill switches, the model registry's data classes,
   certification per task, provider budgets, then the circuit breaker (`models/failover`).
3. **One metering point** for every call (`models/usage.MeteredRoute`), with no content in
   logs or traces.
4. **Streaming failover mid-reply** that the user can't see (spec 10.4), and replay
   without repeating actions.
5. **Certification-aware routing** that refuses uncertified models in staging and production.

## What we built

- `models/gateway`: a ~150-line provider-neutral interface (`ChatModel`, `Message`,
  `ToolSpec`, `Completion`, `stream_completion`, `output_problem`).
- `models/providers`: one OpenAI-compatible adapter (Groq, Together, Fireworks, OpenRouter,
  OpenAI, Gemini's OpenAI endpoint, llama.cpp, vLLM) and one Anthropic adapter on the
  official SDK.
- `models/router` + `models/failover`: the route catalog, route orders, the policy chain
  above, and a circuit breaker with background probes (ADR 0006).
- `core/intelligence/planner`: the tool loop. Reads run; writes become cards; a call
  budget; the confirmation guard.

## Why not the libraries (measured against the needs above)

| Need | LiteLLM | Pydantic AI | In-house |
|---|---|---|---|
| Writes can never execute from the loop | n/a | Tools run inside the agent loop; we would wrap every write tool to return a card, fighting the framework's model | The loop has no way to execute a write |
| Policy chain before each call (switches, data class, certification, budget) | Router has fallbacks and budgets, but not our registry's data classes or certification; we'd run our own checks **and** its router | n/a | One ordered chain, tested |
| Failover **during** a stream, continuing the same reply | Falls back between requests, not mid-stream | Not provided | `FailoverModel.stream` continues from the text already sent |
| No content in logs/traces | Callbacks log payloads unless carefully disabled; a misconfiguration leaks content | Logfire integration sends content by default | Only identifiers exist at the metering point |
| Dependency weight and supply chain | Large, fast-moving (frequent releases and advisories); pulls many provider SDKs | Moderate | httpx, plus the `anthropic` SDK for Claude |
| Provider coverage | 100+ providers | Many | 8 routes today, and a new OpenAI-compatible provider is one catalog line |

## Decision (proposed)

Keep the in-house gateway and agent loop for Phase 0 and production. Specifically:

- **No LiteLLM.** Providers are reached through `models/providers`. A provider that isn't
  OpenAI-compatible gets its own small adapter behind `ChatModel`, as Anthropic did.
- **No Pydantic AI.** Each product agent is a versioned prompt (`prompts/`, named in
  `configs/agents/*.yaml`) run by the planner; `agents/framework` comes later.
  Pydantic is still used for every tool's input and output schema.
- Business logic depends only on `ChatModel` (AGENTS.md code rule 6), so either library can
  be adopted later behind that interface without touching the planner, if a measured need
  appears (ADR rule 9).

## Consequences

- We own ~1,000 lines of routing and adapter code, covered by unit tests
  (`test_model_routes`, `test_route_health`, `test_anthropic_adapter`, `test_streaming_parts`).
- New providers need a catalog line (OpenAI-compatible) or an adapter.
- Revisit if we need more than ~12 providers, or provider features beyond chat with tools
  and embeddings (batch APIs, realtime audio).

## Approval

| Role | Name | Decision | Date |
|---|---|---|---|
| Technical lead | | | |
| Product owner | | | |
