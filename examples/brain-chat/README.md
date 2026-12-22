# Assistant test pages

Small, dependency-free pages served by the API at **`/demo`** in development only
(`APP_ENV=development`, for example staging at `https://dev-ai.cosmicforgetech.com/demo/`).
The page and the API share an origin, so no CORS setup is needed. Production never mounts
`/demo`: the pages answer 404 there.

```bash
uv run uvicorn cosmicforge_ai.main:app --reload --reload-dir src
uv run uvicorn cosmicforge_ai.products.sandbox.mock_backend:app --port 8190   # for the sandbox
uv run python -m cosmicforge_ai.products.registry dev-setup                   # once, for the sandbox
# open http://127.0.0.1:8000/demo/
```

| Page | What it shows |
|---|---|
| `index.html` + `app.js` | The **public brain** (`POST /v1/brain/messages`): no sign-in, streaming, Stop, sources, errors. Nothing typed is stored. |
| `sandbox.html` + `sandbox.js` | A **signed-in product app** on the pretend `sandbox` product: chats, streamed answers with tool steps, **confirmation cards**, the live chat stream with action progress, and an event log of every request and event. |
| `guide.html` | How signing in, chats, streaming, confirmation and recovery work, and how to connect a CosmicForge product. |

## The sandbox app

Sign in with any name: the page sends `Authorization: Bearer sandbox:<name>` with
`X-CF-Product: sandbox` (the development-only shortcut; a real product sends an assistant
token from `POST /v1/auth/token`). Then:

1. **New chat** → `POST /v1/sessions` (with an `Idempotency-Key`).
2. The chat's live stream opens: `GET /v1/sessions/{id}/stream` with `Last-Event-ID`.
3. **Send** → `POST /v1/sessions/{id}/messages` streams the answer: `message.started`,
   `tool.started`/`tool.completed`, `message.delta`, `confirmation.required`, `message.completed`.
4. **Confirm** on a card → `POST /v1/confirmations/{card_id}/confirm`. Progress arrives on the
   live stream: `workflow.progress`, then `workflow.completed` with the reference.

Both connections can carry the same event, so the page skips any `seq` it already showed.
Reopening an old chat loads `GET /v1/sessions/{id}/messages`, then follows the stream from the
last stored event. Open **Event log** to watch all of it.

`sandbox.js` is the reference for a product's chat screen; the event reference is
[docs/api/streaming.md](../../docs/api/streaming.md) and the integration guide is
[docs/integration/product-onboarding.md](../../docs/integration/product-onboarding.md).
