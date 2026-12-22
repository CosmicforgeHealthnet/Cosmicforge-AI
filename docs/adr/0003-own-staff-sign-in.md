# 0003. Our own staff sign-in for Central Admin

- Status: accepted (pending technical-lead sign-off, AGENTS.md rule 10)
- Date: 2026-12-21

## Context

Spec 17.7 requires that Central Admin can switch off models, providers, agents, tools,
product integrations, writes and the whole platform within 60 seconds, with MFA, approval
separation and auditing. The repository structure document and the PDR (C27) assume HQ
staff sign in through the existing Central Admin application (`products/central_admin/`:
staff roles, 60-second tokens, MFA freshness) and reach `/v1/admin` as a product.

The product owner decided to build the AI platform's own Central Admin with its own staff
sign-in, so emergency controls don't depend on another system.

## Decision

- **Staff accounts** (`identity/staff`): Argon2id passwords, and **mandatory TOTP MFA**. The secret is
  encrypted with AES-256-GCM and bound to the account. There are 10 single-use recovery codes.
- **Sessions** (`security/authentication/staff.py`): opaque random tokens, of which only a keyed
  hash is stored. Idle 30 min, absolute 12 h. They are revoked at once on logout, disable, role or
  password change. A **step-up** gives 300-second MFA freshness (spec 17.3). Lockout and rate limits
  apply. Staff and product tokens are never interchangeable.
- **HQ risk classes** (`security/authorization/hq.py`), as in the PDR: R0 role; R1 role and
  justification; R2 role and fresh MFA; R3 and R4 fresh MFA and **a second person**. Stopping (a switch
  on, disabling an account) is R2, so it is fast. Resuming and granting access are R3.
- **Approvals** (`administration`): no self-approval, owner-only for owner access, and requests
  expire after 30 minutes.
- **Audit** (`security/auditing`): append-only (database trigger) and hash-chained.
- **Kill switches** (`security/kill_switches`): database truth, a ≤ 10 s cache per process, and an
  immediate Valkey signal. Fail closed. There is a break-glass server command line.
- Secrets are derived from `ASSISTANT_TOKEN_SIGNING_KEY` with HKDF, one key per purpose, so no
  new secret is introduced.
- New libraries: `pyotp` (MIT) and `argon2-cffi` (MIT).

## Consequences

- **Two staff directories** if Central Admin is later connected: HQ staff would have separate
  accounts here. The rules (R0–R4, MFA freshness, approval separation, audit) match the PDR, so
  connecting later means adding Central Admin as a second way to sign in, mapping its staff to
  these roles. The controls don't change.
- **Rotating `ASSISTANT_TOKEN_SIGNING_KEY`** makes stored MFA secrets and recovery codes
  unreadable, so every staff member must reset MFA. A key rotation job (re-encrypting) is a
  follow-up.
- **No email yet:** invitation and reset setup tokens are shown once to the approver, who
  hands them over privately.
- **The break-glass command line bypasses R3** for turning switches off. Server access is the
  control, the action is audited, and the procedure asks for two people to agree first.
- **Not built:** trading switches (trading doesn't exist yet), agent enforcement (no agent
  framework yet), a web screen (API and Swagger only), WebAuthn/passkeys, and per-request
  binding of staff tokens.
