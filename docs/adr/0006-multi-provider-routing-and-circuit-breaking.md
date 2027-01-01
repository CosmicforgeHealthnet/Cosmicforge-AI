# 0006. Multi-provider routing, circuit breaking and background provider checks

- Status: accepted (pending technical-lead sign-off, AGENTS.md rule 10)
- Date: 2027-01-01

## Context

AGENTS.md rule 7: no single provider is a point of failure; every routing profile has a
primary and at least two fallbacks **on different providers**. Phase 0 also asks for
commercial providers (OpenAI, Claude, Gemini), at least two independent hosted open-weight
inference providers, automatic circuit breaking with recovery, background health checks,
and proof that the platform keeps working without its primary.

Before this change: three routes (Groq, our CPU model, OpenRouter) and a fixed 30-second
cool-down after any single failure. Nothing checked a provider that wasn't being used.

## Decision

**Route catalog** (`models/router.CATALOG`): every supported route with the company that
runs it and its kind.

| Route | Company | Kind | Wire |
|---|---|---|---|
| `groq` | Groq | hosted open-weight | OpenAI-compatible |
| `together` | Together AI | hosted open-weight | OpenAI-compatible |
| `fireworks` | Fireworks AI | hosted open-weight | OpenAI-compatible |
| `openrouter` | OpenRouter (reseller) | hosted open-weight | OpenAI-compatible |
| `openai` | OpenAI | commercial | OpenAI |
| `anthropic` | Anthropic | commercial | Messages API, official SDK |
| `gemini` | Google | commercial | Gemini's OpenAI-compatible endpoint |
| `cpu` | CosmicForge | self-hosted | llama.cpp (OpenAI-compatible) |

A route exists only when its key **and** model are set (`<ROUTE>_API_KEY`,
`<ROUTE>_MODEL`); nothing is faked. Rule 7 is counted in **companies**, so two routes of one
company count once. The configuration check (`observability/config_check`) refuses staging
and production with fewer than 3 companies in a route order, or fewer than 2 hosted
open-weight companies.

**Claude** uses the official `anthropic` SDK (the only provider SDK in the repository).
Thinking is adaptive by default; the reply's content blocks are handed back unchanged
within one tool loop (`Message.replay`). For models that support it, the server-side
refusal fallback (`fallbacks: "default"`) is on. A refusal that still stands becomes a
short plain reply and **does not** fail over to another provider: a safety decline is not
routed around.

**Circuit breaker** per route (`models/failover/health.RouteHealth`), one per process and
shared by the chat and brain profiles:

- closed → **open** after `CIRCUIT_FAILURE_THRESHOLD` (3) failures in a row;
- open routes go to the back of the order for `CIRCUIT_OPEN_SECONDS` (30 s). They are still
  tried last if everything else fails;
- then **half-open**: one trial call. Success closes it; failure opens it again at once.

**Background provider checks** (`probe_loop`, every `PROVIDER_HEALTH_INTERVAL_SECONDS`, 60 s):
a free `GET /models` per route (no tokens). A failing probe counts as a failure, so an
outage is noticed before a user waits on it. A passing probe on an open route ends its rest
early, so recovery takes at most one interval. Central Admin sees each route's state at
`GET /v1/admin/models/routes`; `python -m cosmicforge_ai.models.router --probe` checks from a
shell.

**Order of checks** for every call: kill switches → model registry (data class may go to
this model; certified for the task in staging/production; in the registry at all) →
provider budget → circuit state. Fallbacks get no shortcut past any of these.

## Consequences

- Without its primary, the platform answers from the next allowed route. This is proven by
  `test_the_platform_keeps_answering_when_the_primary_is_down_and_comes_back`, the mid-stream
  failover tests, and milestone 25.1 with the primary switched off.
- Health data never reaches an external route (`test_fallbacks_never_receive_data_their_model_may_not_see`).
- Each new route needs a registry entry (licence, data classes, prices) and a budget before
  staging accepts it.
- Probes cost nothing but add one request per route per minute per process.
