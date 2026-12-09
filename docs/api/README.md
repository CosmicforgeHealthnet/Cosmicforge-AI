# CosmicForge AI API — guide for product apps

How a product app (Karryam first) uses the CosmicForge AI API. The app sends what the
user typed; the assistant does the rest. The full reference is generated from the code:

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

## 2. Talk to the assistant

```http
POST /v1/sessions                              -> {"session_id": "…", "created_at": "…"}
POST /v1/sessions/{session_id}/messages        {"message": "How much to move a fridge from Ikeja City Mall to Lekki?"}
GET  /v1/sessions/{session_id}/messages        -> the conversation so far
```

Keep one `session_id` per conversation so follow-ups ("ok, book it", "cancel that one")
work. The message reply:

```json
{
  "session_id": "…",
  "reply": "A truck from Ikeja City Mall to Lekki Phase 1 costs ₦9,500. Shall I book it?",
  "tool_calls": [
    {"tool": "karryam.places.search", "status": "ok", "error_code": null},
    {"tool": "karryam.hauling.estimate_fare", "status": "ok", "error_code": null}
  ],
  "cards": []
}
```

Show `reply`. `tool_calls` says what the assistant looked up (for a "checking your
wallet…" indicator or support logs); it never contains the data itself.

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
Otherwise it acts once and returns the card with an `execution`:

| `execution.status` | What to show |
|---|---|
| `succeeded` | Done. `execution.reference` is the booking id; `execution.result` is the booking |
| `failed` | `execution.message` (from Karryam, safe to show) |
| `unknown` | "Sent, checking…" — **don't repeat it**; poll `GET /v1/confirmations/{card_id}` |

Tapping confirm twice, or retrying after a dropped connection, is safe: the action
happens once. The card id is sent to KarryGo as the `Idempotency-Key`.

## 4. Rules the platform enforces

- No write without a confirmed card; cards expire after 5 minutes.
- At most ₦20,000 per action and ₦50,000 per day per user through the assistant.
- Card payments and scheduled trips are not offered (they need the app's checkout, and
  KarryGo dispatches immediately even when a time is set).
- Emergencies are never filed through the assistant; the app's SOS button stays separate.
- A user only ever sees their own conversations, bookings, cards and complaints.

## 5. Errors

All errors share one shape; `message` can be shown to the user as it is:

```json
{"detail": {"code": "CARD_EXPIRED", "message": "This confirmation expired. Please ask again for a fresh one.", "data": null}}
```

Invalid requests are `422 VALIDATION_FAILED` with each field in `data.errors`. Errors
that come from Karryam include `data.product` and `data.product_request_id` (KarryGo's
`X-Request-ID`) for tracing.

## 6. Run it locally against KarryGo

```bash
cp .env.example .env          # set GROQ_API_KEY; point KARRYAM_*_URL at the KarryGo services
uv run alembic upgrade head
uv run uvicorn cosmicforge_ai.main:app --reload --reload-dir src
# open http://127.0.0.1:8000/docs, press Authorize, paste a KarryGo customer token
```
