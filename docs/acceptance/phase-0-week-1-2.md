# Phase 0 (weeks 1–2): acceptance report

- Date: 2027-01-01
- Branch: `feature/product-authentication` (uncommitted working tree at the time of writing)
- Audit answered: "CosmicForge AI — Week 1 and Week 2 Outstanding Requirements"
- Verdict: **not yet approvable.** The code and automation are in place and pass locally.
  Phase 0 still needs (a) GitHub admin actions, above all making the repository private,
  (b) the first runs on GitHub and on live staging, (c) a complete benchmark and
  certification, and (d) approval of the deviations. Each open item below names who or
  what it needs.

Legend: ✅ done and verified here · 🟡 done in code; needs an external run, setting or key ·
⛔ not done / blocked · 📝 needs a decision or approval

## Evidence summary

| Check | Result |
|---|---|
| Full test suite, with PostgreSQL 16 + pgvector, Valkey 8, a real DBOS worker process and the sandbox mock product, `CI_FORBID_SKIPS=1` | **530 passed, 0 failed, 0 skipped** (baseline before this work: 463) |
| `ruff check`, `ruff format --check`, `pyright` | clean |
| Migrations (no schema change in this work) | unchanged; CI applies, rolls back and checks |
| Tool manifests `--check`, configuration check (development) | pass |
| Compose files (dev, staging, prod, vps) render | pass (production file fixed) |
| Live provider probe | Groq ok; OpenRouter ok, then timing out; local CPU model not running |
| First real benchmark | executed; incomplete because of network failures (ADR 0004) |
| Repository visibility | ⛔ **public** (GitHub API `200`), with confidential documents in history |

---

## Week 1: infrastructure and foundation

### 1. Infrastructure and technology

| Item | Status | Evidence / what remains |
|---|---|---|
| Integrate Infisical | 🟡 | `shared/config/secrets.py`: Universal Auth at start-up, fails closed in staging/production; tests in `test_secrets_and_tracing.py`; ADR 0007; ops guide `docs/security/secrets-and-observability.md`. **Needs:** an Infisical project and one machine identity per environment |
| Integrate Langfuse | 🟡 | `observability/tracing.py`: every model call becomes a generation in a per-turn trace, with no content; tests; ADR 0007. **Needs:** a Langfuse instance and keys |
| Pydantic AI, or approval of the custom orchestration | 📝 | ADR 0005 (proposed), deviation D-02 |
| LiteLLM, or approval of the custom gateway | 📝 | ADR 0005 (proposed), deviation D-01 |
| Validate the complete infrastructure configuration | ✅ | `python -m cosmicforge_ai.observability.config_check` (registry, budgets, products, route orders, rule 7 by company, two open-weight hosts, registry and budget per route, certification, signing key, orchestrator, legacy auth, admin networks, Infisical, Langfuse, alerts, probes). Runs in CI and before every staging deploy. Compose files validated in CI |

### 2. CI/CD and software integrity

| Item | Status | Evidence / what remains |
|---|---|---|
| Valkey in GitHub Actions | ✅ (file) 🟡 (run) | `ci.yml` Valkey 8 service, `TEST_VALKEY_URL`. First GitHub run after push |
| Resolve failing tests | ✅ | None fail; the CI failures came from the missing Valkey and skipped tests |
| Run mandatory tests that were skipped | ✅ | `tests/conftest.py`: `CI_FORBID_SKIPS=1` turns any skip into a failure. DBOS gate, milestone 25.1 and kill-switch propagation now run |
| Automated staging deployment | 🟡 | `deploy-staging.yml`: after `ci` passes on `staging`, SSH, exact commit, config check, migrations, up, readiness and worker checks, smoke. **Needs:** `staging` environment secrets |
| Container build, scan, signing | 🟡 | `container-build.yml`: Trivy, SBOM, GHCR, cosign keyless signature, SBOM attestation, provenance. First run after push |
| Dependency vulnerability scanning | 🟡 | `security-scanning.yml`: `pip-audit --strict` + Trivy, daily and per PR. First run after push |
| Scheduled evaluation and benchmarking | 🟡 | `model-benchmark.yml`: weekly and by hand, suites validated, results kept 365 days. **Needs:** `evaluation` environment keys |
| Staging changes trigger testing | ✅ | `ci.yml` runs on pushes to `staging`; deploys only after it passes |

### 3. Product integration framework

| Item | Status | Evidence / what remains |
|---|---|---|
| Finalize the five capability contracts | ✅ 📝 | `docs/integration/product-adapter-contract.md` part A (identity, idempotent writes, status lookup, signed events, staging). Approval pending |
| Tool manifest generation and validation | ✅ | `products/framework/manifest.py`; `contracts/tools/{karryam,sandbox}.json`; rule checks; CI `--check`; `test_tool_manifest.py` |
| Outcome webhook and identity revocation contracts | ✅ | `contracts/events/product-event.v1.schema.json`; `POST /v1/products/events`; per-user revocation; ADR 0008; `test_product_events.py` |
| Sandbox represents the mock Karryam workflows | ✅ | The sandbox implements all five capabilities (part C of the contract): quote, place and cancel orders; book, quote, list, show and cancel rides; `Idempotency-Key` (original result on repeat, `422` on a changed body); lookup by key; in-flight hold for crash tests. It stands in for Karryam under D-04 |
| Document deviations and obtain approval | 📝 | `docs/requirements/deviations.md` (D-01 to D-10), decision columns empty |

### 4. Durable workflow execution

| Item | Status | Evidence / what remains |
|---|---|---|
| DBOS acceptance tests in CI | ✅ (local) 🟡 (GitHub) | `test_dbos_gate.py` passes with the real worker process; now in CI with Valkey and no skips |
| Recovery after worker termination during execution | ✅ | Gate step 1: killed while the product call is in flight → recovered through the status lookup; 1 order, 1 request |
| Recovery after termination while awaiting confirmation | ✅ | Gate step 2 |
| Recovery never creates duplicate bookings | ✅ | Gate steps 1–3 (including five simultaneous Confirms) and milestone 25.1 (exactly one ride) |
| Worker readiness monitoring | ✅ | Valkey heartbeat; `GET /health/workers`; Compose health check; tests with the real worker |
| Technical approval of the DBOS decision | 📝 | ADR 0002: approval table added |

### 5. Engineering documentation

| Item | Status | Evidence |
|---|---|---|
| Database design and ERD | ✅ | `docs/architecture/database.md` (Mermaid ERD, owners, retention, Valkey keys). `test_database_design.py` fails if a table isn't documented |
| Universal product adapter contract | ✅ 📝 | `docs/integration/product-adapter-contract.md` |
| Update all ADRs | ✅ | 0002 updated; **0004** (referenced but missing) written; new 0005, 0006, 0007, 0008 |
| Traceability with implementation and test evidence | ✅ | `docs/traceability.csv`: 60 rows, 24 new, 10 updated, with honest status |

### 6. Repository security

| Item | Status | What remains |
|---|---|---|
| Make the repository private | ⛔ **urgent** | It is **public** and its history holds `CosmicForge_AI_System_Architecture_and_Technology_Specification_v2.0.pdf` and `CosmicForge_AI_Repository_Structure_v2.0.md` (confidential). A GitHub admin must change visibility, then decide on disclosure and a history purge. Steps: `docs/security/repository-security.md` §1 |
| Branch protection and mandatory checks | ⛔ | Not verifiable without admin access. Ready-to-run `gh api` command in §2 (checks: `checks`, `compose`, `secrets`, `dependencies`, `repository`, `image`) |
| Technical review for critical changes | 🟡 | `.github/CODEOWNERS` maps safety-critical paths to `tech-leads`. **Needs:** the teams created and code-owner review required (§3) |

---

## Week 2: intelligence and execution

### 7. Multi-provider AI infrastructure

| Item | Status | Evidence / what remains |
|---|---|---|
| OpenAI, Claude, Gemini and other providers | 🟡 | Catalog of 8 routes (`models/router`); Claude through the official `anthropic` SDK (`models/providers/anthropic.py`); OpenAI and Gemini through the OpenAI-compatible adapter. Unit-tested. **Needs:** keys and models set, registry entries (licence, prices) and budgets |
| Two independent hosted open-weight providers operational | 🟡 | Groq and OpenRouter configured and probed (Groq ok; OpenRouter intermittent). Together and Fireworks are supported. The config check enforces two in staging |
| Primary and two independent fallbacks | ✅ (dev) 🟡 (staging) | Rule 7 counted by company; the dev config has 3 (groq, cpu, openrouter). The config check refuses staging with fewer |
| Background provider health checks | ✅ | `models/failover/health.probe_loop` (free `/models`, every 60 s); `GET /v1/admin/models/routes`; `python -m cosmicforge_ai.models.router --probe` |
| Circuit breaking, failover, recovery | ✅ | Closed, open, half-open per route, shared per process (ADR 0006); `test_route_health.py` |
| Keeps working when the primary is unavailable | ✅ (tests) 🟡 (staging) | `test_the_platform_keeps_answering_when_the_primary_is_down_and_comes_back`; milestone 25.1 with the primary switched off |
| Fallbacks respect data, privacy and authorization policy | ✅ | Same policy chain for every route; `test_fallbacks_never_receive_data_their_model_may_not_see`; `test_uncertified_models_cannot_serve_chats_in_staging` |

### 8. Model benchmarking and certification

| Item | Status | Evidence / what remains |
|---|---|---|
| First actual benchmark | 🟡 | Executed twice on 2027-01-01 (`benchmarks/results/`). The network failed mid-run both times. Groq `gpt-oss-120b`, sandbox: 17 of 19 completed cases passed; other suites have no valid measurement (ADR 0004) |
| Review and validate the Karryam evaluation cases | ⛔ 📝 | Machine validation passes (`learning.evaluation validate`, also in CI). Human and Pidgin review of the 51 drafts: not done (needs native speakers and the product owner) |
| Evaluation datasets (sections 14 and 25) | ⛔ | Below target (D-08): Karryam 51/200, safety 10/100 |
| Equivalent workloads; tool, clarification, language, latency, cost | ✅ (harness) 🟡 (data) | Same suites and production tool loop for every route; all metrics reported per suite |
| Produce and preserve results | ✅ | `benchmarks/results/…` in the repository; CI artifacts for 365 days |
| Model selection ADR | ✅ | ADR 0004: no model selected yet, with reasons |
| Certify qualifying models | ⛔ | None qualifies yet |
| Uncertified models cannot serve restricted workloads | ✅ | Enforced in staging and production; tested; production deploys refused without a certified model |

### 9. Authentication and authorization

| Item | Status | Evidence / what remains |
|---|---|---|
| Authentication and authorization specification | ✅ | `docs/security/authentication-and-authorization.md` |
| Signed product authentication and delegated token exchange **on staging** | ⛔ | Covered end to end by integration tests; a live staging run with a real product backend key is still to do |
| Outstanding authentication integration tests | ✅ | Identity revocation (unit and API), events signature and contract |
| Approval of the separate AI admin authentication | 📝 | ADR 0003, deviation D-03 |

### 10. AI conversation and tool execution

| Item | Status | Evidence / what remains |
|---|---|---|
| Asks for confirmation without a card | ✅ (code) 🟡 (live) | Planner guard: a spoken confirmation request without a card gets one correction, so the model makes the card; tested (`test_confirmation_guard.py`). Confirm with a real model on staging |
| Booking without unnecessary prompts | ✅ (mock) 🟡 (live) | Milestone 25.1 (one clarification, then the card); the guard removes the extra "shall I?" turn |
| Malformed and unsuccessful model responses | ✅ | Invalid arguments, unknown tools, empty replies and all routes failing: no action taken, next route tried |
| Streaming, failover, reconnection, replay without repeats | ✅ | `test_streaming.py`, `test_streaming_parts.py`, mid-stream failover tests |

### 11. Usage metering and cost

| Item | Status | Evidence / what remains |
|---|---|---|
| Tokens and cost against real requests | 🟡 | The benchmark's real Groq calls were metered (about 1,362 tokens and US$0.00048 per sandbox case at list price). Reconciling against Groq's own usage console is still to do |
| Reporting by product, user, model, provider | ✅ | `GET /v1/admin/usage?group_by=product|account|model|route`; `test_usage.py` |
| Provider budgets and fallback | ✅ | `test_model_policy.py`: over budget → next route, HQ told once; products refused |

### 12. Confirmation, idempotency and reconciliation

| Item | Status | Evidence |
|---|---|---|
| Outstanding confirmation integration tests | ✅ | `test_confirmations.py` (+4 tests) |
| Changed details or prices need renewed confirmation | ✅ | Price change and changed-details tests → `CARD_CHANGED`, new card |
| Concurrent and repeated confirmations | ✅ | Five simultaneous, five repeated after success, DBOS gate five taps: one execution |
| Reconciliation after interrupted or uncertain execution | ✅ | Unclear write reconciled via the product, never resent; outcome events wake reconciliation |
| Admin alerts for unresolved outcomes | ✅ | `alert.execution_unresolved` audit event, optional webhook, `GET /v1/admin/executions/unresolved` |

### 13. Global kill switches

| Item | Status | Evidence / what remains |
|---|---|---|
| Live staging enforcement of the global switch | ⛔ | Tested (`test_the_whole_platform_switch`); not yet on staging |
| Product, provider, model, tool, write switches | ✅ (tests) | `test_kill_switch_board.py`, `test_central_admin.py` |
| Propagation within 60 s | ✅ (tests) | Immediate via Valkey (`test_a_change_reaches_running_processes_through_valkey`); at most 10 s by cache without it |
| Authorization, approval and audit | ✅ | On = R2 (MFA), off = R3 (second person), hash-chained audit |

### 14. Final Phase 0 acceptance

| Item | Status | Evidence / what remains |
|---|---|---|
| Airport booking on live staging | ⛔ | `examples/ride-milestone/check.py` exists (8/8 against a local stack on 2026-12-21). Run it against staging |
| Repeat with the primary provider unavailable | ⛔ (staging) ✅ (CI) | `check.py --block-primary`; in CI via milestone 25.1 |
| Repeat while interrupting the worker | ⛔ (staging) ✅ (CI) | `check.py --restart-worker`; in CI via the gate and milestone |
| Exactly one mock booking | ✅ (CI) | Asserted in the gate and milestone |
| Complete mandatory suite | ✅ | 530 passed, 0 skipped |
| Resolve failures and regressions | ✅ | One pre-existing defect fixed (production Compose did not render) |
| Final report | ✅ | This document |

## To close Phase 0, in order

1. **GitHub admin:** make the repository private; decide on the leaked documents; apply
   branch protection and code-owner review; create the teams and environments
   (`docs/security/repository-security.md`).
2. **Push** this work on a branch and open a pull request. Confirm `ci`, `security-scanning`
   and `container-build` pass on GitHub (the first run with Valkey and no skips).
3. **Staging:** create the Infisical project and machine identity, Langfuse keys, the alert
   webhook, and at least one more hosted open-weight key (Together or Fireworks) and one
   commercial key. Set the `staging` environment secrets and merge to `staging`, so
   `deploy-staging` runs.
4. On staging, run `examples/ride-milestone/check.py` three times (plain,
   `--block-primary`, `--restart-worker`), plus a kill-switch drill with timings. Record the
   output here.
5. **Evaluation:** review and extend the suites (D-08), run `model-benchmark.yml`, certify
   in a new ADR.
6. **Approvals:** technical lead and product owner sign ADRs 0002, 0003, 0005 and the
   deviation register.
