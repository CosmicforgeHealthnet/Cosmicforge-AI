# Kill-switch procedure (runbook)

What to do when part of the AI must be stopped **now** (spec 17.7). Switches take effect
on every API server and worker within seconds (at most 10, the cache time), and never more
than the 60 seconds the specification allows. How it works:
[Central Admin](../core/central-admin.md).

## 1. Pick the smallest switch that stops the problem

| Situation | Switch | Effect |
|---|---|---|
| The AI is causing serious harm, or you're unsure of the scope | `platform` | The whole AI stops: assistants, public brain and actions. Product apps keep working without it |
| Actions look wrong (bookings, payments, cancellations) | `writes` | **Read-only mode.** Answers still work. No new cards, no confirmations, and queued actions that haven't been sent are closed as `WRITES_PAUSED` (nothing done) |
| One product's integration is misbehaving | `product <id>` (e.g. `karryam`) | The assistant is off in that app only |
| A model provider is down, leaking or misbehaving | `provider <route>` (e.g. `groq`) | That provider is skipped; the next route answers |
| One model gives bad answers, on any provider | `model <model id>` (e.g. `qwen3-4b`) | That model is skipped everywhere |
| One action has a bug | `tool <tool name>` (e.g. `sandbox.orders.create`) | It disappears from the menu; cards and sends for it are refused |
| One agent misbehaves | `agent <name>` | Agents are switched off as soon as the agent framework is live |

Actions already sent to a product keep being **checked** (reconciled), even with `writes` or
`platform` on, so nothing is left unclear.

## 2. Turn it on (R2: one person, fresh MFA)

**Normal route: Central Admin API** (`/docs` → *admin: kill switches*), as an `operator` or above:

1. Sign in: `POST /v1/admin/auth/login`, then `POST /v1/admin/auth/login/mfa`.
2. If you signed in more than 5 minutes ago: `POST /v1/admin/auth/step-up` with a code.
3. `POST /v1/admin/kill-switches` with
   `{"scope": "writes", "reason": "wrong prices on orders, incident 42"}`
   (add `"target"` for product, provider, model, tool and agent).

**Break-glass: the server**, when the portal or staff sign-in is unavailable:

```bash
uv run python -m cosmicforge_ai.security.kill_switches on writes --by <your name> --reason "incident 42"
uv run python -m cosmicforge_ai.security.kill_switches on provider groq --by <you> --reason "outage"
uv run python -m cosmicforge_ai.security.kill_switches list
```

Server access is the control here. It is audited as `cli:<name>`, so use it only when the
API route is unavailable.

## 3. Check it took effect

- `GET /v1/status?product=<id>` shows `read_only` (writes) or `paused` (platform, product).
- `GET /v1/admin/kill-switches` lists it; `GET /v1/admin/kill-switches/history` shows who and why.
- Logs show `kill switch ON: scope=… target=…` on the API, and the worker refuses sends
  (`WRITES_PAUSED` / `TOOL_PAUSED`).

## 4. Turn it off again (R3: a second person approves)

Resuming brings the risk back, so one person can't do it alone:

1. Fix the cause, and write down how it was checked.
2. Request: `POST /v1/admin/kill-switches/{id}/off` with `{"reason": "fixed in release 1.4; checked with …"}`.
3. **A different** `operator` or above, with fresh MFA, reviews and approves:
   `POST /v1/admin/approvals/{approval_id}/approve` with a note. Requests expire after 30 minutes.
4. Check `GET /v1/status` is `available` again.

Break-glass only (`… kill_switches off <id> --by … --reason …`): if the admin API is down,
**two people agree first** and both names go in the reason.

## 5. Afterwards

- `GET /v1/admin/audit/verify` confirms the audit log is intact. For the record:
  `GET /v1/admin/audit?justification=…` (R1: your read is recorded too).
- Write the incident up, including which switch, when, who, why, and how it was fixed.
