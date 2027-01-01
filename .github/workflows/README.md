# `.github/workflows/`

| Workflow | Runs on | What it does |
| --- | --- | --- |
| `ci.yml` | Every push to `main`/`staging`, every pull request | Lint, type check, configuration check, tool manifests, migrations (apply, roll back, re-apply, match models), the **whole** test suite with PostgreSQL **and Valkey** (DBOS worker-kill gate, milestone 25.1, kill-switch propagation, OpenAPI contract). `CI_FORBID_SKIPS=1`: a skipped mandatory test fails the run. Compose files render. Gitleaks over full history |
| `security-scanning.yml` | Pushes, pull requests, daily | `pip-audit --strict` on the locked dependencies; Trivy filesystem scan (vulnerabilities, misconfiguration, secrets) |
| `container-build.yml` | Pushes, pull requests | Build the image, Trivy scan (fails on fixable HIGH/CRITICAL), SBOM; on `main`/`staging`: push to GHCR, **cosign keyless signature**, signed SBOM attestation, build provenance |
| `deploy-staging.yml` | After `ci` passes on a push to `staging` | SSH to the staging stack, check out that exact commit, configuration check, migrations, `docker compose up`, then wait for `/health/ready` and `/health/workers`, then smoke checks |
| `model-benchmark.yml` | Mondays 02:00 UTC, or by hand | Validate every evaluation suite; benchmark every configured hosted route on the same suites; keep the results for a year as certification evidence |

Settings each workflow needs (environments, secrets, required checks) are in
[`docs/security/repository-security.md`](../../docs/security/repository-security.md).

Still to come, in the weeks shown by the repository structure: `staging-acceptance.yml`
and `deploy-production.yml` (weeks 3–6), `gpu-inference-validation.yml` (weeks 3–6),
trading and data pipelines (weeks 7–10), model evaluation, deployment and rollback
(weeks 11–14).
