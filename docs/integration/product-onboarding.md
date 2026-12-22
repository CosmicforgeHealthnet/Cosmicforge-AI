# Connecting a product to the CosmicForge assistant

**For:** the backend and app teams of a CosmicForge product (Karryam first, then CF Meet,
Central Admin, HealthNet, the Trading Bot).
**What it covers:** what your backend must provide, the one endpoint you add, and how
your app talks to the assistant.

You do **not** write AI code. CosmicForge writes and maintains the adapters that call
your existing API (`products/<product>/` in this repository). Your side is a key pair,
one small endpoint, and making sure your existing API offers the five capabilities in
[section 4](#4-what-your-existing-api-must-offer-the-five-capabilities).

---

## 1. How it fits together

```text
┌──────────────┐ ① "assistant token, please"     ┌───────────────────────┐
│  Your app    │ ──────────────────────────────► │  Your backend         │
│              │ ◄────────────────────────────── │  POST /ai-token (new) │
└──────┬───────┘        assistant token          └──────────┬────────────┘
       │                                                    │ ② signed assertion
       │ ③ chat: Authorization: Bearer <assistant token>    │   + user's own login
       ▼                                                    ▼
┌───────────────────────────────────────────────────────────────────────┐
│ CosmicForge AI   POST /v1/auth/token  ·  /v1/sessions  ·  /v1/confirmations │
└──────────────────────────────┬────────────────────────────────────────┘
                               │ ④ your EXISTING API, as that user,
                               ▼   with the user's own login token
                     ┌──────────────────────┐
                     │ Your services (no AI │
                     │ code, no changes to  │
                     │ business logic)      │
                     └──────────────────────┘
```

1. Your app asks **your backend** for an assistant token. The user is already signed in.
2. Your backend signs a 60-second **service assertion** with **your private key** and
   sends it to CosmicForge with the user's own login token. CosmicForge checks the
   assertion (which product is calling), asks your API who the user is (`/me`), and
   returns a **5-minute assistant token** bound to your product and that user.
3. Your app talks to the assistant **directly** with that token.
4. When the assistant needs facts or acts, CosmicForge calls **your existing API as that
   user**, with the user's own login. Never with an admin key.

Why the token goes through your backend: an app cannot keep a private key (anyone can
unpack it). The private key stays on your servers; the app only ever holds a token that
expires in minutes and works only for its own user.

---

## 2. Checklist: what CosmicForge needs from your team

| # | Item | Details | Section |
|---|---|---|---|
| 1 | **Public key** | An Ed25519 public key (PEM) and the key id (`kid`) you'll use | [3.1](#31-make-a-key-pair) |
| 2 | **`/ai-token` endpoint** | On your backend, for signed-in users only | [3.2](#32-add-the-ai-token-endpoint) |
| 3 | **User check (`/me`)** | Returns who a login token belongs to, its status and role | [4](#4-what-your-existing-api-must-offer-the-five-capabilities) |
| 4 | **Idempotent writes** | `Idempotency-Key` honoured on every write the assistant may do | [4](#4-what-your-existing-api-must-offer-the-five-capabilities) |
| 5 | **Status lookup for writes** | Find an operation by its idempotency key | [4](#4-what-your-existing-api-must-offer-the-five-capabilities) |
| 6 | **Outcome webhooks** | Completed / cancelled / failed, and sign-out or account blocks | [4](#4-what-your-existing-api-must-offer-the-five-capabilities) |
| 7 | **Staging** | Staging URLs, test users for each role, sandbox payments | [4](#4-what-your-existing-api-must-offer-the-five-capabilities) |
| 8 | **API reference** | OpenAPI file or docs for every endpoint the assistant should use | [5](#5-api-details-we-need-from-you) |
| 9 | **Network access** | Allow CosmicForge's server addresses to reach your API | [5](#5-api-details-we-need-from-you) |
| 10 | **App screen** | Chat screen, confirmation cards, token refresh | [6](#6-your-app) |

---

## 3. The one thing you build: `/ai-token`

### 3.1 Make a key pair

Once per environment (staging, production). On your backend machine:

```bash
openssl genpkey -algorithm ed25519 -out karryam_ai_private.pem
openssl pkey -in karryam_ai_private.pem -pubout -out karryam_ai_public.pem
```

- Store **`karryam_ai_private.pem`** in your secret manager. **Never** put it in the
  app, a repository, logs or chat.
- Send **`karryam_ai_public.pem`** to CosmicForge with a key id, for example
  `karryam-2026-12`. We register it:
  `python -m cosmicforge_ai.products.registry add-key karryam --kid karryam-2026-12 --file karryam_ai_public.pem --by <name>`
- **Rotating:** make a new pair, send the new public key with a new `kid`, switch your
  backend to it, then ask us to revoke the old `kid`. Two keys can be active at once, so
  there is no downtime.
- **If the private key leaks:** tell us; we revoke its `kid` and it stops working at once.

### 3.2 Add the `/ai-token` endpoint

Your backend endpoint, for **signed-in users only** (use your normal auth middleware).
It signs an assertion and exchanges it, together with the user's login token, for an
assistant token.

**The service assertion** (a JWT, `alg: EdDSA`):

| Part | Value |
|---|---|
| header `alg` | `EdDSA` |
| header `kid` | your registered key id |
| `iss` | your product id: `karryam`, `cfmeet`, … |
| `aud` | `cosmicforge-ai` |
| `iat` | now (Unix seconds) |
| `exp` | at most **60 seconds** after `iat` |
| `jti` | a new random id for every assertion (8–128 characters); each works **once** |

**Python (PyJWT, `pip install "pyjwt[crypto]" httpx`):**

```python
import secrets, time, httpx, jwt

PRIVATE_KEY = open("/run/secrets/karryam_ai_private.pem").read()   # from your secret manager
KID = "karryam-2026-12"
COSMICFORGE = "https://ai.cosmicforge.example"                      # we give you the URL

async def ai_token(user_access_token: str) -> dict:
    now = int(time.time())
    assertion = jwt.encode(
        {"iss": "karryam", "aud": "cosmicforge-ai", "iat": now, "exp": now + 60,
         "jti": secrets.token_urlsafe(16)},
        PRIVATE_KEY, algorithm="EdDSA", headers={"kid": KID},
    )
    async with httpx.AsyncClient(timeout=10) as client:
        response = await client.post(
            f"{COSMICFORGE}/v1/auth/token",
            json={"product_assertion": assertion, "user_token": user_access_token},
        )
    response.raise_for_status()
    return response.json()   # {"access_token", "token_type", "expires_in", "expires_at", "product"}
```

**Node.js (`npm install jose`):**

```js
import { SignJWT, importPKCS8 } from "jose";
import { randomUUID } from "node:crypto";

const key = await importPKCS8(process.env.KARRYAM_AI_PRIVATE_KEY, "EdDSA");
const KID = "karryam-2026-12";
const COSMICFORGE = "https://ai.cosmicforge.example";

export async function aiToken(userAccessToken) {
  const assertion = await new SignJWT({})
    .setProtectedHeader({ alg: "EdDSA", kid: KID })
    .setIssuer("karryam")
    .setAudience("cosmicforge-ai")
    .setIssuedAt()
    .setExpirationTime("60s")
    .setJti(randomUUID())
    .sign(key);
  const res = await fetch(`${COSMICFORGE}/v1/auth/token`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ product_assertion: assertion, user_token: userAccessToken }),
  });
  if (!res.ok) throw new Error(`assistant token refused: ${res.status}`);
  return res.json();
}
```

Return the JSON to your app as it is. Do **not** cache one assistant token for several
users, and do not log it.

**What CosmicForge does with the request:**

1. Checks the assertion: your registered key, `aud`, times, and that the `jti` is new.
2. Checks your product is switched on (the product kill switch).
3. Calls **your** `/me` with the user's token to find out who the user is.
4. Checks the user's role is one the assistant serves for your product.
5. Returns the assistant token. The user's login token is kept server-side only, for at
   most the token's lifetime, so the assistant can call your API as that user.

**Errors your endpoint may get** (body: `{"detail": {"code", "message"}}`):

| Status / code | Meaning | What to do |
|---|---|---|
| `401 INVALID_PRODUCT_CREDENTIAL` | Wrong or revoked key, bad `aud`/`iss`, expired, or `jti` reused | Check the key and clock; make a new assertion each time |
| `401 INVALID_TOKEN` | Your `/me` did not accept the user's token | Refresh the user's login |
| `401 UNKNOWN_PRODUCT` | Your product is not connected yet | Contact CosmicForge |
| `401 ACCOUNT_INACTIVE` / `403 ROLE_NOT_ALLOWED` | This user can't use the assistant | Hide the assistant for this user |
| `503 PRODUCT_PAUSED` | The assistant is switched off for your product | Hide the assistant; try later |
| `503 PRODUCT_UNAVAILABLE` | CosmicForge could not reach your `/me` | Retry shortly |
| `503 AUTH_UNAVAILABLE` | CosmicForge could not check the request | Retry shortly |

Keep your server clock correct (NTP). Assertions more than 5 seconds in the future are refused.

---

## 4. What your existing API must offer: the five capabilities

From the System Architecture Specification, section 11.2. These are what let the
assistant act for your users **safely**: exactly once, verified, and never as a superuser.

### 4.1 Per-user access: a "who am I" endpoint

- An endpoint that takes the **user's own login token** and returns who it belongs to.
  Karryam: `GET /api/v1/customer/me`.
- It must return at least: a stable **user id**, the account **status** (active or not),
  and the **role** (customer, driver, …). We keep only these; phone numbers and emails
  are dropped.
- Reject expired or revoked tokens with `401`.
- Tokens should be short-lived (KarryGo: 15 minutes). When the login token is a JWT with
  an `exp`, the assistant token never lasts longer than it.
- **Never** give CosmicForge an admin or all-users key. The assistant only ever acts with
  the user's own login.

### 4.2 Idempotent writes

Every write the assistant may do (create a booking, cancel, file a complaint, pay) must
honour an **`Idempotency-Key`** header. We send a unique key per confirmed action:

- The same key again must return **the original result** and never create a duplicate.
- Keep keys for at least 24 hours.
- Same key with a different body: return `409` or `422`, never a second write.

### 4.3 Status lookup for writes

A way to ask "did the operation with this idempotency key happen, and what is its id?",
for example `GET /customer/bookings?idempotency_key=…`. After a timeout we ask this before
**ever** trying again; we never retry a write blindly.

### 4.4 Outcome events (webhooks)

Signed webhooks (HMAC-SHA256 with a shared secret, or your own signing scheme; tell us
which) to a URL we give you, for:

- completed, cancelled and failed **operations** (trips, orders, meetings, appointments, trades);
- **identity changes**: the user signed out everywhere, the password was changed, the
  account was blocked. We then end that user's assistant tokens at once.

Include an event id (so we ignore duplicates), the time, the user id and the operation id.

### 4.5 Staging

- Staging base URLs for every service the assistant uses.
- Test users for **each role**, with sandbox payments (and a broker sandbox for the Trading Bot).
- Staging must match production's API. We test there before anything reaches your users.

---

## 5. API details we need from you

To write the adapters, CosmicForge needs, for every endpoint the assistant should use:

- The **OpenAPI file**, or docs with method, path, request body, response body and errors.
- Your **response format**: how success and errors are wrapped (KarryGo:
  `{"success": true, "data": …}` / `{"success": false, "error": {"code", "message", "request_id"}}`).
- **Money** units (KarryGo: kobo integers) and time zones.
- Which endpoints only **read** and which **change** something.
- Rate limits.
- Whether you accept and log our **`X-Request-ID`** header. We send one on every call
  so an issue can be traced across both systems.

**Network:** allow CosmicForge's API servers to reach your API over HTTPS. We will send
the server addresses for staging and production.

**Changes:** tell us before you change or remove an endpoint the assistant uses. We
update the adapter; your app doesn't change.

---

## 6. Your app

1. **Get a token** from your backend's `/ai-token` when the user opens the assistant.
2. **Talk to the assistant** with `Authorization: Bearer <access_token>`. See
   [`docs/api/README.md`](../api/README.md): `POST /v1/sessions`,
   `POST /v1/sessions/{id}/messages`, confirmation cards.
3. **Refresh** a little before `expires_in` runs out, or when any call returns `401`:
   get a new token and repeat the call once.
4. **Show cards**: nothing happens in your product until the user taps **Confirm**
   (`POST /v1/confirmations/{card_id}/confirm`).
5. **On `503 PRODUCT_PAUSED`**, hide the assistant. Your app keeps working normally;
   only the assistant is off.
6. **On sign-out**, call `DELETE /v1/auth/token` with the current token.

The CosmicForge SDKs (TypeScript, React Native, Flutter) will do steps 2–6 for you.

---

## 7. For Karryam specifically

| Item | Status |
|---|---|
| `/me` (`GET /api/v1/customer/me`): id, status, onboarding status | ✅ Used today |
| Role in `/me` | ⚠️ Only customers are served today. Please add a `role` field before drivers, truck providers and vendors are added |
| Key pair, public key and `kid` | ❌ Needed |
| `/ai-token` endpoint on the KarryGo backend | ❌ Needed |
| `Idempotency-Key` on `POST /customer/bookings` and cancel | ❌ Needed. Today, after an unclear outcome, CosmicForge matches the user's recent bookings as a stop-gap |
| Status lookup by idempotency key | ❌ Needed |
| Webhooks: trip completed / cancelled / unmatched; sign-out and account blocks | ❌ Needed |
| Staging URLs, test customers, sandbox wallet | ❌ Needed (spec date: week 3) |
| CosmicForge server addresses allowed through | ❌ Needed before staging tests |

---

## 8. Try it on your machine (no product backend needed)

A pretend product, `sandbox`, exists **only in development**. Its users log in as
`sandbox:<name>`. Its fake backend (`products/sandbox/mock_backend.py`, port 8190) sells
test **orders** and **rides** around Lagos, and its tools (`products/sandbox/tools.py`,
`rides.py`) are the reference for how a real product's tools must work. The first
milestone runs on it: see [examples/ride-milestone](../../examples/ride-milestone/README.md).

```bash
uv run alembic upgrade head
uv run python -m cosmicforge_ai.products.registry dev-setup        # key pair + switched on
uv run uvicorn cosmicforge_ai.main:app --reload --reload-dir src
uv run python -m cosmicforge_ai.products.registry dev-assertion    # valid for 60 s, use once
```

In Swagger (`http://127.0.0.1:8000/docs`):

1. `POST /v1/auth/token` with `{"product_assertion": "<printed assertion>", "user_token": "sandbox:ada"}`.
2. Press **Authorize** and paste the `access_token` into **AssistantToken**.
3. `POST /v1/sessions`, then `POST /v1/sessions/{session_id}/messages`.

Without `ASSISTANT_TOKEN_SIGNING_KEY` in `.env`, a temporary key is made at startup, so
tokens stop working when the API restarts. Make a lasting one with
`openssl genpkey -algorithm ed25519` and put it in `.env` (on one line, with `\n`).

---

## 9. Operations (CosmicForge)

```bash
python -m cosmicforge_ai.products.registry list
python -m cosmicforge_ai.products.registry pause karryam --by <name> --reason "incident 42"
python -m cosmicforge_ai.products.registry resume karryam --by <name>
python -m cosmicforge_ai.products.registry keys karryam
python -m cosmicforge_ai.products.registry revoke-key karryam --kid <kid> --by <name>
```

- A pause takes effect on every API server within `KILL_SWITCH_CACHE_SECONDS` (10 s),
  for new **and** already-issued tokens.
- If the product status can't be read, the assistant refuses requests (fails closed).
- A new product needs its reviewed `configs/products/<product>.yaml` first, starts
  **paused**, and is resumed once its key is registered and staging tests pass.
