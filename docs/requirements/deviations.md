# Deviations from the specification: register for approval

Every place where the build differs from the System Architecture and Technology
Specification v2.0 or from ADR 0001. Phase 0 cannot be approved until each row is
**approved** or **rejected** (and then fixed). Record the decision in the last two columns.

| Id | Specification says | Built instead | Why | Record | Decision | By / date |
|---|---|---|---|---|---|---|
| D-01 | LiteLLM beneath the CosmicForge router | In-house provider adapters and router (`models/gateway`, `models/providers`, `models/router`, `models/failover`) | Certification- and data-class-aware routing, mid-stream failover, one metering point with no content, smaller supply chain | ADR 0005 | | |
| D-02 | Pydantic AI for agents | In-house tool loop (`core/intelligence/planner`) with a versioned prompt per product (`prompts/`, named in `configs/agents/<product>.yaml`); `agents/framework` is not built yet | Writes must be structurally unable to execute from the model loop (principle 6); Pydantic is still used for all tool schemas | ADR 0005 | | |
| D-03 | HQ staff sign in through the existing Central Admin product | The AI platform's own staff sign-in (Argon2id, mandatory TOTP, R0–R4, approvals) | Emergency controls must not depend on another system (product owner's decision) | ADR 0003 | | |
| D-04 | Milestone 25.1 on Karryam ("Book me a ride to the airport") | On the **sandbox** product, a mock that implements all five capabilities, with rides around Lagos | Karryam work paused by the product owner until the core is done; the real Karryam APIs are needed for production certification anyway | ADR 0002, `docs/integration/product-adapter-contract.md` part C | | |
| D-05 | Certify the assistant task on the Karryam evaluation set | The benchmark's `assistant` task uses the sandbox and safety suites (`configs/models/benchmark.yaml`) | Karryam cases await human and Pidgin review (51 of 200 drafted) | ADR 0004 | | |
| D-06 | Outcome webhooks signed with HMAC (onboarding draft) | Signed with the product's existing Ed25519 service assertion | No new shared secret; per-key revocation; built-in replay protection | ADR 0008 | | |
| D-07 | Deploy the signed container image to staging | The staging server builds the image from the exact commit CI passed (`docker compose build`). CI also builds, scans, signs and attests the same image in GHCR | The VPS has no registry credentials yet; switching to `docker pull` of the signed digest is a one-line change once it does | `deploy-staging.yml` | | |
| D-08 | Evaluation sets: ≥ 200 cases per product (≥ 30 % Pidgin, ≥ 15 % ambiguous, ≥ 10 % must-decline); ≥ 100 injection cases per product | 51 Karryam, 34 sandbox, 10 safety, 32 general, 13 RAG: **drafts** | Needs native Pidgin speakers and product-owner review, not generated text | `benchmarks/README.md`, traceability rows C18 and SAFETY | | |
| D-09 | Langfuse tracing | Langfuse receives identifiers, numbers and codes, **no prompt or reply text** | AGENTS.md code rule 9 and health-data rules; content debugging would need its own approved decision | ADR 0007 | | |
| D-10 | Infisical SDK/agent | Direct REST (Universal Auth) at process start | Two calls, no new dependency, the same code in the API, worker and CLIs | ADR 0007 | | |

## Known gaps (not deviations: not built yet)

| Gap | Planned | Tracked in |
|---|---|---|
| mTLS between CosmicForge and product APIs | With the first real product in staging | traceability `C09-PRODUCT-AUTH` |
| Resend a write when an authoritative status lookup proves it never arrived | Week 3+ | ADR 0002 |
| Multi-worker recovery coordination (DBOS Conductor or a recovery job) | Before a second worker | ADR 0002 |
| No model certified for any task yet, so staging refuses every model until one is | After the reviewed suites and a full benchmark | ADR 0004 |
