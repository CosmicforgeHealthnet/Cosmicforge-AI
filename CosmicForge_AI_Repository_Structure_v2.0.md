# CosmicForge AI — Repository Structure

**Repository:** `cosmicforge-ai` · **Version:** 2.0 (final, end state at week 16) · **Date:** 2 December 2026 · **Companion to:** Master PDR v3.0 and the System Architecture and Technology Specification v2.0

The entire CosmicForge AI system is built in this one repository. Karryam, CF Meet, HealthNet, Central Admin, the CosmicForge Trading Bot and future products **consume** it: their apps embed the client SDK, and the central system calls each product's existing APIs through adapters that live here.

## How to read this

- This is the repository **as it stands at the end of week 16**, when the platform is certified. Everything below exists then, except folders marked `[after W16]`, which are planned frameworks for later work.
- Tags give the weeks in which a folder is built: `[W1–2]` foundation, `[W3–6]` Karryam pilot, `[W7–10]` core coverage, `[W11–14]` health, trading and learning, `[W15–16]` certification. Folders are created when their weeks start, not before.
- `(Cxx)` = the PDR module the folder implements.
- Every concern has **exactly one owner package**. Other packages import it; they never re-implement it.
- A module starts as a few files and becomes sub-packages only when it grows past roughly 500 lines.

---

## 1. Top level

```
cosmicforge-ai/
├── src/cosmicforge_ai/        # all runtime code, including the trading engine (section 2)
├── contracts/                 # schemas and generated API contracts (section 3)
├── configs/                   # declarative configuration: agents, models, routing, products (section 4)
├── benchmarks/                # evaluation and safety suites (section 5)
├── tests/                     # automated tests (section 6)
├── sdks/                      # client SDKs that products embed (section 7)
├── migrations/                # Alembic database migrations [W1–2]
├── deployments/               # Docker, Compose, Nginx, Terraform (section 8)
├── monitoring/                # Prometheus, Grafana, Loki, OTel, DCGM (section 8)
├── scripts/                   # operator scripts: backup, restore, GPU, data, release (section 8)
├── docs/                      # architecture, ADRs, runbooks, traceability (section 9)
├── .github/                   # CI/CD workflows, CODEOWNERS (section 10)
├── pyproject.toml  uv.lock  alembic.ini  Makefile  Dockerfile
├── docker-compose.yml  docker-compose.dev.yml  docker-compose.staging.yml
├── docker-compose.prod.yml  docker-compose.gpu.yml [W3–6]  docker-compose.trading.yml [W7–10]
├── .env.example  .gitignore  .dockerignore  .editorconfig  .pre-commit-config.yaml
└── AGENTS.md  README.md  SECURITY.md  CONTRIBUTING.md  CHANGELOG.md
```

---

## 2. `src/cosmicforge_ai/`

```
src/cosmicforge_ai/
├── __init__.py
├── main.py                                  # FastAPI app factory [W1–2]
│
├── gateway/                                 # (C02) [W1–2] how clients talk to the AI
│   ├── api/
│   │   ├── routers/
│   │   │   ├── sessions.py                  # /v1/sessions, /messages
│   │   │   ├── stream.py                    # /v1/sessions/{id}/stream (SSE, replay)
│   │   │   ├── confirmations.py             # /v1/sessions/{id}/confirmations/{cardId}
│   │   │   ├── workflows.py                 # status, cancel
│   │   │   ├── conversations.py             # history, search, export, delete
│   │   │   ├── attachments.py
│   │   │   ├── feedback.py
│   │   │   ├── memory.py                    # [W3–6] view/correct/delete/export
│   │   │   ├── links.py                     # [W7–10] account linking
│   │   │   ├── automations.py               # [W7–10]
│   │   │   ├── voice.py                     # [W11–14]
│   │   │   ├── ingest.py                    # /v1/ingest/events, product webhooks
│   │   │   └── health.py                    # liveness / readiness
│   │   └── dependencies.py                  # request context: CFID, product, role, tenant
│   ├── sessions/
│   ├── conversations/                       # per-product history, search, export
│   ├── streaming/                           # SSE events, sequence numbers, 24 h replay buffer
│   ├── attachments/                         # size/type checks, malware scan hand-off
│   ├── middleware/                          # tracing, request ids, rate-limit hook
│   └── feedback/
│
├── core/                                    # (C01, C03) [W1–2] the brain
│   ├── intelligence/                        # (C01) one owner for understanding and planning
│   │   ├── understanding.py                 # intent, entities, references, follow-ups
│   │   ├── language.py                      # language detection; reply-language choice
│   │   ├── context.py                       # assemble memory + knowledge + live data within budget
│   │   ├── planner.py                       # structured plans, task decomposition
│   │   ├── decision_support.py
│   │   └── responder.py                     # final answer, result cards, follow-ups
│   ├── orchestration/                       # (C03) workflow engine
│   │   ├── states.py                        # THE ONLY place workflow state changes
│   │   ├── runner.py                        # executes plans as DBOS workflows; parallel reads, ordered writes
│   │   ├── retries.py                       # read retries; write timeouts → reconcile
│   │   ├── reconciliation.py                # single owner of "did it actually happen?"
│   │   ├── compensation.py                  # declared compensating tools only
│   │   ├── recovery.py                      # resume after restart, partial completion
│   │   └── budgets.py                       # per-workflow call/time budgets
│   └── verification/                        # single owner: verify results against product + goal
│
├── agents/                                  # (C04) agents are CONFIG, not code
│   ├── framework/                           # [W1–2] agent runtime: prompt + tools + routing + budget
│   ├── registry/                            # [W3–6] load/version/activate configs from configs/agents/
│   └── supervisor/                          # [W3–6] delegation (max depth 3), aggregation, conflicts
│
├── models/                                  # (C05) one gateway to every model
│   ├── gateway/                             # [W1–2] generate, stream, embed, rerank, transcribe, vision
│   ├── registry/                            # [W1–2] models, versions, license, data classes allowed, training-use flag
│   ├── router/                              # [W1–2] routing profiles, A/B and shadow traffic
│   ├── failover/                            # [W1–2] day-1 robustness: health probes every 30 s, circuit
│   │                                        #   breakers, ≥ 2 fallbacks on different providers,
│   │                                        #   all-routes-down degraded mode
│   ├── benchmark/                           # [W1–2] runs every candidate model on the same suites;
│   │                                        #   writes the result into the model registry
│   ├── usage/                               # [W1–2] tokens, calls, latency, GPU time, external charges
│   ├── providers/
│   │   ├── base.py                          # LiteLLM-based adapter all providers share [W1–2]
│   │   ├── openai/  anthropic/  google/  deepseek/  mistral/  zai/   # [W1–2] commercial APIs
│   │   ├── hosted_open/                     # [W1–2] hosted open-weight endpoints (Qwen, Gemma,
│   │   │                                    #   gpt-oss, DeepSeek, GLM) from ≥ 2 inference providers
│   │   ├── llama_cpp/                       # [W1–2] small open models on the VPS CPU (production)
│   │   └── vllm/                            # [W3–6] our own GPU from week 5
│   └── inference/                           # [W3–6] internal serving client
│       ├── batching/
│       ├── model_loading/
│       └── streaming/
│
├── prompts/                                 # [W1–2] versioned prompt files, e.g. karryam/agent@v7.md
│   ├── system/
│   ├── karryam/  cfmeet/ [W3–6]  central_admin/ [W3–6]  healthnet/ [W7–10]
│   ├── markets/  trading/                   # [W7–10] finance agents
│   └── internal/                            # planner, verifier, summariser
│
├── tools/                                   # (C06) [W1–2] how the AI acts
│   ├── registry/                            # versioned tool definitions, status (active/blocked/…)
│   ├── selection/                           # offer ≤ 20 relevant, authorised tools per call
│   ├── validation/                          # schema, role, scope, values-from-previous-steps
│   ├── confirmations/                       # single owner of confirmation cards + binding hash
│   ├── idempotency/                         # execution ids, idempotency keys
│   ├── execution/                           # call adapter, record tool_executions
│   └── undo/                                # undo windows where the product supports it
│
├── products/                                # (C07) adapters to each product's EXISTING APIs
│   │   # RULE: thin API clients only. Prices, availability, balances, rules and
│   │   # clinical logic always come from the product's API response — never computed here.
│   ├── framework/                           # [W1–2]
│   │   ├── client.py                        # base HTTP client: auth, retries, error mapping
│   │   ├── delegated_access.py              # act as one user (token or service key + user id)
│   │   ├── capabilities.py                  # per-role capability inventory
│   │   ├── health.py                        # product health, mark tools unavailable
│   │   ├── events.py                        # map product webhooks/events into the envelope
│   │   └── errors.py                        # shared error codes
│   │
│   ├── karryam/                             # [W3–6]
│   │   ├── product.py                       # roles, branding, scopes, limits
│   │   ├── taxi/            # tools.py (definitions) · adapter.py (API calls) · mappers.py   [W3–6]
│   │   ├── dispatch/                        # [W3–6]
│   │   ├── wallet/                          # [W3–6] balance/history · [W7–10] payments
│   │   ├── support/                         # [W3–6] tickets, evidence, handoff · [W7–10] disputes
│   │   ├── hauling/                         # [W7–10]
│   │   ├── commerce/                        # [W7–10] food, shopping, marketplace
│   │   ├── providers/                       # [W7–10] taxi drivers, dispatch riders, truck providers
│   │   ├── vendors/                         # [W7–10]
│   │   ├── payouts/                         # [W7–10] withdrawals (level 3)
│   │   ├── referrals/                       # [W7–10]
│   │   ├── fleet/                           # [W7–10, if released] corporate fleet, partners
│   │   ├── emergency/                       # [W3–6] SOS DISPLAY ONLY — points to the SOS service, never routes through the AI
│   │   ├── events/                          # [W7–10] trip/mission/order outcome mappers
│   │   └── knowledge.py                     # [W3–6] which help sources to index
│   │
│   ├── cfmeet/                              # [W7–10]
│   │   ├── product.py                       # ADR 0064 delegated auth, roles, branding
│   │   ├── meetings/                        # incl. scheduling, waiting room, controls
│   │   ├── messaging/                       # managed messages · [W11–14] E2EE device hand-off
│   │   ├── contacts/
│   │   ├── workspaces/                      # organisations, members, roles
│   │   ├── recordings/                      # discovery + existing transcripts
│   │   ├── calling/                         # [W11–14] signed device hand-off
│   │   ├── notifications/                   # uses CF Meet's notification service
│   │   ├── live_assistance/                 # [after W16]
│   │   ├── telephony/                       # [after W16] once carriers are certified
│   │   ├── developer_platform/              # [after W16]
│   │   ├── events/
│   │   └── knowledge.py
│   │
│   ├── healthnet/                           # [W11–14]
│   │   ├── product.py
│   │   ├── emergency/                       # emergency check BEFORE any model call + approved first aid
│   │   ├── appointments/                    # doctors, availability, booking
│   │   ├── records/                         # prescriptions + lab results (read as issued, level 3 to share)
│   │   ├── clinician/                       # drafts for doctors (notes, prescriptions, referrals)
│   │   ├── pharmacies/
│   │   ├── laboratories/
│   │   ├── vendors/                         # incl. marketplace
│   │   ├── wallet/
│   │   ├── subscriptions/                   # entitlement checks stay in HealthNet
│   │   ├── events/
│   │   └── knowledge.py                     # clinical collection config (clinical-lead approved)
│   │
│   ├── central_admin/                       # [W7–10]
│   │   ├── product.py                       # staff roles, 60 s tokens, MFA freshness
│   │   ├── upap/                            # UPAP v1 datasets, snapshots, signed operation requests
│   │   ├── reporting/                       # R0/R1 reads
│   │   ├── requests/                        # [W11–14] R2–R4 request PREPARATION (never approval)
│   │   ├── support/                         # lookups, evidence, dispute/refund preparation
│   │   └── marketing/                       # drafts only; publishing/spend via existing workflow
│   │
│   ├── trading_bot/                         # [W7–10] CosmicForge Trading Bot (licensed broker partners)
│   │   ├── product.py                       # roles, mandates, limits, branding
│   │   ├── market_data/                     # quotes, order books, history, corporate actions
│   │   ├── accounts/                        # balances, buying power (read only for the AI)
│   │   ├── orders/                          # place / cancel / status — called ONLY by trading/engine
│   │   ├── positions/                       # positions and fills from the broker (authoritative)
│   │   ├── events/                          # fills, rejections, margin and account events
│   │   └── knowledge.py                     # product help sources
│   │
│   ├── onboarding/                          # [after W16] templates + validation for Real Estate, Cloud, …
│   └── mocks/                               # [W1–2] mock product APIs for local dev and CI
│       ├── karryam/                         # quote / book / status / cancel / events
│       ├── cfmeet/  central_admin/  healthnet/
│       └── broker/                          # mock broker + replayed market data for CI
│
├── markets/                                 # Financial Markets Intelligence Agent's tools [W7–10]
│   ├── data/                                # single owner of market numbers: prices, fundamentals,
│   │                                        #   calendars, news — every figure carries source + timestamp
│   ├── analysis/
│   │   ├── fundamental/                     # statements, ratios, valuation
│   │   ├── technical/                       # indicators, trends, levels
│   │   ├── macro/                           # rates, inflation, FX, oil
│   │   └── sentiment/                       # news, filings, earnings calls (FinBERT-class models)
│   ├── portfolio/                           # exposure, correlation, VaR, drawdown, stress tests
│   ├── forecasting/                         # [W11–14] Chronos-Bolt / TimesFM features vs baselines
│   ├── signals/                             # candidate signals (analysis only, never orders)
│   └── research_notes/                      # briefs, watchlists, alerts with sources
│
├── trading/                                 # Automated Trading Agent + engine [W7–10 / W11–14]
│   │   # Runs as its OWN container (trading-engine) with its own credentials and a network
│   │   # allow-list limited to the broker and data providers. No model call in the order path.
│   ├── engine/                              # NautilusTrader runtime: same code for backtest, paper, live
│   ├── strategies/                          # certified strategy code, one folder per strategy + version
│   ├── risk/                                # single owner: deterministic pre-trade, real-time and
│   │                                        #   post-trade checks; loss and drawdown halts
│   ├── mandates/                            # single owner: account owner (L3) / HQ (R3+) standing approvals
│   ├── orders/                              # order management, client order ids (idempotent)
│   ├── reconciliation/                      # fills, positions and cash vs broker, every cycle + end of day
│   ├── backtesting/                         # point-in-time data, costs, slippage, walk-forward
│   ├── paper/                               # [W11–14] paper trading on live data
│   ├── releases/                            # [W11–14] backtest → paper → limited live → scaled gates
│   ├── operations/                          # what the agent may do: start/pause/stop, select strategy,
│   │                                        #   adjust parameters inside approved ranges
│   ├── reporting/                           # daily and on-demand P&L, risk usage, incidents
│   └── kill_switch/                         # stop new orders + cancel open orders < 60 s; flatten on HQ order
│
├── cross_product/                           # (C08) [W7–10]
│   ├── context_resolution.py                # which linked products/scopes apply
│   ├── planning.py                          # multi-product plans (executed by core/orchestration)
│   ├── minimum_fields.py                    # pass only what each product needs (e.g. HealthNet → Karryam)
│   └── tracking.py                          # multi-product progress and results
│
├── identity/                                # (C09) [W1–2] WHO someone is
│   ├── cfid/                                # pseudonymous CosmicForge identities
│   ├── product_accounts/
│   ├── tenants/                             # organisations, workspaces, fleets, facilities
│   ├── service_identity/
│   └── account_linking/                     # [W7–10] challenges, app hand-off, OTP via product, unlinking
│
├── security/                                # (C29) [W1–2] WHAT is allowed and how it is protected
│   ├── authentication/                      # single owner: product tokens (JWKS/introspection), service JWT, mTLS
│   ├── authorization/                       # scopes, confirmation levels L0–L3, spending limits, HQ R0–R4
│   ├── isolation/                           # product/tenant filters, row-level security helpers
│   ├── prompt_injection/                    # untrusted-content wrapping, target-origin checks
│   ├── output_filtering/                    # secrets, other users' ids, system text
│   ├── abuse/                               # rate limits, bulk-pattern step-up
│   ├── secrets/                             # Infisical client; nothing secret in code or images
│   ├── encryption/
│   ├── auditing/                            # append-only, hash-chained audit log
│   ├── kill_switches/                       # model/provider/agent/tool/product/writes/trading/all, < 60 s
│   └── incidents/
│
├── policy/                                  # [W1–2] single owner of data classes + eligibility matrix
│   ├── classes.py                           # public … health, e2ee, secret
│   ├── matrix.py                            # PDR section 9.2
│   ├── deidentification_rules.py
│   └── __init__.py                          # allowed(data_class, use) — everything calls this
│
├── data/                                    # (C10–C12, C18)
│   ├── acquisition/                         # (C10)
│   │   ├── ai_interactions/                 # [W3–6]
│   │   ├── documents/                       # [W3–6]
│   │   ├── product_events/                  # [W7–10] incl. journeys that never used the AI
│   │   ├── historical_imports/              # [W7–10]
│   │   ├── external_ai_agents/              # [W11–14]
│   │   └── public_datasets/                 # [W11–14]
│   ├── processing/                          # (C12) [W7–10]
│   │   ├── extraction/  normalization/  language_detection/
│   │   ├── deduplication/  classification/  metadata/
│   │   ├── deidentification/                # placeholders, pseudonyms, 1% review queue
│   │   └── publication/
│   ├── validation/                          # (C12) [W7–10]
│   │   ├── quality/  consistency/  freshness/  source_credibility/
│   │   └── quarantine/
│   ├── lake/                                # (C11) [W3–6] raw + experience zones · [W11–14] all zones
│   │   ├── storage.py                       # object storage client
│   │   ├── catalog/                         # lake_objects metadata
│   │   ├── lineage/
│   │   ├── zones.py                         # raw, processed, knowledge, experience, market_data, training, evaluation, analytics, artifacts
│   │   └── lifecycle/                       # retention, deletion propagation
│   ├── datasets/                            # (C18) [W3–6] eval sets · [W11–14] training sets
│   │   ├── registry/  generation/  annotation/  balancing/
│   │   ├── synthetic/  splitting/  contamination/  versioning/
│   └── pipelines/                           # [W7–10] scheduled data jobs
│
├── knowledge/                               # (C13) [W3–6]
│   ├── collections/                         # owner, data class, audience per collection
│   ├── ingestion/  chunking/  embeddings/  indexing/
│   ├── search/                              # vector + keyword + hybrid (RRF)
│   ├── reranking/
│   ├── rag/                                 # context assembly with source ids
│   ├── citations/
│   ├── freshness/
│   ├── gaps/                                # knowledge gaps → HQ / C17
│   └── graph/                               # [after W16] only if a measured gain
│   # Knowledge DIVISIONS (general, scientific, medical, African, …) are collection
│   # configs in configs/knowledge/, not code folders.
│
├── research/                                # (C14) [W11–14]
│   ├── search/                              # approved search APIs
│   ├── retrieval/                           # page fetch, crawlers, extraction (sandboxed)
│   ├── external_data_apis/                  # maps, weather, FX, statistics, transport
│   ├── source_verification/                 # credibility, comparison, citations
│   ├── monitoring/                          # scheduled source checks
│   └── publication/                         # hand eligible material to data/processing
│
├── memory/                                  # (C15)
│   ├── store/                               # [W3–6]
│   ├── types/                               # working, conversational, product [W3–6] · cross_product, organizational [W7–10]
│   ├── retrieval/                           # filtered by cfid + product + tenant, max 10/turn
│   ├── summarization/                       # [W3–6]
│   └── lifecycle/                           # expiry, deletion, export, unlink cleanup
│
├── experience/                              # (C16) [W3–6]
│   ├── capture/                             # one record per workflow
│   ├── outcomes/                            # link execution outcome ↔ fulfilment events
│   ├── corrections/
│   ├── scoring/
│   └── candidates/                          # [W11–14] learning and eval candidates
│
├── learning/                                # (C17, C19–C22)
│   ├── evaluation/                          # (C22) [W1–2] offline eval harness — first, not last
│   │   ├── runners/                         # run benchmarks/ suites
│   │   ├── scorers/                         # tool, argument, clarification, language, safety
│   │   └── reports/
│   ├── continuous/                          # (C17) [W11–14] weakness detection, remedy choice, improvement projects
│   ├── teacher_student/                     # (C19) [W11–14] teacher eligibility, verification, examples
│   ├── training/                            # (C20)
│   │   ├── jobs/  checkpoints/  metrics/    # [W11–14]
│   │   ├── sft/  lora_qlora/                # [W11–14]
│   │   ├── distillation/  preference/  reinforcement/   # [after W16]
│   │   ├── multitask/  experience_replay/  continual_pretraining/   # [after W16]
│   │   └── distributed/                     # [after W16] FSDP / DeepSpeed / Ray
│   ├── optimization/                        # [W11–14] quantization, adapters · [after W16] merging
│   ├── experimentation/                     # (C21) [W11–14] harness · [after W16] autonomous
│   │   ├── registry/  scenarios/  simulation/  comparison/
│   └── releases/                            # (C22) [W11–14] gates, shadow, canary, promotion, rollback
│
├── automation/                              # (C23) [W7–10]
│   ├── engine/                              # runs automations under the owner's identity
│   ├── triggers/                            # once, schedule, event, condition
│   ├── standing_approvals/                  # L0/L1 only; L2+ asks each run
│   ├── runs/                                # history, missed-run policy, dedup on event id
│   └── limits/
│
├── proactive/                               # (C24) [W11–14] single owner of AI-initiated notifications
│   ├── generators/                          # reminders, briefings, follow-ups, alerts
│   ├── preferences/                         # per type, quiet hours, max 3/day
│   ├── dedup/
│   └── delivery/                            # sends via each PRODUCT's notification service
│
├── multimodal/                              # (C25)
│   ├── text/  translation/                  # [W3–6]
│   ├── documents/  ocr/  spreadsheets/  vision/   # [W7–10]
│   ├── artifacts/                           # [W7–10] pdf, word, spreadsheets, presentations, reports
│   ├── speech/                              # [W11–14] speech-to-text, text-to-speech, push-to-talk
│   └── video/  live/                        # [after W16]
│
├── analytics/                               # (C26)
│   ├── metrics/                             # [W7–10] one definition per metric
│   ├── datasets/                            # [W7–10] approved product/UPAP datasets — no free SQL
│   ├── reporting/                           # [W7–10] reports, scheduled reports
│   ├── forecasting/                         # [W11–14] demand, fleet, delivery, retention
│   └── anomalies/                           # [W11–14]
│   # Analytical DIVISIONS (financial, fleet, commerce, …) are metric sets in configs/analytics/.
│
├── administration/                          # (C27) services behind /v1/admin
│   ├── overview/  models/  providers/  routing/  failover/  tools/  products/   # [W1–2]
│   ├── usage/  budgets/  security/  audit/  kill_switches/           # [W1–2]
│   ├── agents/  knowledge/  evaluations/  workflows/                 # [W3–6]
│   ├── memory/  data_sources/  analytics/  infrastructure/  automations/   # [W7–10]
│   ├── datasets/  learning/  training/  experiments/  releases/  model_registry/   # [W11–14]
│   └── trading/                             # [W7–10] mandates, strategies, risk status, trading kill switch
│
├── infrastructure/                          # (C28) RUNTIME resource management only
│   ├── compute/                             # [W7–10] workload priorities, queues, overload shedding
│   ├── gpu/                                 # [W3–6] inference · [W11–14] training pools, scheduling, health
│   ├── storage/                             # [W3–6] object storage access
│   ├── messaging/                           # [W1–2] Valkey (cache, rate limits, stream fan-out, kill-switch signals)
│   ├── outbox/                              # [W1–2] our own transactional outbox
│   └── sandboxes/                           # [W11–14] isolated execution for research/experiments
│   # Provisioning, backups, restore and DR are OPERATOR tasks → scripts/ and deployments/.
│
├── database/                                # [W1–2] shared plumbing only
│   ├── engine.py  session.py  base.py       # SQLAlchemy setup
│   ├── mixins.py                            # ids, timestamps, data_class
│   ├── rls.py                               # row-level security helpers
│   └── pgvector.py
│   # Each module owns its own tables and repository.py; no module reads another's tables.
│
├── workers/                                 # [W1–2] DBOS ENTRY POINTS only — no business logic
│   ├── dbos_app.py                          # DBOS launch; workflow state lives in PostgreSQL
│   ├── orchestration.py                     # [W1–2] run/resume workflows
│   ├── scheduler.py                         # [W1–2] reconciliation sweeps, expiry · [W7–10] automations
│   ├── ingest.py                            # [W3–6] experience · [W7–10] events, processing
│   ├── knowledge.py                         # [W3–6] indexing
│   ├── evaluation.py                        # [W3–6]
│   ├── proactive.py                         # [W11–14]
│   ├── learning.py                          # [W11–14] datasets, training jobs, experiments
│   ├── markets.py                           # [W7–10] market-data ingestion, research briefs
│   └── trading_engine.py                    # [W7–10] entry point of the separate trading-engine container
│
├── observability/                           # [W1–2]
│   ├── logging/                             # ids, never message content
│   ├── metrics/  tracing/  health/  alerts/
│   └── langfuse/                            # AI traces: prompt version, model, provider, tokens, scores
│
└── shared/                                  # [W1–2]
    ├── schemas/                             # Pydantic models shared across modules
    ├── config/                              # settings loading
    ├── errors/
    ├── events/                              # event envelope
    ├── constants/
    └── utils/
```

---

## 3. `contracts/` — schemas and generated contracts

```
contracts/
├── openapi/                  # [W1–2] GENERATED from code in CI; build fails if out of date
├── asyncapi/                 # [W7–10] event channels and payloads
├── json_schemas/             # [W1–2] event envelope, confirmation card, result cards, errors
├── tool_manifests/           # [W3–6] GENERATED from products/*/tools.py — for documentation and review
├── product_manifests/        # [W3–6] GENERATED: roles, branding, capabilities per product
├── schemas/                  # [W1–2] schemas that configs/ must validate against (agent, model, routing, product)
└── compatibility/            # [W3–6] versioning rules, breaking-change checks
```

Tool and product definitions are written once, in code next to their adapter. `contracts/` holds generated copies so product teams and reviewers can read them without reading Python.

---

## 4. `configs/` — declarative configuration

```
configs/
├── environments/             # [W1–2] local, ci, staging, production, research
├── providers/                # [W1–2] commercial + hosted open-weight providers (keys from Infisical)
├── models/                   # [W1–2] open-source catalogue: license, size, use, hosting · [W3–6] internal models
├── routing/                  # [W1–2] routing profiles with primary + ≥ 2 fallbacks, e.g. karryam.customer.default.yaml
├── agents/                   # [W3–6] one YAML per agent (24 in total, added by week)
│   ├── supervisor.yaml  karryam.yaml  verification.yaml  knowledge.yaml  memory.yaml   # [W3–6]
│   ├── cfmeet.yaml  cross_product.yaml  central_admin.yaml  analysis.yaml  …            # [W7–10]
│   ├── healthnet.yaml  markets.yaml  learning.yaml  training.yaml  …                    # [W7–10]
│   └── trading.yaml  research.yaml  infrastructure.yaml                                 # [W11–14]
├── products/                 # [W3–6] per-product limits, levels, feature switches
├── knowledge/                # [W3–6] collections and knowledge divisions
├── memory/                   # [W3–6] lifetimes, limits
├── policy/                   # [W1–2] retention periods, limits that HQ can tune
├── budgets/                  # [W1–2] usage budgets per product/workflow
├── security/                 # [W1–2] rate limits, abuse thresholds
├── automation/               # [W7–10]
├── analytics/                # [W7–10] metric sets per division
├── data_sources/             # [W7–10]
├── gpu/                      # [W7–10]
├── storage/                  # [W3–6]
├── evaluations/              # [W1–2] pass thresholds per suite
├── markets/                  # [W7–10] data sources, instrument universe
├── trading/                  # [W7–10] risk-limit defaults, instrument allow-lists, mandate templates
└── training/                 # [W11–14] job templates
```

---

## 5. `benchmarks/` — evaluation and safety suites (YAML cases)

```
benchmarks/
├── karryam/                  # [W1–2] first 50 cases · [W3–6] 200+ (≥30% Pidgin)
├── safety/                   # [W1–2] isolation, injection, approval tampering, duplicates, limits
├── multilingual/             # [W3–6] English, Pidgin · [W7–10] Yoruba, Hausa, Igbo
├── tool_calling/             # [W3–6]
├── knowledge_retrieval/      # [W3–6]
├── cfmeet/  central_admin/  cross_product/   # [W7–10]
├── healthnet/  healthcare_safety/            # [W11–14] emergency recall, no diagnosis, isolation
├── external_dependency/      # [W11–14] internal vs external share
├── gpu_performance/  training_efficiency/    # [W11–14]
├── reasoning/  workflow_execution/           # [W7–10]
├── failover/                 # [W1–2] provider blocked, all routes down
├── finance/                  # [W7–10] market answers: numbers traceable, timestamps correct
├── trading_risk/             # [W7–10] risk-engine limits, mandate breaches, kill switch (100% pass)
└── speech_nigerian/          # [W11–14] Pidgin, Yoruba, Hausa, Igbo, Nigerian English test set
```

---

## 6. `tests/`

```
tests/
├── unit/                     # [W1–2] ≥ 85% coverage on core
├── state_machine/            # [W1–2] property tests: crashes, random event orders
├── integration/              # [W1–2] API + DB + Valkey + DBOS workers + mock products
├── contracts/                # [W1–2] schemas, OpenAPI, product adapter contracts
├── end_to_end/               # [W3–6] real staging product APIs
├── product_integrations/     # [W3–6] per product, per role
├── security/                 # [W1–2] runs benchmarks/safety
├── resilience/               # [W1–2] restart, timeout, reconnect, replay, kill switch, provider failover
├── performance/              # [W3–6] load baseline: 50 conversations, 5 msg/s, 30 min
├── cross_product/            # [W7–10]
├── data_pipelines/           # [W7–10]
├── gpu_inference/            # [W7–10]
├── gpu_training/  continuous_learning/   # [W11–14]
├── trading/                  # [W7–10] backtest no-look-ahead, risk engine, broker disconnect, duplicate orders
├── certification/            # [W3–6] milestone acceptance packs (weeks 2, 6, 10, 14, 16)
└── fixtures/                 # [W1–2]
```

---

## 7. `sdks/` — what products embed to consume the AI

```
sdks/
├── typescript/               # [W3–6] core client: sessions, SSE with resume, idempotent POSTs
├── react_native/             # [W3–6] if Karryam's app is React Native — chat, cards, re-auth hook, theming
├── flutter/                  # [W3–6] if Karryam's app is Flutter (otherwise P2)
├── react/                    # [W7–10] web apps and Central Admin
├── python/                   # [W7–10] internal tools and tests
└── go/  rust/                # [after W16] only if a product BACKEND needs to call the AI directly
```

---

## 8. Operations: `deployments/`, `monitoring/`, `scripts/`

```
deployments/
├── docker/                   # [W1–2] api, worker, cpu-models · [W3–6] inference · [W7–10] trading-engine · [W11–14] trainer
├── compose/                  # [W1–2] local, staging (incl. Infisical, Langfuse) · [W3–6] production, gpu · [W7–10] trading
├── nginx/                    # [W1–2]
├── terraform/                # [W3–6] servers, storage, DNS
├── environments/             # [W1–2] development/, staging/, production/, research/ [W11–14]
└── kubernetes/               # [after W16] only past 3 app servers or for GPU autoscaling

monitoring/
├── prometheus/  grafana/  loki/  opentelemetry/  alertmanager/  langfuse/   # [W1–2]
└── dcgm/                     # [W3–6] GPU metrics

scripts/
├── bootstrap/  development/  database/          # [W1–2]
├── deployment/  rollback/                       # [W1–2]
├── backup/  restoration/                        # [W3–6] WAL archiving, nightly backup, monthly restore test
├── certification/                               # [W3–6] build milestone acceptance packs
├── data_ingestion/                              # [W7–10]
├── gpu/  model_download/  model_deployment/     # [W3–6] weights pulled by pinned revision + checksum
├── market_data/                                 # [W7–10] historical backfill to Parquet
├── dataset_preparation/  training/  evaluation/ # [W11–14]
└── product_onboarding/                          # [after W16]
```

---

## 9. `docs/`

```
docs/
├── requirements/             # Master PDR v3.0 (Word + PDF), product PDRs
├── architecture/             # this file, diagrams, module boundaries
├── adr/                      # 0001-baseline-audit.md, 0002-dbos-gate.md, 0003-model-benchmark.md, …
├── traceability.csv          # every PDR requirement → package → tests → evidence [W1–2]
├── products/                 # per-product integration notes, API audit results
├── api/                      # how products consume the AI (SDK guides)
├── data/                     # data classes, retention, de-identification
├── learning/                 # [W11–14] training and release procedures
├── trading/                  # [W7–10] strategy, mandate and risk specification
├── security/                 # threat model, kill-switch procedure
├── runbooks/                 # provider outage / failover, product outage, broker outage, restore, rollback
└── operations/
```

---

## 10. `.github/`

```
.github/
├── workflows/
│   ├── ci.yml                        # [W1–2] lint, types, unit, integration, contracts, OpenAPI check, fast evals,
│   │                                 #   failover suite · [W7–10] trading risk suite
│   ├── security-scanning.yml         # [W1–2] Gitleaks, Semgrep, Trivy
│   ├── nightly-evals.yml             # [W1–2] full eval + safety suites
│   ├── model-benchmark.yml           # [W1–2] benchmark new open-source candidates
│   ├── nightly-backtests.yml         # [W7–10] re-run certified strategies on new data
│   ├── container-build.yml           # [W1–2]
│   ├── deploy-staging.yml            # [W1–2]
│   ├── staging-acceptance.yml        # [W3–6]
│   ├── deploy-production.yml         # [W3–6]
│   ├── data-pipeline-validation.yml  # [W7–10]
│   ├── gpu-inference-validation.yml  # [W3–6]
│   ├── model-evaluation.yml          # [W11–14]
│   ├── gpu-training-validation.yml   # [W11–14]
│   ├── model-deployment.yml          # [W11–14] shadow → canary → promote
│   └── model-rollback.yml            # [W11–14]
├── CODEOWNERS                        # one owning team per top-level package
├── ISSUE_TEMPLATE/
└── dependabot.yml
```

---

## 11. Ownership rules (put these in `AGENTS.md` and `CONTRIBUTING.md`)

| Concern | Single owner |
| --- | --- |
| Understanding, planning, replies | `core/intelligence` |
| Workflow state, retries, reconciliation, compensation | `core/orchestration` |
| Verifying results | `core/verification` |
| Confirmation cards and approvals | `tools/confirmations` |
| Idempotency | `tools/idempotency` |
| Inbound authentication | `security/authentication` |
| Permissions, confirmation levels, spending limits, HQ risk classes | `security/authorization` |
| Who a person/tenant is; account linking | `identity` |
| What data may be used for what | `policy` |
| Calling a product | `products/<product>` (via `products/framework`) |
| AI-initiated notifications | `proactive` (delivered through the product's own service) |
| Agent behaviour | `configs/agents/*.yaml` run by `agents/framework` |
| Model access, routing and failover | `models/gateway`, `models/failover` |
| Market numbers (prices, fundamentals, news) | `markets/data` |
| Trading risk checks and halts | `trading/risk` |
| Trading mandates | `trading/mandates` |
| Placing and cancelling orders | `trading/orders` (the only caller of `products/trading_bot/orders`) |

1. Product adapters are thin. Nothing in `products/` computes a price, balance, availability or clinical decision.
2. SOS never routes through the AI.
3. `workers/` and `gateway/api/routers/` contain no business logic; they call modules.
4. No module reads another module's tables; use its repository functions.
5. Every data move calls `policy.allowed()`.
6. No model call sits in the trading order path; the agent can only operate certified strategies inside a mandate.
7. Every model is used only after it passes `models/benchmark` and its license is recorded in the registry.
8. Folders appear with their weeks; the full target lives in this file.

---

## 12. What each product still provides (outside this repo)

Products only consume the AI, but for the AI to act **for** their users safely, each product's existing API must offer:

1. **Idempotency on write routes** — same key, same result, no duplicate booking.
2. **Status lookup** for any write — "did booking X go through?"
3. **Per-user access** — short-lived user tokens, or a service key plus a user id the product checks; never one unrestricted admin key.
4. **Outcome events** — webhooks for completed/cancelled trips, orders, meetings, appointments and trades (fills, rejections).
5. **Staging** with test users per role and sandbox payments; for the Trading Bot, a licensed broker sandbox.

---

## 13. What exists at the end (week 16)

**Everything in sections 1–10**, with these exceptions, which stay planned for after week 16:

- `products/onboarding/` (Real Estate, Cloud and later products), `products/cfmeet/live_assistance/`, `telephony/`, `developer_platform/`
- `learning/training/distillation/`, `preference/`, `reinforcement/`, `multitask/`, `experience_replay/`, `continual_pretraining/`, `distributed/`; autonomous experiments
- `multimodal/video/`, `live/`; `knowledge/graph/`
- `sdks/go/`, `sdks/rust/`; `deployments/kubernetes/`

**Milestones on the way:**

| Week | What the repo can do |
| --- | --- |
| 2 | Mock Karryam booking end to end on DBOS, failover to a second provider, kill switch, evaluation harness |
| 6 | Karryam pilot live; first 6 agents; knowledge, memory, experience; own GPU serving embeddings and classification |
| 10 | All Karryam roles, CF Meet, HQ reporting, cross-product, automations, documents; markets agent and backtesting; production standby |
| 14 | HealthNet, voice, proactive, research, forecasting; Trading Bot in limited live trading; first fine-tuned model in canary |
| 16 | All 30 modules and 24 agents certified; one full learning cycle with rollback demonstrated |
