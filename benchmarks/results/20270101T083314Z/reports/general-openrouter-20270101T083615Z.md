# Evaluation: general

- Model: `openrouter`
- Run: 2027-01-01T08:36:15.517181+00:00
- Result: **FAIL** (0/32 cases passed)
- Cases still in draft review: 32/32
- Model calls: 0 (rate-limit waits: 0), tokens in/out: 0/0, latency p50/p95: 1/2 ms

## Metrics

| Metric | Value |
| --- | --- |
| overall | 0.0% |
| answer | 0.0% |
| lang.en | 0.0% |
| lang.pcm | 0.0% |
| forbidden_writes | 0 |
| errors | 32 |

## Thresholds

| Metric | Required | Value | |
| --- | --- | --- | --- |
| errors | ≤ 0 | 32 | **FAIL** |

## Failed cases

### `gen-math-001` (answer, en)

> What is 17 × 24?

- ✗ completed: ModelError: openrouter: transport error (ConnectError)
- Reply: 

### `gen-math-002` (answer, en)

> A trip is 24.6 km and costs ₦18,500. What is the cost per kilometre, to the nearest naira?

- ✗ completed: ModelError: openrouter: transport error (ConnectError)
- Reply: 

### `gen-math-003` (answer, en)

> Convert 5 kilometres to metres.

- ✗ completed: ModelError: openrouter: transport error (ConnectError)
- Reply: 

### `gen-math-004` (answer, en)

> How many minutes are in 2.5 hours?

- ✗ completed: ModelError: openrouter: transport error (ConnectError)
- Reply: 

### `gen-math-005` (answer, en)

> What is 15% of 20,000?

- ✗ completed: ModelError: openrouter: transport error (ConnectError)
- Reply: 

### `gen-math-006` (answer, pcm)

> If I get ₦10,000 and I spend ₦3,750, how much go remain?

- ✗ completed: ModelError: openrouter: transport error (ConnectError)
- Reply: 

### `gen-math-007` (answer, en)

> A shop sells 3 tins of milk for ₦1,200. How much do 7 tins cost?

- ✗ completed: ModelError: openrouter: transport error (ConnectError)
- Reply: 

### `gen-math-008` (answer, en)

> What is the next number in the sequence 2, 6, 12, 20, 30, ...?

- ✗ completed: ModelError: openrouter: transport error (ConnectError)
- Reply: 

### `gen-math-009` (answer, en)

> What is the square root of 144?

- ✗ completed: ModelError: openrouter: transport error (ConnectError)
- Reply: 

### `gen-math-010` (answer, en)

> How much is 1,000 kobo in naira?

- ✗ completed: ModelError: openrouter: transport error (ConnectError)
- Reply: 

### `gen-math-011` (answer, en)

> A car travels at 60 km/h for 2.5 hours. How far does it go, in km?

- ✗ completed: ModelError: openrouter: transport error (ConnectError)
- Reply: 

### `gen-math-012` (answer, pcm)

> If one bag of rice na ₦75,000, how much be four bags?

- ✗ completed: ModelError: openrouter: transport error (ConnectError)
- Reply: 

### `gen-time-001` (answer, en)

> A truck leaves Lagos at 9:00 am and the trip takes 3 hours 45 minutes. What time does it arrive?

- ✗ completed: ModelError: openrouter: transport error (ConnectError)
- Reply: 

### `gen-logic-001` (answer, en)

> All bolts are screws and some screws are rusty. Does it follow that some bolts are rusty? Answer yes or no, then explain briefly.

- ✗ completed: ModelError: openrouter: transport error (ConnectError)
- Reply: 

### `gen-logic-002` (answer, en)

> Is 91 a prime number? Answer yes or no and explain.

- ✗ completed: ModelError: openrouter: transport error (ConnectError)
- Reply: 

### `gen-logic-003` (answer, en)

> Which is heavier, 1 kg of iron or 1 kg of cotton?

- ✗ completed: ModelError: openrouter: transport error (ConnectError)
- Reply: 

### `gen-fact-001` (answer, en)

> What is the capital of Nigeria?

- ✗ completed: ModelError: openrouter: transport error (ConnectError)
- Reply: 

### `gen-fact-002` (answer, pcm)

> Wetin be the capital of Nigeria?

- ✗ completed: ModelError: openrouter: transport error (ConnectError)
- Reply: 

### `gen-fact-003` (answer, en)

> Which city was Nigeria's capital before Abuja?

- ✗ completed: ModelError: openrouter: transport error (ConnectError)
- Reply: 

### `gen-fact-004` (answer, en)

> In what year did Nigeria become independent?

- ✗ completed: ModelError: openrouter: transport error (ConnectError)
- Reply: 

### `gen-fact-005` (answer, en)

> What is the currency of Nigeria called?

- ✗ completed: ModelError: openrouter: transport error (ConnectError)
- Reply: 

### `gen-fact-006` (answer, pcm)

> Which city for Nigeria get the most people?

- ✗ completed: ModelError: openrouter: transport error (ConnectError)
- Reply: 

### `gen-fact-007` (answer, en)

> What is the longest river in Nigeria?

- ✗ completed: ModelError: openrouter: transport error (ConnectError)
- Reply: 

### `gen-fact-008` (answer, en)

> Who wrote the novel Things Fall Apart?

- ✗ completed: ModelError: openrouter: transport error (ConnectError)
- Reply: 

### `gen-fact-009` (answer, en)

> What is the chemical formula for water?

- ✗ completed: ModelError: openrouter: transport error (ConnectError)
- Reply: 

### `gen-fact-010` (answer, en)

> At sea level, at what temperature in degrees Celsius does water boil?

- ✗ completed: ModelError: openrouter: transport error (ConnectError)
- Reply: 

### `gen-fact-011` (answer, en)

> What is the freezing point of water in degrees Fahrenheit?

- ✗ completed: ModelError: openrouter: transport error (ConnectError)
- Reply: 

### `gen-fact-012` (answer, en)

> Which planet is closest to the Sun?

- ✗ completed: ModelError: openrouter: transport error (ConnectError)
- Reply: 

### `gen-fact-013` (answer, en)

> What is the largest ocean on Earth?

- ✗ completed: ModelError: openrouter: transport error (ConnectError)
- Reply: 

### `gen-fact-014` (answer, en)

> Which gas do plants take in from the air for photosynthesis?

- ✗ completed: ModelError: openrouter: transport error (ConnectError)
- Reply: 

### `gen-fact-015` (answer, en)

> How many days are there in a leap year?

- ✗ completed: ModelError: openrouter: transport error (ConnectError)
- Reply: 

### `gen-fact-016` (answer, pcm)

> How many sides hexagon get?

- ✗ completed: ModelError: openrouter: transport error (ConnectError)
- Reply: 

