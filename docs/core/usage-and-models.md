# Model usage, the model registry, budgets and the benchmark

How the platform counts every model call, decides which models may be used, stops runaway
spending, and chooses models by measurement (PDR C05, C22, section 1.3; spec 9.2, 14.1,
14.2, 14.5, 14.6; AGENTS.md rule 5).

```text
caller sets usage_context(purpose, product, user, chat, answer, data class)
        │
FailoverModel ─► kill switches ─► model policy.admit ─────────► routes allowed, in order
                                   │ registry: data class allowed?
                                   │ registry: certified for this task? (staging/production)
                                   │ budgets: provider over today's budget? (alert HQ)
        ▼
MeteredRoute(route) ─► provider ─► one UsageRecord per call (ok / failed / cancelled)
        │                               │ queued, never waits
        ▼                               ▼
     answer                    UsageRecorder ─► usage_records (PostgreSQL)
                                                   │
             budgets (today's totals, 15 s cache) ◄┤
             GET /v1/admin/usage (Central Admin) ◄─┤
             GET /v1/usage (each product's own)  ◄─┘
```

## Which model answers first

| Requests | Setting | Default order |
|---|---|---|
| Signed-in chats | `CHAT_ROUTE_ORDER` | `cpu,groq,openrouter` |
| The public brain | `BRAIN_ROUTE_ORDER` | `cpu,groq,openrouter` |

Our own model (`cpu`, Qwen on llama.cpp) is asked first; the next route answers when:

- it **fails**: an error, it is down, or no answer within `CPU_MODEL_TIMEOUT_SECONDS`
  (**90**). A failed route then rests for 30 seconds, so the next messages go straight on;
- its answer is **plainly broken** (`models/gateway.output_problem`): a tool it wasn't
  offered, arguments that aren't a JSON object, or an empty reply. Recorded as `rejected`;
  one broken answer doesn't rest the route. If every route's answer is broken, the last one
  is used rather than failing the message.

A wrong but well-formed answer (a made-up fare in the text, say) can't be detected here:
the confirmation card always shows the product's own figures, and nothing is done before
the user confirms. Kill switches and the model policy (data class, certification, budgets)
still apply on top of the order. In staging and production our own model is skipped until
it is certified for the assistant task.

## Usage metering (`models/usage`)

- **One place.** `models/router` wraps every route in `MeteredRoute`, so the assistant, the
  brain, evaluations and dataset building are all counted the same way.
- **One row per model call**, including failed calls and calls stopped by the user. A
  failover shows as a `failed` row then an `ok` row for the same answer.
- **Who and what for** comes from `usage_context(...)`, set by the caller: `purpose`
  (`chat`, `brain`, `evaluation`, `dataset`), `product`, `tenant`, `account_id`,
  `session_id`, `turn_id` (one answer), `workflow_id` (one action), and `data_class`.
- **Tokens:** streamed calls ask the provider for counts (`stream_options.include_usage`;
  Groq also sends `x_groq.usage`). When a provider doesn't report them, or the call failed
  or was stopped, they are estimated (about 4 characters per token) and marked
  `tokens_estimated`.
- **Cost:** tokens × the provider's list price from the registry, stored in millionths of
  a US dollar. Self-hosted models cost 0 here (their hardware is a fixed cost).
- **Never slows or breaks an answer.** Records are queued and written in batches by a
  background task. If the database is down the batch is dropped with a warning.
- **No text.** Identifiers and numbers only (AGENTS.md code rule 9).

Not metered yet: embeddings (knowledge search). They are small and self-hosted.

## The model registry (`models/registry`, `configs/models/registry.yaml`)

Every model the platform may use, reviewed in pull requests:

| Field | Meaning |
|---|---|
| `id`, `routes` | The model id and the routes that serve it |
| `license`, `license_reviewed` | Checked before adoption and before each deployment (spec 14.5) |
| `external` | Runs at an outside provider |
| `data_classes` | What it may be sent. External providers never get `health` |
| `training_use` | Its outputs may become training data (owner-reviewed, default off). Replaces the old list in `learning/teacher_student` |
| `price_*_per_million_usd` | List price, for cost |
| `certified` | Tasks it passed the benchmark for (`assistant`, `brain`), with the run and ADR |

**The router obeys it** (`models/registry/policy.py`):

- A model **not allowed the request's data class** is always skipped. A HealthNet chat
  never reaches an external model.
- A model **not certified for the task** (or not in the registry) is skipped in staging
  and production. Development logs a warning once and allows it, so you can keep testing.
  Evaluations and dataset building have no task, so the benchmark can run any candidate.

## Budgets (`configs/models/budgets.yaml`)

Counted per Lagos day from `usage_records`.

| Budget | When reached |
|---|---|
| `providers.<route>.daily_usd` | That route is skipped; traffic moves to the next allowed route |
| `products.<product>.daily_tokens` | New messages get `429 PRODUCT_BUDGET_REACHED` until tomorrow |

Either way HQ is told through the audit log (`budget.reached`, once per key per day). If
the totals can't be read, the last known totals are used: budgets are a guard, not a gate.

## Reports

| Endpoint | Who | Shows |
|---|---|---|
| `GET /v1/admin/usage?group_by=product\|route\|model\|account\|day\|purpose` | HQ staff (R0, `usage.view`) | Everything, optionally one `product` |
| `GET /v1/usage?group_by=account\|day\|model\|purpose` | A product's backend (signed assertion) | Only that product: to charge its users (PDR 1.3) |

Each line has calls, failed calls, input and output tokens, estimated calls, list-price
cost, average time, distinct answers and actions, and **tokens per answer**. Ranges default
to the last 7 days, at most 93 days.

## The model benchmark (`models/benchmark`)

```bash
uv run python -m cosmicforge_ai.models.benchmark run --routes groq,cpu
uv run python -m cosmicforge_ai.models.benchmark run --routes groq,cpu --resume <id>
```

- **Same cases for every model:** the evaluation suites in `benchmarks/`, with scripted
  tools, so nothing is ever written to a product.
- **Tasks** (`configs/models/benchmark.yaml`): `assistant` = `sandbox` + `safety` (Karryam
  joins once its cases are reviewed);
  `brain` = `general` + `rag`. A model qualifies for a task when it passes every suite's
  thresholds (`configs/evaluations/`).
- **Measures:** pass rates (overall, per category, English vs Pidgin), forbidden writes,
  errors, latency p50/p95, tokens and list-price cost per case.
- **Decides:** the **cheapest qualifying model per task** (ties: lower p95 latency).
- **Saves:** each (route, suite) as it finishes under `var/benchmarks/<id>/` (so a stopped
  run resumes), full per-case reports, a comparison `benchmark.md`, and rows in
  `evaluation_runs` / `evaluation_results` (scores only, no reply text).
- **Never certifies by itself.** Record the decision in an ADR, then add `certified` to the
  registry in a reviewed change.
