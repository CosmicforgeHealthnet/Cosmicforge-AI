# `.github/workflows/`

`ci.yml` runs on every push and pull request: lint, type check, tests and secret scanning. It grows to include integration, contract, OpenAPI, fast evaluation, failover and (from week 9) trading risk suites.

Further workflows are added in the weeks shown:

| Workflow | Purpose | Added |
| --- | --- | --- |
| security-scanning.yml | Gitleaks, Semgrep, Trivy | Weeks 1–2 |
| nightly-evals.yml | Full evaluation and safety suites | Weeks 1–2 |
| model-benchmark.yml | Benchmark new open-source model candidates | Weeks 1–2 |
| container-build.yml | Build, scan and sign images | Weeks 1–2 |
| deploy-staging.yml | Deploy every merge to staging | Weeks 1–2 |
| staging-acceptance.yml | Acceptance and smoke tests on staging | Weeks 3–6 |
| deploy-production.yml | Approved production deployment | Weeks 3–6 |
| gpu-inference-validation.yml | Internal inference checks | Weeks 3–6 |
| nightly-backtests.yml | Re-run certified strategies on new data | Weeks 7–10 |
| data-pipeline-validation.yml | Data pipeline checks | Weeks 7–10 |
| model-evaluation.yml | Independent model certification | Weeks 11–14 |
| gpu-training-validation.yml | Training job checks | Weeks 11–14 |
| model-deployment.yml | Shadow → canary → promote | Weeks 11–14 |
| model-rollback.yml | Model rollback | Weeks 11–14 |
