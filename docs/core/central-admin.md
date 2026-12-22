# Central Admin (`/v1/admin`)

The AI platform's own administration for HQ staff: sign-in with mandatory MFA, the HQ risk
classes R0–R4, two-person approvals, kill switches and a tamper-evident audit log
(PDR C27; spec 17.3 and 17.7). We built our own staff sign-in rather than using Central
Admin's ([ADR 0003](../adr/0003-own-staff-sign-in.md)). What to do in an incident:
[kill-switch procedure](../security/kill-switch-procedure.md).

## Staff sign-in

```text
POST /auth/login        {email, password}            → challenge_token (5 min, single use)
POST /auth/login/mfa    {challenge_token, code}       → session_token
every request           Authorization: Bearer <session_token>   (scheme: StaffSession)
POST /auth/step-up      {code}                        → R2+ allowed for the next 5 minutes
```

- **MFA is mandatory.** Authenticator app (TOTP, 6 digits). Each code works once, and there are 10
  single-use recovery codes. The secret is encrypted (AES-256-GCM, bound to the account).
- **Passwords:** Argon2id, at least 12 characters.
- **Lockout:** 5 failures lock the account for 15 minutes. A wrong email, a wrong password and a
  locked account get the same answer. Logins are rate-limited per address.
- **Sessions:** a random token; only a keyed hash is stored. Idle 30 min, absolute 12 h. Logout,
  disabling, role changes and password changes end sessions **at once**.
- **Separate from products:** staff tokens work only on `/v1/admin`; product tokens never work
  there. Set `ADMIN_ALLOWED_NETWORKS` in production to restrict who can reach it.

**The first owner** is created on the server:

```bash
uv run python -m cosmicforge_ai.administration create-owner --email you@example.com --name "You"
```

It asks for a password (hidden), shows the authenticator secret once, confirms a code, and
prints the recovery codes once. **Everyone else is invited** (an R3 request). The approver
receives a one-time `setup_token` (24 h) to hand over privately. The new person calls
`POST /auth/setup` (password) and then `POST /auth/setup/confirm` (authenticator code).

## Roles and risk classes

| Role | Can |
|---|---|
| `viewer` | See switches, approvals and history; read the audit log with a reason |
| `operator` | + turn switches on; request turning them off; approve others' switch requests |
| `security_admin` | + see staff, disable accounts, request and approve staff changes |
| `owner` | Everything; only an owner approves changes to owner access. There is always one active owner |

| Action | Class | Needs |
|---|---|---|
| See switches, approvals | R0 | The role |
| Read the audit log | R1 | The role and a typed justification (the read is recorded) |
| **Turn a switch on (stop)**, disable an account | **R2** | The role and MFA within 300 s, **one person** |
| **Turn a switch off (resume)**, invite, change role, re-enable, reset MFA | **R3** | MFA within 300 s and a **different** person approves |

Nobody approves their own request, and the AI has no way to approve or switch anything.

## Kill switches

Scopes: `platform`, `writes`, `product`, `provider`, `model`, `tool`, `agent` (trading is not
built yet). The database is the truth. Every process keeps a snapshot for at most
`KILL_SWITCH_CACHE_SECONDS` (10), and **a Valkey signal makes every API server and worker
drop it at once**. If the switches can't be read, actions are refused (fail closed).

| Switch | Checked at |
|---|---|
| `platform` | Every assistant request and the public brain |
| `product` | Every request for that product (with its registry status) |
| `writes` | Card creation, Confirm, and the worker just before sending |
| `tool` | The tool menu, card creation, Confirm and the worker |
| `provider` / `model` | The model router (skipped; the next route answers) |
| `agent` | Ready for the agent framework |

Apps can check `GET /v1/status?product=<id>` (no sign-in) to show `available`,
`read_only`, `paused` or `unavailable`.

## Audit log

`admin_audit_events` is **append-only** (a database trigger refuses UPDATE and DELETE) and
**hash-chained**: each event includes the previous one's hash, so any change to history is
detected by `GET /v1/admin/audit/verify` or `python -m cosmicforge_ai.security.auditing verify`.

It records sign-ins (successful and refused), step-ups, logouts, every switch change,
approval requests and decisions, staff changes and audit reads. It holds identifiers only,
never passwords, codes or tokens, and IP addresses are hashed.

## Endpoints

| Area | Endpoints |
|---|---|
| Sign-in | `POST /auth/login`, `/auth/login/mfa`, `/auth/step-up`, `/auth/logout`, `/auth/logout-all`, `/auth/password`, `/auth/setup`, `/auth/setup/confirm`; `GET /auth/session` |
| Kill switches | `GET /kill-switches`, `POST /kill-switches`, `POST /kill-switches/{id}/off`, `GET /kill-switches/history` |
| Approvals | `GET /approvals?status=`, `POST /approvals/{id}/approve`, `POST /approvals/{id}/reject` |
| Staff | `GET /staff`, `POST /staff`, `POST /staff/{id}/role`, `/disable`, `/enable`, `/reset-mfa` |
| Audit | `GET /audit?justification=`, `GET /audit/verify` |
| Public | `GET /v1/status?product=` |

## Where the code is

| Concern | Package |
|---|---|
| Kill switches (switchboard, store, Valkey signals, command line) | `security/kill_switches` |
| Audit log | `security/auditing` |
| Staff accounts, MFA, setup | `identity/staff` |
| Staff sessions, step-up, lockout | `security/authentication/staff.py` |
| Risk classes R0–R4 | `security/authorization/hq.py` |
| Approvals and admin services | `administration` |
| HTTP (no logic) | `gateway/api/routers/admin.py`, `status.py` |
