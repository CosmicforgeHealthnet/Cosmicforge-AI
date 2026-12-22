# Streaming (server side)

How answers and action progress reach apps live, with replay (PDR C02; spec 9.2 and 10.4).
For app developers: [docs/api/streaming.md](../api/streaming.md).

```text
POST /messages ─► claim chat ─► message.started ─► answer runs in the BACKGROUND (task)
                                                     │ model streams text (TextDelta)
                                                     │ tools run, cards are made
                                                     ▼
                         TurnRecorder ─► EventLog.append ─► stream_events (PostgreSQL, 24 h)
                                                       └──► Valkey bell "stream:<chat>"
worker (durable writes) ─► workflow.* / confirmation.expired ─┘
                                                     ▼
POST response / GET /stream ─► EventLog.follow: replay after Last-Event-ID, then wait for
                               the bell (or poll), heartbeat every 15 s
```

## Pieces

| Piece | Where | Does |
|---|---|---|
| Model streaming | `models/gateway` (`TextDelta`, `stream_completion`), `models/providers` (`stream()`) | Reads the provider's SSE and rebuilds fragmented tool calls. Models without `stream()` send their whole answer as one piece |
| Invisible failover | `models/failover` (`FailoverModel.stream`) | A route that fails before any text is replaced silently. One that fails part-way is **continued** by the next route from the text already sent (`CONTINUE_NOTE`) |
| Assistant loop | `core/intelligence/planner.py` (`TurnEvents`) | Reports text, tool start and finish, and cards as they happen |
| Turns | `gateway/sessions.start_turn` | Claims the chat, records `message.started`, runs the answer as a background task (so a dropped connection doesn't stop it), saves it, records `message.completed` or `error`, frees the chat |
| Events | `gateway/streaming` (`EventLog`, `TurnRecorder`, `sse`) | Numbered per chat under a per-chat lock (no gaps), stored, bell rung; replay and follow; text grouped about every 100 ms |
| Action progress | `core/orchestration/write_steps.py` | The worker records `workflow.progress`, `workflow.completed`, `workflow.failed` and `confirmation.expired` on the chat the card came from (`confirmations.session_id`) |
| Brain | `gateway/brain.ask_stream` | Same events, not stored, no replay |
| HTTP | `gateway/api/routers/sessions.py`, `brain.py`, `gateway/api/streaming.py` | SSE by default, JSON with `Accept: application/json`; `GET /v1/sessions/{id}/stream` |
| Cleanup | `workers/__main__.py` | Removes events older than `STREAM_RETENTION_HOURS` (24) every hour |

## Guarantees

- **Ordered, no gaps:** `seq` 1, 2, 3… per chat, under a database advisory lock.
- **Nothing lost on a drop:** the answer runs independently of the connection. Its events are
  stored before they are sent.
- **Replay never repeats an action:** reading the stream only reads. Resending a message with
  the same `Idempotency-Key` replays the first answer's events and never starts another.
- **Live within a second:** the Valkey bell wakes followers at once. If Valkey is down,
  followers poll every 2 s.
- **Small:** text is grouped, so a typical turn is a few KB (tested under 30 KB).
- **Same security as the chat:** the assistant token, chat ownership (another user gets 404)
  and kill switches.

## Limits and follow-ups

- Answers run in the **API process**. If the API itself crashes mid-answer, that answer stops
  with no `message.completed`, and the chat frees itself after 5 minutes. Actions are unaffected,
  because they are durable in the worker. Moving turns to the worker is a later step.
- Each open stream holds one Valkey subscription. Fine for the pilot; a shared subscriber per
  process is the next step if connections grow.
- `tool.failed` details are for the app's status line; the model explains failures in the reply.

## Settings

| Setting | Default | Meaning |
|---|---|---|
| `STREAM_RETENTION_HOURS` | 24 | How long events are kept for replay |
| `STREAM_HEARTBEAT_SECONDS` | 15 | Heartbeat comment on idle streams |
