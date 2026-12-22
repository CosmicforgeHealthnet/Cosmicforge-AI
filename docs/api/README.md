# CosmicForge AI API — guide for product apps

How a product app (Karryam first) uses the CosmicForge AI API. The app sends what the
user typed; the assistant does the rest. The full reference is generated from the code:

- Interactive docs (Swagger UI): `GET /docs` on any non-production deployment
- ReDoc: `GET /redoc`
- Contract file: [`contracts/openapi/openapi.json`](../../contracts/openapi/openapi.json)
  (CI fails when it is out of date; regenerate with
  `uv run python -m cosmicforge_ai.gateway.api.openapi`)

## The public brain (no sign-in)

Anyone can ask the CosmicForge brain anything: a website chat box, a help page, a
partner. No login, no account access, no actions.

```http
POST /v1/brain/messages
{"message": "How long do Karryam refunds take?", "history": []}
```

```json
{
  "reply": "Refunds for cancelled trips reach your Karryam wallet within 7 working days [k1].",
  "route": "cpu",
  "sources": [{"id": "k1", "kind": "knowledge", "title": "Refund policy - Refunds", "uri": "refunds.md"}]
}
```

- It searches CosmicForge's **public** knowledge first and cites it (`sources`). When
  nothing covers a question about CosmicForge, it says it doesn't know.
- Nothing is stored. For follow-ups, send the recent turns in `history` (oldest first,
  `role` `user` or `assistant`, at most 20).
- `route` says which model answered: `cpu` is our own model; `groq`/`openrouter` are
  fallbacks.

| Response | Meaning |
|---|---|
| `429 RATE_LIMITED` | Too many messages from this caller (default 10/minute, 300/day); wait `data.retry_after_seconds` |
| `503 ASSISTANT_NOT_CONFIGURED`, `ASSISTANT_UNAVAILABLE` | No model reachable; try again shortly |

## 1. Sign in

The assistant knows **which app** and **which user** from one token, the *assistant
token*. The app never holds a CosmicForge secret; its backend gets the token for it.
Full guide for the product's backend team: [`docs/integration/product-onboarding.md`](../integration/product-onboarding.md).

```text
app ──► product backend: "assistant token, please" (user already signed in)
        product backend ──► POST /v1/auth/token
                            {"product_assertion": "<JWT signed with the product's private key>",
                             "user_token": "<the user's own login token>"}
        product backend ◄── {"access_token": "…", "expires_in": 300, "product": "karryam"}
app ◄── access_token
app ──► every assistant call:  Authorization: Bearer <access_token>
```

- The token lasts **5 minutes** (less if the user's own login expires sooner) and is
  bound to this app and this user. Get a new one before `expires_in`, or when a call
  returns `401`.
- On sign-out: `DELETE /v1/auth/token` with the token; it stops working at once.
- The platform calls the product **as that user**, with the user's own login, kept
  server-side for the token's lifetime.

| Response | Meaning |
|---|---|
| `401 MISSING_TOKEN`, `INVALID_TOKEN` | Get a new assistant token (the user may need to sign in again) |
| `401 INVALID_PRODUCT_CREDENTIAL` | The backend's assertion was refused (wrong key, expired, reused) |
| `401 UNKNOWN_PRODUCT` | The app is not connected to the assistant |
| `401 ACCOUNT_INACTIVE`, `403 ROLE_NOT_ALLOWED` | This account can't use the assistant |
| `503 PRODUCT_PAUSED` | The assistant is switched off for this app; hide it |
| `503 PRODUCT_UNAVAILABLE`, `AUTH_UNAVAILABLE` | Try again shortly |

**Development only:** the old way still works on a developer's machine and in CI: the
user's own login token plus `X-CF-Product: karryam`. It is off in staging and production.

### Is the assistant available? `GET /v1/status`

No sign-in. Call it before showing the assistant:

```http
GET /v1/status?product=karryam   ->  {"product": "karryam", "assistant": "available", "checked_at": "…"}
```

| `assistant` | What the app does |
|---|---|
| `available` | Show it normally |
| `read_only` | Show it, but grey out actions: answers work, actions are paused (`503 WRITES_PAUSED`) |
| `paused` | Hide it (`503 PLATFORM_PAUSED` / `PRODUCT_PAUSED`) |
| `unavailable` | It can't be checked right now; try again shortly |

## 2. Talk to the assistant

**Answers stream by default**: they arrive piece by piece as Server-Sent Events, and the
chat's live events (action progress, other devices) come on
`GET /v1/sessions/{session_id}/stream`. How to read them, reconnect and replay:
**[streaming guide](streaming.md)**. Send `Accept: application/json` to get one JSON reply
instead, as shown below.

```http
POST /v1/sessions                              -> {"session_id": "…", "created_at": "…"}
POST /v1/sessions/{session_id}/messages        {"message": "How much to move a fridge from Ikeja City Mall to Lekki?"}
GET  /v1/sessions/{session_id}/messages        -> the conversation so far
```

Keep one `session_id` per chat so follow-ups ("ok, book it", "cancel that one")
work. The message reply:

```json
{
  "session_id": "…",
  "reply": "A truck from Ikeja City Mall to Lekki Phase 1 costs ₦9,500. Shall I book it?",
  "tool_calls": [
    {"tool": "karryam.places.search", "status": "ok", "error_code": null},
    {"tool": "karryam.hauling.estimate_fare", "status": "ok", "error_code": null}
  ],
  "cards": [],
  "sources": []
}
```

Show `reply`. `tool_calls` says what the assistant looked up (for a "checking your
wallet…" indicator or support logs); it never contains the data itself.

Before answering, the assistant also searches the app's knowledge base (help pages,
policies) and what this user said in their **earlier chats in this app**: tell it your
shop address once, and next week "send a truck to my shop" works. What it used is in
`sources`: `k1`, `k2`… are knowledge, `c1`, `c2`… are earlier chats (with their
`session_id`, so the app can link to them), matching the `[k1]` / `[c1]` marks in
`reply`. Live facts (fares, balances, bookings) always come from Karryam itself, never
from these.

What the user can ask for today:

| Ask | Changes something? |
|---|---|
| Find a place, trucks online, a fare | No |
| Recent bookings, one booking's status, driver location | No |
| Wallet balance, my complaints | No |
| **Book a truck** | Yes, after the user confirms a card |
| **Cancel a booking** | Yes, after the user confirms a card |
| **Report a problem** | Yes, after the user confirms a card |

Address lookup needs `GOOGLE_MAPS_API_KEY` on the platform; without it the assistant
says it can't look up addresses, so fares and bookings aren't possible.

| Response | Meaning |
|---|---|
| `404 SESSION_NOT_FOUND` | Not this user's conversation: start a new one |
| `409 SESSION_BUSY` | The previous message is still being answered: wait, then send |
| `503 ASSISTANT_NOT_CONFIGURED`, `ASSISTANT_UNAVAILABLE` | No model is reachable. Nothing was saved; let the user retry |

## 3. When the assistant prepares an action

Nothing is ever booked, cancelled or filed straight from a message. The assistant
checks the live facts with KarryGo (trucks online, the fare, the wallet balance) and
returns a **confirmation card** in `cards`:

```json
{
  "card_id": "6f1c…",
  "title": "Book a truck",
  "lines": [
    {"label": "From", "value": "Ikeja City Mall, Lagos"},
    {"label": "To", "value": "Lekki Phase 1, Lagos"},
    {"label": "Cargo", "value": "1,200 kg"},
    {"label": "Helpers", "value": "2"},
    {"label": "Distance", "value": "21.4 km"},
    {"label": "Fare", "value": "₦18,400"},
    {"label": "Payment", "value": "Wallet (balance ₦25,000)"}
  ],
  "amount": {"amount_minor": 1840000, "currency": "NGN", "display": "₦18,400"},
  "level": "L2",
  "status": "pending",
  "expires_at": "2026-12-06T10:05:00Z",
  "actions": ["confirm", "cancel"]
}
```

Show every line exactly as given, with Confirm and Cancel buttons. If KarryGo refuses
(no trucks online, wallet too low, above ₦20,000 for one action) there is no card and
`reply` explains why.

### Confirm or cancel

```http
POST /v1/confirmations/{card_id}/confirm
POST /v1/confirmations/{card_id}/cancel
```

Confirm re-checks the facts. If the price or details changed it returns
`409 CARD_CHANGED` with the new card in `detail.data.card` — show that one instead.
Otherwise the action is handed to a background worker that survives server restarts
([durable writes](../core/durable-writes.md)). Confirm waits up to about 25 seconds and
returns the card with an `execution`:

| `execution.status` | What to show |
|---|---|
| `succeeded` | Done, and confirmed by the product. `execution.reference` is its id (for example the booking id); `execution.result` is the record |
| `failed` | `execution.message` (safe to show). `LOGIN_EXPIRED`: nothing was done, try again. `OUTCOME_UNCONFIRMED`: ask the user to check the app |
| `executing` | "Working on it…": poll `GET /v1/confirmations/{card_id}` every few seconds |
| `unknown` | "Sent, checking…": **don't repeat it**. It is checked automatically for up to a day; poll `GET /v1/confirmations/{card_id}` |

Tapping confirm twice, or retrying after a dropped connection, is safe: the action
happens once. The card id is sent to the product as the `Idempotency-Key`.

### Retries without doubles: `Idempotency-Key`

Send a header `Idempotency-Key: <a new UUID per user action>` on `POST /v1/sessions` and
`POST /v1/sessions/{id}/messages`. If the connection drops and the app sends the same
request again with the **same key**, it gets the first response back (header
`Idempotent-Replayed: true`) and nothing happens twice. The same key with a different body
gives `422 IDEMPOTENCY_KEY_REUSED`; a repeat while the first is still running gives
`409 REQUEST_IN_PROGRESS`. Keys are kept for 24 hours, per user.

## 4. Chat history (like a chat app)

Every chat is kept, so the app can show a chat list:

```http
GET    /v1/sessions?limit=50      -> [{"session_id", "title", "created_at", "last_message_at"}]  newest first
POST   /v1/sessions               -> a new chat
GET    /v1/sessions/{id}/messages -> reopen an old chat; keep sending to the same id to continue it
PATCH  /v1/sessions/{id}          {"title": "Moving to Lekki"}  -> rename
DELETE /v1/sessions/{id}          -> 204  (the chat and all its messages)
DELETE /v1/sessions               -> {"deleted": 4}  (all of this user's chats in this app)
```

- Titles come from the first message ("New chat" until then) and can be renamed.
- Chats belong to one user in one app: nobody else sees them, and the same user's chats
  in another CosmicForge app are separate.
- Deleting a chat removes it from what the assistant can recall at once. Bookings,
  complaints and confirmation cards made in it are not affected.
- Chats in health apps are kept for that chat only and never recalled into others.

## 5. Rules the platform enforces

- No write without a confirmed card; cards expire after 5 minutes.
- At most ₦20,000 per action and ₦50,000 per day per user through the assistant.
- Card payments and scheduled trips are not offered (they need the app's checkout, and
  KarryGo dispatches immediately even when a time is set).
- Emergencies are never filed through the assistant; the app's SOS button stays separate.
- A user only ever sees their own conversations, bookings, cards and complaints.

## 6. Errors

All errors share one shape; `message` can be shown to the user as it is:

```json
{"detail": {"code": "CARD_EXPIRED", "message": "This confirmation expired. Please ask again for a fresh one.", "data": null}}
```

`429 PRODUCT_BUDGET_REACHED` means the app has used today's AI budget (set by HQ); the
assistant works again tomorrow (Lagos time). Show the message and hide the input.

Invalid requests are `422 VALIDATION_FAILED` with each field in `data.errors`. Errors
that come from Karryam include `data.product` and `data.product_request_id` (KarryGo's
`X-Request-ID`) for tracing.

## 7. Usage, for charging your users (backend only)

The platform meters every model call per app, user, day and model. Your **backend** can
read its own app's usage (never another app's) to charge for AI features on its own terms:

```http
GET /v1/usage?group_by=account&since=2026-12-01T00:00:00Z&until=2026-12-21T00:00:00Z
Authorization: Bearer <a fresh signed product assertion, as for POST /v1/auth/token>
```

```json
{
  "group_by": "account", "product": "karryam", "since": "…", "until": "…",
  "lines": [
    {"key": "c-12", "calls": 31, "failed_calls": 0, "input_tokens": 88210,
     "output_tokens": 5120, "estimated_calls": 0, "cost_usd": 0.032742,
     "average_ms": 1840, "answers": 14, "actions": 2, "tokens_per_answer": 6666}
  ]
}
```

`group_by` is `account` (per user), `day`, `model` or `purpose`; the range defaults to the
last 7 days, at most 93. `cost_usd` is the model provider's list price, not a price to
your users. `answers` counts replies; `actions` counts confirmed actions.

## 8. Run it locally against KarryGo

```bash
cp .env.example .env          # set GROQ_API_KEY; point KARRYAM_*_URL at the KarryGo services
uv run alembic upgrade head
uv run uvicorn cosmicforge_ai.main:app --reload --reload-dir src
# open http://127.0.0.1:8000/docs and follow "Try it on your machine" in
# docs/integration/product-onboarding.md (sandbox product, no KarryGo needed)
```
