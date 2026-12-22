# Streaming: how an app shows answers live

Every message to the assistant **streams by default**: the reply arrives piece by piece as
**Server-Sent Events (SSE)** over a normal HTTP response. There are no WebSockets. A working
example of the public endpoint is in [`examples/brain-chat`](../../examples/brain-chat/),
served by the API at **`/demo`** in development; **`/demo/sandbox.html`** is the signed-in
version (chats, cards, the live stream and an event log) on the pretend `sandbox` product.
Server design:
[streaming](../core/streaming.md).

## The two connections

```text
chat screen opens ──► GET  /v1/sessions/{id}/stream   (Last-Event-ID)  stays open: action progress,
                                                                        other devices, catch-up
user sends        ──► POST /v1/sessions/{id}/messages                   streams this answer, then ends
user taps Confirm ──► POST /v1/confirmations/{card}/confirm             JSON; progress arrives on the GET
signal drops      ──► reconnect the GET with the last id                never resend the message
```

| Endpoint | Sign-in | Streams | Replay |
|---|---|---|---|
| `POST /v1/sessions/{id}/messages` | assistant token | this answer, ends at `message.completed` / `error` | via the GET, or by resending with the same `Idempotency-Key` |
| `GET /v1/sessions/{id}/stream` | assistant token | everything in the chat, until the app leaves | `Last-Event-ID` (events kept 24 h) |
| `POST /v1/brain/messages` | none | this answer | none (nothing is stored; ask again) |

Send `Accept: application/json` to any of the POSTs to get the whole answer as one JSON
object instead (servers, tests, Swagger).

## Events

Each event on the wire:

```text
id: 44
event: message.delta
data: {"seq":44,"event_id":"…","type":"message.delta","at":"2026-12-21T10:15:02.120Z",
       "session_id":"…","turn_id":"…","workflow_id":null,"data":{"text":"It's ₦3,000 "}}
```

`id` equals `seq`: the event's number in the chat, which goes up by one with no gaps.

| Event | `data` | Show |
|---|---|---|
| `message.started` | `turn_id`, `user_message` | typing indicator |
| `tool.started` | `tool`, `label` | `label`, e.g. "Checking the price…" |
| `tool.completed` / `tool.failed` | `tool` (+ `code`, `message`) | clear the status (the reply explains failures) |
| `message.delta` | `text` | **append** it to the answer |
| `confirmation.required` | the card: `card_id`, `title`, `lines`, `amount`, `expires_at`, `actions` | the card with Confirm / Cancel |
| `message.completed` | `reply`, `cards`, `sources`, `tool_calls`, `turn_id` | the final text (replaces the joined pieces) |
| `error` | `code`, `message` | `message` as it is; the answer ended |
| `workflow.progress` | `state`, `message` | "Doing it now…", "Checking with the service…" |
| `workflow.completed` | `reference`, `result`, `warnings` | ✅ and the reference (booking or order id) |
| `workflow.failed` | `code`, `message` | why; e.g. `WRITES_PAUSED` means nothing was done |
| `confirmation.expired` | `card_id` | grey the card out |
| `safety.notice` | `code`, `message` | a banner |
| `: heartbeat` | (a comment, every 15 s) | nothing |

The order of one answer is `message.started → (tool.started → tool.completed)* → message.delta*
→ confirmation.required? → message.completed`, or it ends at `error`. One confirmed action goes
`workflow.progress → … → workflow.completed`, or ends at `workflow.failed`.

## Rules the app follows

1. **Remember the last `id`** you showed. After a drop, reconnect the GET with `Last-Event-ID`.
   Only what you missed is sent.
2. **Ignore any `seq` you already showed.** The POST and the GET can carry the same event.
3. **Never resend a message after a drop.** If you aren't sure it arrived, resend it with the
   **same `Idempotency-Key`**: the server replays that answer instead of asking twice.
4. **The card is the only approval.** Text like "shall I book it?" is not an approval.
5. **`message.completed` is the truth** for the final text. Deltas are for showing it live.
6. **Show `message` texts as they are**, and never invent a price or a status.
7. Events are kept **24 hours**. For older chats, load `GET /v1/sessions/{id}/messages`.

## Reading the stream

The browser's `EventSource` can't send `Authorization` or POST a body, so read the response
with `fetch`. This is the same code as `examples/brain-chat/app.js`:

```js
async function* readEvents(response) {
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) return;
    buffer += decoder.decode(value, { stream: true }).replace(/\r\n/g, "\n");
    let end;
    while ((end = buffer.indexOf("\n\n")) !== -1) {
      const block = buffer.slice(0, end);
      buffer = buffer.slice(end + 2);
      const ev = { id: null, type: "message", data: "" };
      for (const line of block.split("\n")) {
        if (line.startsWith(":")) continue;                 // heartbeat
        const at = line.indexOf(":");
        const field = line.slice(0, at), text = line.slice(at + 1).replace(/^ /, "");
        if (field === "event") ev.type = text;
        else if (field === "data") ev.data += text;
        else if (field === "id") ev.id = text;
      }
      if (ev.data) yield { ...ev, data: JSON.parse(ev.data) };
    }
  }
}
```

### Sending a message

```js
const res = await fetch(`${AI}/v1/sessions/${chatId}/messages`, {
  method: "POST",
  headers: {
    Authorization: `Bearer ${assistantToken}`,
    "Content-Type": "application/json",
    "Idempotency-Key": tapId,              // a new UUID per tap of Send; reuse it on a retry
  },
  body: JSON.stringify({ message: text }),
});
if (!res.ok) return showError((await res.json()).detail);   // 401, 409 SESSION_BUSY, 429, 503…
for await (const ev of readEvents(res)) {
  if (ev.data.seq <= lastSeq) continue;    // already shown
  lastSeq = ev.data.seq;
  handle(ev);
}
```

### Keeping the chat live

```js
async function listen(chatId) {
  for (;;) {
    try {
      const res = await fetch(`${AI}/v1/sessions/${chatId}/stream`, {
        headers: { Authorization: `Bearer ${assistantToken}`, "Last-Event-ID": String(lastSeq) },
      });
      if (res.status === 401) { assistantToken = await refreshToken(); continue; }
      for await (const ev of readEvents(res)) {
        if (ev.data.seq <= lastSeq) continue;
        lastSeq = ev.data.seq;
        handle(ev);
      }
    } catch { /* network: fall through and retry */ }
    await sleep(backoff());                // e.g. 1 s, 2 s, 5 s, capped at 15 s
  }
}
```

### React Native

`fetch` in React Native doesn't stream response bodies. Use an SSE library that supports
headers and POST bodies (for example `react-native-sse`), or `XMLHttpRequest` with
`onprogress`, and feed each block into the same parsing. The rules above are unchanged.

### Errors

Problems **before** the answer starts (bad token, busy chat, rate limit, paused app) are
normal HTTP errors with a JSON body, `{"detail": {"code", "message", "data"}}`. Problems
**during** the answer arrive as an `error` event, and that answer ends.

## The public brain (no sign-in)

```js
const res = await fetch(`${AI}/v1/brain/messages`, {
  method: "POST",
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify({ message: text, history }),   // history: earlier turns, oldest first, ≤ 20
});
for await (const ev of readEvents(res)) { /* message.started, message.delta, message.completed */ }
```

`message.completed` carries `reply`, `route` (which model answered) and `sources`. Nothing is
stored and events have no `id`, so if the connection drops, ask again. The brain takes no
actions, so that is safe.

## Try it

```bash
uv run uvicorn cosmicforge_ai.main:app --reload --reload-dir src
# open http://127.0.0.1:8000/demo/
curl -N -X POST http://127.0.0.1:8000/v1/brain/messages \
     -H "Content-Type: application/json" -d '{"message": "How long to boil an egg?"}'
```
