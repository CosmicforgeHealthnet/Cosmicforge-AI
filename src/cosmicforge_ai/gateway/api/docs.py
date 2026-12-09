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

## Reading

`POST /v1/tools/{tool}` runs a read tool and returns live data from the product. Use
`GET /v1/tools` to see which tools the signed-in user can use.

## Doing something (book, cancel, report)

Nothing changes in a product without the user's explicit confirmation:

1. `POST /v1/tools/{tool}/prepare` reads live facts (price, availability, wallet balance)
   and returns a **confirmation card** — the exact action, amount and expiry (5 minutes).
2. Show the card. If the user agrees: `POST /v1/confirmations/{card_id}/confirm`.
   If not: `POST /v1/confirmations/{card_id}/cancel`.
3. The confirm response holds `execution.status`:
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
    {"name": "tools", "description": "What the signed-in user can do."},
    {"name": "karryam: places", "description": "Turn typed addresses into exact places."},
    {"name": "karryam: hauling", "description": "Truck availability, fares, bookings."},
    {"name": "karryam: wallet", "description": "Wallet balance (read only)."},
    {"name": "karryam: support", "description": "Complaints and problem reports."},
    {"name": "confirmations", "description": "Confirm or cancel a prepared action."},
    {"name": "health", "description": "Liveness and readiness."},
]
