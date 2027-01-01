# Authentication and authorization specification

**Status:** v1 for Phase 0. The staff-side architecture (part C) needs technical-lead
approval (ADR 0003). **Owners:** `security/authentication` (who is calling),
`security/authorization` (what they may do), `identity` (who a person is), `policy` (what
data may be used). Spec sections 17.2, 17.3, 17.7; AGENTS.md principles 2, 3, 4 and 6.

There are three kinds of caller, and they never share credentials:

| Caller | Proves itself with | Lifetime | Gets |
|---|---|---|---|
| A product's **backend** | Service assertion: Ed25519 JWT signed with the product's private key | 60 s, single use | Token exchange, usage reports, product events |
| A product's **app**, for one user | Assistant token: Ed25519 JWT signed by CosmicForge | ≤ 5 min, and never longer than the user's own login | Chats, cards, streams, as that user only |
| **HQ staff** (Central Admin) | Opaque session after password + TOTP | 30 min idle, 12 h absolute; MFA fresh for 300 s | `/v1/admin`, by role and risk class |

The public brain (`/v1/brain`) has no credentials: it is stateless, has no tools, uses only
public knowledge, and is rate-limited per caller.

---

## A. Product authentication (signed service assertions)

```
header {"alg": "EdDSA", "kid": "<registered key id>"}
claims {"iss": "<product id>", "aud": "cosmicforge-ai", "iat": now, "exp": ≤ now+60, "jti": "<unique>"}
```

Checked in `security/authentication/service_tokens.py`:

1. Algorithm is exactly `EdDSA`; `kid` and `iss` present (no `none`, no HMAC).
2. The public key for `(iss, kid)` is **active** in `product_keys` (revocable per key).
3. Signature, audience, issuer; `exp - iat ≤ 60 s`; `iat` not in the future (5 s leeway).
4. `jti` never seen before (Valkey `SET NX`, 70 s). **Replay refused.**
5. Any store unreachable → refused (**fail closed**).
6. The product is **active** (product kill switch, ≤ 10 s cache plus an immediate signal).

New products start **paused**. Keys are added, listed and revoked with
`python -m cosmicforge_ai.products.registry`. Private keys never leave the product.

## B. Delegated user access (token exchange)

`POST /v1/auth/token {product_assertion, user_token}`:

1. Verify the assertion (A) → the product.
2. Ask **the product** who `user_token` belongs to (`/me`, capability A1). The product decides
   whether the user is valid. CosmicForge never stores users' passwords or grants access itself.
3. The role must be enabled for this product (`configs/products/<product>.yaml`).
4. Issue the assistant token: `sub` = the user, `product`, `role`, `tenant`, `jti`; lifetime
   `min(300 s, the login token's own exp)`.
5. The user's product login is kept **server-side** in Valkey under the `jti` (never in the
   JWT, never in PostgreSQL) for the token's lifetime. The adapter calls the product **as
   that user**, with that login (principle 2: never a superuser).

On every request (`CentralAuth.principal`): signature and expiry; the server-side record
exists and matches `product` and `sub`; the user is **not revoked** (below); the product is
active. The product and user come **only** from the token. An `X-CF-Product` header is
ignored.

**Ending access:**

| Event | Effect |
|---|---|
| App sign-out → `DELETE /v1/auth/token` | That token ends at once |
| Product event `identity.*` (ADR 0008) | **Every** token of that user ends at once |
| Product paused (kill switch) | Every token of the product is refused within 10 s, at once with Valkey |
| Signing key rotated | Every token ends |

**Confirmed writes in the worker:** the login is handed over for one card, encrypted
(AES-256-GCM, a key derived with HKDF from the signing key), in a short-lived Valkey entry
(`security/authentication/delegation.py`). It is deleted when the write ends. An expired
login fails a never-sent write safely (`LOGIN_EXPIRED`).

**Legacy header sign-in** (user's product token + `X-CF-Product`) is on in development and
CI only. The configuration check refuses it in staging and production.

## C. AI administration authentication (separate from products)

Decision in ADR 0003 (**approval pending**). Central Admin for the AI platform has its own
staff directory, so the emergency controls don't depend on another system:

- Argon2id passwords; **mandatory TOTP** (the secret is encrypted and bound to the account);
  10 single-use recovery codes; lockout after 5 failures for 15 min; per-address login
  rate limits; failures never say why.
- Sessions: opaque random tokens, of which only a keyed hash is stored. Revoked at once on
  logout, disable, role change or password change. Staff tokens and product tokens are
  never interchangeable (tested).
- Optional network restriction `ADMIN_ALLOWED_NETWORKS` (required in production by the
  configuration check).

## D. Authorization

### D1. Product users: tools and confirmation levels (`security/authorization`, `tools/`)

| Rule | Where |
|---|---|
| A user sees only tools of **their product** and **their role**, and only `active` ones | `ToolRegistry.allowed` |
| A write never executes from a model call; it becomes a card | planner |
| Confirmation levels: L0 read; L1 reversible; L2 explicit confirmation; L3 confirmation + re-authentication | `ToolDefinition.confirmation_level`, manifest check |
| Spending: per action ₦20,000 and per day ₦50,000 without re-authentication (configurable) | `security/authorization.SpendingLimits`, checked at card creation **and** at Confirm under a per-user lock |
| The card is bound to who, tool, payload and amount (SHA-256). Any change voids it and the user must confirm a new card | `tools/confirmations.binding_hash` |
| Cards are visible only to their owner; another user gets `CARD_NOT_FOUND` | `tools/confirmations` |
| Kill switches (platform, writes, product, provider, model, tool, agent) are checked before cards, at Confirm, and just before sending | `security/kill_switches` |

### D2. Data: `policy.allowed()`

Tool output reaches a model only if its data class may go to that model. Health data,
end-to-end-encrypted CF Meet content and secrets never do. External providers never
receive `health` (`models/registry` data classes), and fallbacks are checked the same way.

### D3. HQ staff: risk classes R0–R4 (`security/authorization/hq.py`)

| Class | Covers | Needs |
|---|---|---|
| R0 | Status and aggregate reads (switches, usage, model routes) | The role |
| R1 | Sensitive reads (audit log) | The role + a typed justification (recorded) |
| R2 | Reversible operations: a kill switch **on**, disabling an account | The role + MFA within 300 s |
| R3 | Security and access changes: a kill switch **off**, invites, role changes, MFA reset | MFA within 300 s + **a second person** approves |
| R4 | Money, irreversible actions, exports | MFA within 300 s + a second person |

Roles: viewer < operator < security_admin < owner. Nobody approves their own request;
owner access is approved only by an owner; requests expire after 30 minutes; the AI can
never approve. Every decision is written to the append-only, hash-chained audit log.

---

## E. Verification

| Requirement | Evidence |
|---|---|
| Signed product authentication; replay, wrong key, HMAC, expired, paused, unknown kid refused | `tests/unit/test_central_auth.py` |
| Delegated user-token exchange end to end; forged header ignored; one user's token never reaches another's chats; sign-out | `tests/integration/test_auth_api.py` |
| Identity revocation ends every token of that user, only that user | `test_central_auth.py::test_an_identity_revocation_*`, `tests/integration/test_product_events.py` |
| Fail closed when Valkey or the database is down | `test_central_auth.py::*_fails_closed` |
| Staff sign-in, MFA, lockout, step-up, approvals, R0–R4, audit tamper detection | `tests/integration/test_central_admin.py`, `tests/unit/test_hq_authorization.py` |
| **Staging** | Not yet run against live staging with a real product backend (see the acceptance report) |
