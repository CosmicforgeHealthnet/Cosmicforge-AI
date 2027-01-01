# Database design and entity relationship diagram

PostgreSQL 16 with pgvector is the single source of truth (ADR 0001). Valkey holds only
short-lived and derived data (listed at the end). DBOS keeps its own workflow bookkeeping
in a **separate database** (`<name>_dbos`), which no CosmicForge module reads.

Schema changes are Alembic migrations (`migrations/versions/`). CI applies every migration,
rolls back to nothing, applies again and checks that the models and migrations match
(`alembic check`). `tests/unit/test_database_design.py` fails if a table exists that this
document does not describe.

## Rules

- **One owner per table** (AGENTS.md code rule 3). Other modules call the owner's repository
  functions and never query its tables.
- **No foreign keys across owners.** Modules are joined by shared identifiers, shown as
  dotted lines below. This keeps each module replaceable.
- **One id for one write:** the confirmation card id is also the workflow id, the
  execution id and the `Idempotency-Key` sent to the product. A card can be executed only
  once, because a second execution row with the same primary key cannot exist.
- **No message content in operational tables.** Usage, audit, alerts and stream metadata
  carry identifiers and numbers. Chat text lives only in `assistant_messages`, scoped to one
  product and one user, and health chats are never recalled (policy).
- **Append-only audit:** a database trigger refuses `UPDATE` and `DELETE` on
  `admin_audit_events`. Each row holds the previous row's hash.

## Entity relationship diagram

Solid lines are foreign keys. Dotted lines are logical links by a shared id, with no
foreign key because they cross owners.

```mermaid
erDiagram
    products ||--o{ product_keys : "has signing keys"
    assistant_sessions ||--o{ assistant_messages : contains
    knowledge_documents ||--o{ knowledge_chunks : "split into"
    evaluation_runs ||--o{ evaluation_results : "one per case"
    staff_accounts ||--o| staff_mfa : "TOTP secret"
    staff_accounts ||--o{ staff_recovery_codes : has
    staff_accounts ||--o{ staff_sessions : "signs in"
    staff_accounts ||--o{ staff_challenges : "login / setup"

    confirmations ||..o| tool_executions : "same id (card = execution)"
    confirmations ||..o| workflows : "same id (card = workflow)"
    assistant_sessions ||..o{ confirmations : "session_id"
    assistant_sessions ||..o{ stream_events : "session_id"
    workflows ||..o{ stream_events : "workflow_id"
    products ||..o{ assistant_sessions : "product"
    products ||..o{ kill_switches : "target (scope product)"
    usage_records }o..o| assistant_sessions : "session_id / turn_id"
    usage_records }o..o| workflows : "workflow_id"
    approval_requests }o..o| staff_accounts : "requested_by / decided_by"

    products {
        string id PK
        string status "active | paused | disabled"
        string status_reason
        datetime status_changed_at
    }
    product_keys {
        string product_id PK,FK
        string kid PK
        text public_key "Ed25519, signs service assertions"
        string status "active | revoked"
    }
    assistant_sessions {
        string id PK
        string product
        string account_id
        string title
        datetime busy_until "one answer at a time"
        datetime last_message_at
    }
    assistant_messages {
        bigint id PK
        string session_id FK
        string role
        text content
        tsvector terms "keyword recall"
        jsonb tool_calls
    }
    confirmations {
        string id PK "card id"
        string product
        string account_id
        string tool_name
        int tool_version
        jsonb payload "sent unchanged on Confirm"
        bigint amount_minor
        string level "L1-L3"
        string binding_hash "who, tool, payload, amount"
        string status "pending | confirmed | cancelled | expired | void"
        string replaced_by
        datetime expires_at
    }
    tool_executions {
        string id PK "= card id = Idempotency-Key"
        string product
        string account_id
        string status "executing | succeeded | failed | unknown"
        datetime sent_at "set before the product call"
        string reference
        string error_code "e.g. OUTCOME_UNCONFIRMED"
    }
    workflows {
        string id PK "= card id"
        string kind
        string state "section 12.3 states"
        jsonb history
        string error_code
    }
    idempotency_keys {
        string product PK
        string account_id PK
        string key PK "inbound Idempotency-Key"
        string request_hash
        jsonb response
        datetime expires_at
    }
    stream_events {
        bigint id PK
        string session_id
        int seq "replay order"
        string type
        string workflow_id
        jsonb data
    }
    usage_records {
        bigint id PK
        string route
        string model
        string product
        string account_id
        int input_tokens
        int output_tokens
        bigint cost_micro_usd
        int duration_ms
        string outcome "ok | rejected | failed | cancelled"
    }
    evaluation_runs {
        string id PK
        string benchmark_id
        string suite
        string suite_hash "frozen suite"
        string route
        string model
        jsonb metrics
        bool passed
    }
    evaluation_results {
        bigint id PK
        string run_id FK
        string case_id
        bool passed
        int latency_ms
    }
    knowledge_documents {
        string id PK
        string collection
        string tenant
        string product
        string data_class
        string content_sha256
    }
    knowledge_chunks {
        bigint id PK
        string document_id FK
        text text
        tsvector terms
        vector embedding "pgvector"
        string embedding_model
    }
    kill_switches {
        string id PK
        string scope "platform | product | provider | model | tool | writes | agent"
        string target
        bool active
        string set_by
        string cleared_by
    }
    admin_audit_events {
        bigint id PK
        string actor_type "staff | cli | system"
        string action "e.g. kill_switch.on, alert.execution_unresolved"
        string target_id
        jsonb details "identifiers only"
        string prev_hash
        string hash
    }
    approval_requests {
        string id PK
        string action "R3/R4 action"
        string requested_by
        string decided_by "never the requester"
        string status
        datetime expires_at
    }
    staff_accounts {
        string id PK
        string email
        string role "viewer | operator | security_admin | owner"
        text password_hash "Argon2id"
        string status
    }
    staff_mfa {
        string staff_id PK,FK
        text secret_encrypted "AES-256-GCM"
    }
    staff_recovery_codes {
        bigint id PK
        string staff_id FK
        string code_hash
    }
    staff_sessions {
        string id PK
        string staff_id FK
        string token_hash
        datetime mfa_verified_at
        datetime revoked_at
    }
    staff_challenges {
        string id PK
        string staff_id FK
        string purpose
        string token_hash
    }
```

## Tables by owner

| Table | Owner (single writer) | Holds | Kept |
|---|---|---|---|
| `products`, `product_keys` | `products/registry` | Connected products, their status and public keys | While connected; keys revoked, never deleted |
| `assistant_sessions`, `assistant_messages` | `gateway/sessions` | Chats per product and user | Until the user deletes them |
| `confirmations` | `tools/confirmations` | Confirmation cards and their binding hash | Audit history |
| `tool_executions` | `tools/execution` | Each confirmed write sent to a product | Audit history; daily spending limit reads it |
| `workflows` | `core/orchestration` | Business state of each write (spec 12.3), with history | Audit history |
| `idempotency_keys` | `tools/idempotency` | Inbound `Idempotency-Key` and the first response | 24 hours |
| `stream_events` | `gateway/streaming` | Replayable stream events per chat | 24 hours (worker cleans hourly) |
| `usage_records` | `models/usage` | One row per model call: tokens, cost, time, outcome | Reporting and budgets |
| `evaluation_runs`, `evaluation_results` | `learning/evaluation` | Benchmark and evaluation evidence | Permanent (certification evidence) |
| `knowledge_documents`, `knowledge_chunks` | `knowledge` | Knowledge collections, chunks and vectors | Until re-ingested or removed |
| `kill_switches` | `security/kill_switches` | Every switch, on and off, with who and why | Permanent |
| `admin_audit_events` | `security/auditing` | Append-only, hash-chained audit and alerts | Permanent |
| `approval_requests` | `administration` | R3/R4 requests and decisions | Permanent |
| `staff_accounts`, `staff_mfa`, `staff_recovery_codes`, `staff_sessions`, `staff_challenges` | `identity/staff` | Central Admin staff sign-in | Accounts permanent; sessions until expiry |

## A write, across tables

```
confirmations(id=C, status=pending) ──Confirm──► confirmations(status=confirmed)
        │                                              │
        └── workflows(id=C, state=awaiting_confirmation) ─► executing ─► completed | failed
                                                       │
                          tool_executions(id=C, sent_at set BEFORE the product call)
                                                       │
                           product receives Idempotency-Key: C  (never twice)
```

An outcome that is never confirmed ends as `tool_executions.status = failed`,
`error_code = OUTCOME_UNCONFIRMED`, with an `alert.execution_unresolved` row in
`admin_audit_events`. Central Admin lists these at `GET /v1/admin/executions/unresolved`.

## Outside PostgreSQL

| Where | Key | What | Lifetime |
|---|---|---|---|
| Valkey | `auth:assistant:<jti>` | The user's product login behind an assistant token | Token lifetime (≤ 5 min) |
| Valkey | `auth:revoked-user:<product>:<account>` | Identity revocation marker | Token TTL + 60 s |
| Valkey | `auth:assertion:<product>:<jti>` | Service assertion replay guard | 70 s |
| Valkey | delegation vault, per card | Encrypted (AES-256-GCM) login for the worker | Until the write ends |
| Valkey | `workers:heartbeat:<id>` | Worker readiness | 30 s |
| Valkey | `product-events:<product>:<event_id>` | Event de-duplication | 7 days |
| Valkey | `ratelimit:*` | Per-caller limits | Window length |
| Valkey pub/sub | kill switch channel | "Switches changed": processes reload at once | n/a |
| DBOS database | DBOS system tables | Durable step results for recovery | Managed by DBOS |
