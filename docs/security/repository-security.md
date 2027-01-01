# Repository security

These settings live in GitHub, not in the code, so a repository **admin** must apply them.
`gh` commands are given for each; the web path is in brackets.

## 1. Make the repository private (urgent)

On 2027-01-01, `https://github.com/CosmicforgeHealthnet/Cosmicforge-AI` was **publicly
readable**, and its history contains documents classified *Confidential, internal
engineering*:

- `CosmicForge_AI_System_Architecture_and_Technology_Specification_v2.0.pdf`
- `CosmicForge_AI_Repository_Structure_v2.0.md`

```bash
gh repo edit CosmicforgeHealthnet/Cosmicforge-AI --visibility private --accept-visibility-change-consequences
```

[Settings → General → Danger Zone → Change visibility → Private]

Making it private stops new access. It does not undo copies already taken, including forks
and clones. Then:

1. Check the forks: `gh api repos/CosmicforgeHealthnet/Cosmicforge-AI/forks`.
2. Decide (product owner and technical lead) whether to treat the specification as
   disclosed, and whether to purge it from history. A purge (`git filter-repo`) rewrites
   every commit hash and needs every clone re-cloned, so do it deliberately and only once
   the repository is private.
3. Move the two documents to `docs/requirements/` (see its README) once private.
4. Confirm that no secret was ever committed: the `gitleaks` job runs on every push, and
   full history was scanned with `fetch-depth: 0`.

## 2. Protect `main` and `staging`

```bash
for BRANCH in main staging; do
gh api -X PUT repos/CosmicforgeHealthnet/Cosmicforge-AI/branches/$BRANCH/protection \
  -H "Accept: application/vnd.github+json" --input - <<'JSON'
{
  "required_status_checks": {
    "strict": true,
    "contexts": ["checks", "compose", "secrets", "dependencies", "repository", "image"]
  },
  "enforce_admins": true,
  "required_pull_request_reviews": {
    "required_approving_review_count": 1,
    "require_code_owner_reviews": true,
    "dismiss_stale_reviews": true,
    "require_last_push_approval": true
  },
  "restrictions": null,
  "required_linear_history": true,
  "allow_force_pushes": false,
  "allow_deletions": false,
  "required_conversation_resolution": true
}
JSON
done
```

[Settings → Branches → Add rule] The required checks are the job names of `ci.yml`
(`checks`, `compose`, `secrets`), `security-scanning.yml` (`dependencies`, `repository`)
and `container-build.yml` (`image`).

## 3. Enforce technical review for critical changes

1. Create the teams `ai-engineers` and `tech-leads` in the organisation and give both
   write access to the repository.
2. `.github/CODEOWNERS` maps safety-critical paths (orchestration, confirmations,
   execution, idempotency, security, policy, identity, administration, migrations, ADRs,
   model and product configuration, contracts, CI and deployment) to `tech-leads`.
3. `require_code_owner_reviews: true` (above) makes that review mandatory.

## 4. Environments and secrets for the workflows

[Settings → Environments]

| Environment | Protection | Secrets |
|---|---|---|
| `staging` | Deployment branch: `staging` only | `STAGING_SSH_HOST`, `STAGING_SSH_USER`, `STAGING_SSH_KEY`, `STAGING_SSH_PORT`, `STAGING_PATH`, `STAGING_BASE_URL` |
| `evaluation` | Required reviewer: tech-leads (the runs spend money) | Provider keys for benchmarking |

Application secrets are **not** GitHub secrets. They come from Infisical at runtime
(`docs/security/secrets-and-observability.md`).

## 5. Other settings

- [Settings → Code security] Dependabot alerts and security updates: **on** (the
  `dependabot.yml` version updates already run); secret scanning and push protection:
  **on**.
- [Settings → Actions → General] Workflow permissions: **read** by default (every workflow
  asks for more only where needed); allow GitHub Actions to create pull requests: **off**.
- [Settings → General] Automatically delete head branches: **on**.

## Verify

```bash
gh repo view CosmicforgeHealthnet/Cosmicforge-AI --json visibility          # "PRIVATE"
gh api repos/CosmicforgeHealthnet/Cosmicforge-AI/branches/main/protection \
  --jq '{checks: .required_status_checks.contexts, codeowners: .required_pull_request_reviews.require_code_owner_reviews}'
```

Record the output in the Phase 0 acceptance report.
