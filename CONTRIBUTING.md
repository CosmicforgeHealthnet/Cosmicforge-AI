# Contributing

## Before you start

Read `AGENTS.md` (ownership and engineering rules) and the relevant section of the development specification in `docs/requirements/`.

## Branches and pull requests

- `main` is the single trunk and is always releasable. Every merge deploys to staging.
- Work on short-lived `feature/<topic>` or `fix/<topic>` branches and merge within about two days.
- `hotfix/<topic>` branches are for urgent production fixes.
- Production releases are tagged from `main` as `vX.Y.Z`.
- Every pull request needs one review and a green CI run. Changes to orchestration, confirmations, idempotency, security, policy or the trading risk engine need technical-lead approval.

## Local checks

```bash
make install
make lint      # ruff + pyright
make test      # pytest
pre-commit install
```

## Commits

Write commit messages in the imperative ("Add Karryam quote adapter"). Reference the module (C01–C30) or requirement where it helps.

## Requirements traceability

When you implement a requirement from the PDR or the specification, add or update its row in `docs/traceability.csv` with the package, the tests and the evidence.

## Architecture decisions

Record significant decisions as numbered files in `docs/adr/`, for example a model choice, a new infrastructure component or a change to a safety rule.
