"""Text shown at the top of the Swagger / ReDoc documentation."""

DESCRIPTION = """
The CosmicForge AI platform API. Product apps (Karryam first) call it with the
user's own login; the platform then acts **as that user** in the product's backend.

## The public brain (no sign-in)

`POST /v1/brain/messages` with `{"message": "...", "history": [...]}`. Anyone can ask
anything. It looks up CosmicForge's public knowledge first and cites it in `sources`.
Nothing is stored: send the recent conversation in `history` for follow-ups. Limited
per caller (`429 RATE_LIMITED` with `retry_after_seconds`).

## Streaming (answers appear as they are written)

Sending a message (`POST /v1/sessions/{session_id}/messages`, `POST /v1/brain/messages`)
returns **Server-Sent Events** by default: `message.started`, `tool.started` /
`tool.completed`, `message.delta` (text as it is written), `confirmation.required`, then
`message.completed` with the whole reply (or `error`). Every chat event has an `id` (its
number in the chat). Keep `GET /v1/sessions/{session_id}/stream` open while the chat is on
screen: it carries action progress (`workflow.progress`, `workflow.completed` with the
reference) and, after a dropped connection, replays what was missed from `Last-Event-ID`
(kept 24 hours). It never repeats an action. Send `Accept: application/json` for one JSON
reply instead (Swagger's "Try it out" does). Guide: `docs/api/streaming.md`; a working
example is at `/demo` in development.

## Look up first, then answer

Before every answer the assistant searches the app's knowledge base and what this user
said in their **earlier chats in this app**, and answers from that first. Replies list
what was used in `sources` (`k1` = knowledge, `c1` = an earlier chat, with its
`session_id`). Deleting a chat removes it from what the assistant can recall. Chats in
health apps are never recalled into other chats.

## Signing in

One token tells the assistant **which app** and **which user**: the *assistant token*.

1. The app's **backend** calls `POST /v1/auth/token` with a 60-second assertion signed by
   the app's private key and the user's own login token. The platform checks the app,
   asks the app's backend who the user is, and returns a 5-minute assistant token.
2. The app sends `Authorization: Bearer <assistant token>` on every call (use
   **Authorize** above, *AssistantToken*). Get a new one before it expires or on `401`.
3. On sign-out: `DELETE /v1/auth/token`.

A paused app gets `503 PRODUCT_PAUSED`: hide the assistant. Guide for product teams:
`docs/integration/product-onboarding.md`.

**Development only:** the user's own app login token with the header `X-CF-Product:
karryam` also works, and a pretend app `sandbox` (users `sandbox:<name>`) can be used
without any product backend. Both are off in staging and production.

## Talking to the assistant (chats, like a chat app)

1. `POST /v1/sessions` starts a new chat and returns a `session_id`.
2. `POST /v1/sessions/{session_id}/messages` with `{"message": "..."}`, for example
   *"How much to move a fridge from Ikeja City Mall to Lekki?"* or *"Cancel my last
   booking"*. The assistant reads live data from the product and answers in `reply`.
3. `GET /v1/sessions` lists the user's chats (newest first, titled from the first
   message). To continue an old chat, send to its `session_id`;
   `GET /v1/sessions/{session_id}/messages` shows it so far.
4. `PATCH /v1/sessions/{session_id}` renames a chat; `DELETE /v1/sessions/{session_id}`
   deletes one; `DELETE /v1/sessions` deletes all of the user's chats in this app.

## When the assistant prepares an action (book, cancel, report)

Nothing changes in a product without the user's explicit confirmation. The reply's
`cards` holds each prepared action: the exact details, amount and expiry (5 minutes).

1. Show the card. If the user agrees: `POST /v1/confirmations/{card_id}/confirm`.
   If not: `POST /v1/confirmations/{card_id}/cancel`.
2. The confirm response holds `execution.status`:
   - `succeeded` — the product confirmed it; `execution.reference` is the booking/complaint id.
   - `failed` — the product refused; `execution.message` says why.
   - `unknown` — sent, but not yet confirmed. **Do not repeat it.** Poll
     `GET /v1/confirmations/{card_id}`; the platform checks with the product each time.

Confirming the same card twice is safe: the action runs once.

## Limits

One action may cost at most ₦20,000 and a user may spend ₦50,000 a day through the
assistant. Larger payments need the PIN in the app (`403 REAUTHENTICATION_REQUIRED`).

Each app has a daily AI budget set by HQ. When it is used up, new messages get
`429 PRODUCT_BUDGET_REACHED` until tomorrow (Lagos time).

## Usage (for charging your users)

Every model call is metered per app, user, day and model. An app's **backend** reads its
own usage with `GET /v1/usage` (signed assertion, as for `POST /v1/auth/token`).

## Errors

Every error has the shape `{"detail": {"code", "message", "data"}}`. `message` can be
shown to the user as it is.
"""

TAGS = [
    {
        "name": "auth",
        "description": "Get an assistant token (called by the app's backend) and sign out.",
    },
    {"name": "brain", "description": "Ask anything, no sign-in. Looks up public knowledge first."},
    {
        "name": "assistant",
        "description": "Chats: one message in plain language and the AI does the rest; "
        "list, continue, rename and delete chats.",
    },
    {"name": "confirmations", "description": "Confirm or cancel an action the assistant prepared."},
    {"name": "health", "description": "Liveness and readiness."},
    {"name": "status", "description": "Is the assistant available in an app? No sign-in."},
    {
        "name": "usage",
        "description": "A product's own model usage (tokens, calls, list-price cost), per "
        "user, day or model, so it can charge for AI on its own terms. Product backends only.",
    },
    {
        "name": "admin: sign-in",
        "description": "Central Admin for HQ staff: password, then authenticator code (MFA is "
        "mandatory), then a session. `step-up` unlocks R2+ actions for 5 minutes.",
    },
    {
        "name": "admin: kill switches",
        "description": "Emergency stops (spec 17.7), effective within seconds: the whole "
        "platform, all writes, a product, a provider, a model, a tool, an agent. Turning one on "
        "is R2 (one person); turning it off is R3 (a second person approves).",
    },
    {"name": "admin: approvals", "description": "R3/R4 requests a different person approves."},
    {"name": "admin: staff", "description": "Staff accounts and roles."},
    {"name": "admin: audit", "description": "The append-only, hash-chained audit log."},
    {
        "name": "admin: usage",
        "description": "Model usage and cost across products, providers, models and users.",
    },
]
