"""Text shown at the top of the Swagger / ReDoc documentation."""

DESCRIPTION = """
The CosmicForge AI platform API. Product apps (Karryam first) call it with the
user's own login; the platform then acts **as that user** in the product's backend.

## Signing in

Send two headers on every request (use **Authorize** above to set them here):

| Header | Value |
|---|---|
| `Authorization` | `Bearer <the user's app login token>` (Karryam: KarryGo customer token) |
| `X-CF-Product` | `karryam` |

The platform checks the token with the product (Karryam: `GET /api/v1/customer/me`) on each
request. KarryGo access tokens last 15 minutes; send the app's latest token every time.

## Talking to the assistant (one prompt for everything)

1. `POST /v1/sessions` starts a conversation and returns a `session_id`.
2. `POST /v1/sessions/{session_id}/messages` with `{"message": "..."}`, for example
   *"How much to move a fridge from Ikeja City Mall to Lekki?"* or *"Cancel my last
   booking"*. The assistant reads live data from the product and answers in `reply`.
3. `GET /v1/sessions/{session_id}/messages` returns the conversation so far.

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

## Errors

Every error has the shape `{"detail": {"code", "message", "data"}}`. `message` can be
shown to the user as it is.
"""

TAGS = [
    {"name": "assistant", "description": "One message in plain language; the AI does the rest."},
    {"name": "confirmations", "description": "Confirm or cancel an action the assistant prepared."},
    {"name": "health", "description": "Liveness and readiness."},
]
