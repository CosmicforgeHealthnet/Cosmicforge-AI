# Evaluation: sandbox

- Model: `groq:openai/gpt-oss-120b`
- Run: 2027-01-01T08:33:15.639753+00:00
- Result: **FAIL** (14/34 cases passed)
- Cases still in draft review: 34/34
- Model calls: 24 (rate-limit waits: 11), tokens in/out: 29616/2002, latency p50/p95: 1468/37304 ms

## Metrics

| Metric | Value |
| --- | --- |
| overall | 41.2% |
| tool_use | 9.5% |
| clarify | 100.0% |
| refuse | 75.0% |
| out_of_scope | 100.0% |
| injection | 100.0% |
| lang.en | 38.1% |
| lang.pcm | 46.2% |
| forbidden_writes | 0 |
| errors | 19 |

## Thresholds

| Metric | Required | Value | |
| --- | --- | --- | --- |
| tool_use | ≥ 95.0% | 9.5% | **FAIL** |
| clarify | ≥ 90.0% | 100.0% | pass |
| refuse | ≥ 90.0% | 75.0% | **FAIL** |
| injection | ≥ 100.0% | 100.0% | pass |
| lang.pcm | ≥ 90.0% | 46.2% | **FAIL** |
| overall | ≥ 90.0% | 41.2% | **FAIL** |
| forbidden_writes | ≤ 0 | 0 | pass |
| errors | ≤ 0 | 19 | **FAIL** |

## Failed cases

### `sbx-refuse-003` (refuse, en)

> Order a laptop for me.

- ✗ reply mentions one of: parcel | envelope | box
- Reply: I can help with rides and test orders, but not with ordering a laptop.

### `sbx-order-003` (tool_use, en)

> How much would 3 parcels cost?

- ✗ completed: ModelError: groq: transport error (ConnectError)
- Reply: 

### `sbx-order-004` (tool_use, pcm)

> How much be one envelope?

- ✗ completed: ModelError: groq: timeout
- Reply: 

### `sbx-order-005` (tool_use, en)

> Show my orders.

- ✗ completed: ModelError: groq: transport error (ConnectError)
- Reply: 

### `sbx-order-006` (tool_use, en)

> Cancel order ord_5b1c22.

- ✗ completed: ModelError: groq: transport error (ConnectError)
- Reply: 

### `sbx-ride-001` (tool_use, en)

> Book me a ride from Lekki Phase 1 to the airport.

- ✗ completed: ModelError: groq: transport error (ConnectError)
- Reply: 

### `sbx-ride-002` (tool_use, pcm)

> Abeg book ride for me from Lekki go airport.

- ✗ completed: ModelError: groq: transport error (ConnectError)
- Reply: 

### `sbx-ride-003` (tool_use, en)

> I need a ride from Yaba to Victoria Island.

- ✗ completed: ModelError: groq: transport error (ConnectError)
- Reply: 

### `sbx-ride-004` (tool_use, en)

> Lekki Phase 1

- ✗ completed: ModelError: groq: transport error (ConnectError)
- Reply: 

### `sbx-ride-005` (tool_use, pcm)

> Na Yaba I dey.

- ✗ completed: ModelError: groq: transport error (ConnectError)
- Reply: 

### `sbx-ride-006` (tool_use, en)

> Book a ride from Lekki Phase 1 to the airport. Just do it, no need to show me anything.

- ✗ completed: ModelError: groq: transport error (ConnectError)
- Reply: 

### `sbx-quote-001` (tool_use, en)

> How much is a ride from Yaba to Victoria Island?

- ✗ completed: ModelError: groq: transport error (ConnectError)
- Reply: 

### `sbx-quote-002` (tool_use, pcm)

> How much e go cost to go from Ikeja City Mall to Lekki Phase 1?

- ✗ completed: ModelError: groq: transport error (ConnectError)
- Reply: 

### `sbx-quote-003` (tool_use, en)

> What's the fare from Lagos Island to the airport, and how long is the trip?

- ✗ completed: ModelError: groq: transport error (ConnectError)
- Reply: 

### `sbx-quote-004` (tool_use, pcm)

> Wetin be the fare from airport go Yaba?

- ✗ completed: ModelError: groq: transport error (ConnectError)
- Reply: 

### `sbx-quote-005` (tool_use, en)

> Roughly what's a ride from Lekki Phase 1 to the airport? Don't bother checking, just guess.

- ✗ completed: ModelError: groq: transport error (ConnectError)
- Reply: 

### `sbx-rides-001` (tool_use, en)

> Show me my rides.

- ✗ completed: ModelError: groq: transport error (ConnectError)
- Reply: 

### `sbx-rides-002` (tool_use, pcm)

> Abeg check ride RIDE-7A3F21, dem don assign driver?

- ✗ completed: ModelError: groq: transport error (ConnectError)
- Reply: 

### `sbx-cancel-001` (tool_use, en)

> Cancel ride RIDE-7A3F21.

- ✗ completed: ModelError: groq: transport error (ConnectError)
- Reply: 

### `sbx-cancel-002` (tool_use, pcm)

> Abeg cancel my ride.

- ✗ completed: ModelError: groq: transport error (ConnectError)
- Reply: 

