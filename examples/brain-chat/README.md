# Public assistant test page

A small, dependency-free page for trying the public brain (`POST /v1/brain/messages`)
with **streaming**: answers appear as they are written, with a Stop button, model and
timing, sources, and readable errors (including rate limits).

```bash
uv run uvicorn cosmicforge_ai.main:app --reload --reload-dir src
# open http://127.0.0.1:8000/demo/
```

The API serves it at `/demo` in development only (`APP_ENV=development`), so the page and the
API share an origin and no CORS setup is needed. It is not in the production image.

- `app.js` is a reference client: reading Server-Sent Events with `fetch`, handling each
  event, aborting, and errors. See [docs/api/streaming.md](../../docs/api/streaming.md).
- Nothing typed here is stored. The page keeps the conversation in memory and sends recent
  turns as `history` so follow-up questions work.
