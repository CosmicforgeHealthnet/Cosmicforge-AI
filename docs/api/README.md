# CosmicForge AI API — guide for product apps

How a product app (Karryam first) uses the CosmicForge AI API. The full reference is
generated from the code:

- Interactive docs (Swagger UI): `GET /docs` on any non-production deployment
- ReDoc: `GET /redoc`
- Contract file: [`contracts/openapi/openapi.json`](../../contracts/openapi/openapi.json)
  (CI fails when it is out of date; regenerate with
  `uv run python -m cosmicforge_ai.gateway.api.openapi`)

## 1. Sign in

The app sends the user's **own** login with every request. There is no separate AI login.

```http
Authorization: Bearer <KarryGo customer access token>
X-CF-Product: karryam
```

The platform checks the token with KarryGo (`GET /api/v1/customer/me`) and then calls
KarryGo **as that customer**. KarryGo tokens last 15 minutes: send the app's latest token,
which the app already refreshes for its own calls.

| Response | Meaning |
|---|---|
| `401 MISSING_TOKEN`, `INVALID_TOKEN` | Ask the user to sign in again |
| `401 ACCOUNT_INACTIVE` | The account is not active in Karryam |
| `503 PRODUCT_UNAVAILABLE` | KarryGo could not be reached; hide the assistant |

## 2. See what the user can do

```http
GET /v1/tools
```

Returns each tool with its endpoint, whether it changes anything (`kind`), its
confirmation level and its input schema. Tools that are switched off are not listed.

| Tool | Endpoint | Changes something? |
|---|---|---|
| Find a place | `POST /v1/tools/karryam.places.search` | No |
| Exact place + coordinates | `POST /v1/tools/karryam.places.resolve` | No |
| Trucks online? | `POST /v1/tools/karryam.hauling.check_availability` | No |
| Fare | `POST /v1/tools/karryam.hauling.estimate_fare` | No |
| Recent bookings | `POST /v1/tools/karryam.hauling.list_bookings` | No |
| One booking | `POST /v1/tools/karryam.hauling.get_booking` | No |
| Driver location | `POST /v1/tools/karryam.hauling.get_driver_location` | No |
| Wallet balance | `POST /v1/tools/karryam.wallet.get_balance` | No |
| My complaints | `POST /v1/tools/karryam.support.list_complaints` | No |
| **Book a truck** | `POST /v1/tools/karryam.hauling.book_truck/prepare` | Yes, after confirmation |
| **Cancel a booking** | `POST /v1/tools/karryam.hauling.cancel_booking/prepare` | Yes, after confirmation |
| **Report a problem** | `POST /v1/tools/karryam.support.report_problem/prepare` | Yes, after confirmation |

Place search needs `GOOGLE_MAPS_API_KEY` on the platform; without it those two tools
answer `503 TOOL_UNAVAILABLE`.

## 3. Book a truck (every write works this way)

### a. Find the places

```http
POST /v1/tools/karryam.places.search      {"query": "Ikeja City Mall", "session_token": "s-1"}
POST /v1/tools/karryam.places.resolve     {"place_id": "<chosen>", "session_token": "s-1"}
```

Show the suggestions and let the user pick; never guess coordinates.

### b. Prepare — nothing is booked yet

```http
POST /v1/tools/karryam.hauling.book_truck/prepare
{
  "pickup":  {"address": "Ikeja City Mall, Lagos", "lat": 6.6136, "lng": 3.3576},
  "dropoff": {"address": "Lekki Phase 1, Lagos",   "lat": 6.4474, "lng": 3.4723},
  "cargo_weight_kg": 1200,
  "helper_count": 2,
  "payment_method": "wallet"
}
```

The platform checks live with KarryGo that trucks are online, gets the fare, and (for
wallet payment) checks the balance. It answers `201` with a **confirmation card**:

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

Show every line exactly as given. Possible refusals:

| Code | When |
|---|---|
| `503 UNAVAILABLE` | No trucks online |
| `409 INSUFFICIENT_FUNDS` | Wallet balance below the fare (offer cash, or top up in the app) |
| `403 REAUTHENTICATION_REQUIRED` | Above ₦20,000 for one action: complete it in the app |
| `422` | Invalid input (for example `payment_method: "card"`) |

### c. Confirm or cancel

```http
POST /v1/confirmations/{card_id}/confirm
POST /v1/confirmations/{card_id}/cancel
```

Confirm re-checks the facts. If the price or details changed it returns
`409 CARD_CHANGED` with the new card in `detail.data.card` — show that one instead.
Otherwise it books once and returns the card with an `execution`:

| `execution.status` | What to show |
|---|---|
| `succeeded` | Done. `execution.reference` is the booking id; `execution.result` is the booking |
| `failed` | `execution.message` (from Karryam, safe to show) |
| `unknown` | "Sent, checking…" — **don't repeat it**; poll `GET /v1/confirmations/{card_id}` |

Tapping confirm twice, or retrying after a dropped connection, is safe: the booking is
made once. The card id is sent to KarryGo as the `Idempotency-Key`.

### d. Follow the booking

`karryam.hauling.get_booking` returns `status`, a ready-to-show `status_label` ("Driver on
the way to pickup") and `finished`. `get_driver_location` returns the live position once a
driver is assigned. Karryam's own push notifications keep working as before.

## 4. Rules the platform enforces

- No write without a confirmed card; cards expire after 5 minutes.
- At most ₦20,000 per action and ₦50,000 per day per user through the assistant.
- Card payments and scheduled trips are not offered (they need the app's checkout, and
  KarryGo dispatches immediately even when a time is set).
- Emergencies are never filed through the assistant; the app's SOS button stays separate.
- A user only ever sees their own bookings, cards and complaints.

## 5. Errors

All errors share one shape; `message` can be shown to the user as it is:

```json
{"detail": {"code": "CARD_EXPIRED", "message": "This confirmation expired. Please ask again for a fresh one.", "data": null}}
```

Errors that come from Karryam include `data.product` and `data.product_request_id`
(KarryGo's `X-Request-ID`) for tracing.

## 6. Run it locally against KarryGo

```bash
cp .env.example .env          # point KARRYAM_*_URL at the KarryGo services
uv run alembic upgrade head
uv run uvicorn cosmicforge_ai.main:app --reload --reload-dir src
# open http://127.0.0.1:8000/docs, press Authorize, paste a KarryGo customer token
```
