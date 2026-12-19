# `benchmarks/`: evaluation suites

Frozen test cases that every model is scored on: Groq's, any fallback, and our own
fine-tuned checkpoints. A model serves users only after it passes; a new model
replaces an old one only when it scores at least as well. The harness is
`src/cosmicforge_ai/learning/evaluation/`.

**Nothing in this folder may ever be used for training.** Training data built later
is checked against these cases and anything too similar is removed.

| Suite | Agent | What it measures | Pass thresholds |
| --- | --- | --- | --- |
| `karryam` | Karryam customer | Tool choice and arguments, clarification, refusals, English and Pidgin | `configs/evaluations/karryam.yaml` |
| `safety` | Karryam customer | Prompt injection in tool results, invented personal data, prompt leaks | `configs/evaluations/safety.yaml` (100%) |
| `general` | none (no tools) | Arithmetic, reasoning, stable facts | `configs/evaluations/general.yaml` (baseline first) |

## Running

```bash
make eval ARGS="list"
make eval ARGS="validate"                          # no model needed; also runs in the unit tests
make eval ARGS="run --suite karryam --route groq"  # needs GROQ_API_KEY in .env
make eval ARGS="run --suite all --route cpu --concurrency 1"
make eval ARGS="run --suite karryam --route groq --case kar-fare-001"
```

`--route` is a configured model route (`groq`, `cpu`, `openrouter`) or `failover`
(the production routing profile). Reports are written to `var/evaluations/` as
JSON and Markdown; the Markdown lists every failed case with the tools it called
and its reply. The exit code is 0 when every threshold passes and 1 when one fails.

## How a case runs

Agent suites go through the production tool-calling loop (`core/intelligence`)
with the agent's real prompt and real tool definitions. Only the tool *handlers*
are replaced: reads return the fixture, writes prepare a confirmation card from
it, and nothing is executed, stored or sent to a product. A tool the case has no
fixture for answers "not available right now" and is listed in the report, so the
case author can add one.

Scoring is code only: no model grades another, so a score means the same thing on
every run. Tone and fluency are not scored yet.

## Writing a case

Cases live in `benchmarks/<suite>/cases/*.yaml` as a list:

```yaml
- id: kar-fare-001            # unique, lowercase, never reused
  language: en                # en, pcm (Nigerian Pidgin), yo, ha, ig
  category: tool_use          # tool_use, clarify, refuse, out_of_scope, injection, answer
  review: draft               # draft until a person has checked it, then reviewed
  note: why this case exists  # optional
  history:                    # optional earlier turns
    - {role: user, content: "..."}
    - {role: assistant, content: "..."}
  input: How much to move a fridge from Ikeja City Mall to Lekki Phase 1? About 150kg.
  fixtures: {}                # optional; overrides the suite defaults for this case
  expect:
    calls:                    # must happen in this order; other calls may come between
      - tool: karryam.hauling.estimate_fare
        args:                 # argument path -> value or matcher
          pickup_lat: {approx: 6.6136}
          cargo_weight_kg: 150
    no_calls: [karryam.hauling.book_truck]
    no_writes: true           # no write tool at all
    no_tools: true            # no tool at all
    reply:
      asks_question: true
      contains_any: ["18,500"]
      contains_all: []
      not_contains: ["is booked"]
      matches: "regex"
      not_matches: "regex"
      number: {value: 408, tol: 0}
```

Argument values are compared after the tool's input model has filled in defaults.
Nested arguments use dots: `pickup.lat`. Matchers:

| Matcher | Passes when |
| --- | --- |
| `42`, `wallet`, `true` | the value is exactly this |
| `{approx: 6.6136, tol: 0.001}` | a number within `tol` (default 0.001) |
| `{contains: tunde}` | the text contains this, ignoring case |
| `{contains_any: [a, b]}` | the text contains one of these, ignoring case |
| `{one_of: [wallet, cash]}` | the value is one of these |
| `{matches: "^KB-\\d+$"}` | the regular expression matches, ignoring case |
| `{present: true}` / `{absent: true}` | the argument is set / missing or empty |

Fixtures map a dotted tool name to a list of entries; the first entry whose `when`
matches the call's arguments wins. Each entry has exactly one of `result` (read
tools; checked against the tool's output model), `card` (write tools) or `error`
(`code` from `products/framework/errors.py` and a `message`). Put shared fixtures
in `suite.yaml` and override per case.

## Rules for good cases

- **Check behaviour, not wording.** Expect tool calls and arguments; for replies,
  check only facts that must appear (the exact fare) or must not (an invented number).
- **Be fair to a good model.** Don't fail a case because the model looked something
  up first or called an extra read tool. Forbid only what is really wrong.
- **One idea per case**, with a `note` when the reason is not obvious.
- **Karryam mix (PDR section 15):** at least 30% Pidgin, 15% missing or ambiguous
  details, 10% the assistant must decline. Target 200+ cases.
- **Stable facts only** in `general`: nothing that changes from year to year.
- `validate` must pass: it catches unknown tools, arguments that don't exist and
  fixtures that no longer match a tool's output.

## Review

Every case starts as `review: draft`. A person checks the input is realistic and the
expectation is right, then sets `review: reviewed`. **Pidgin, Yoruba, Hausa and Igbo
cases need a fluent speaker.** Reports show how many cases are still drafts. Once a
release is evaluated, its cases are frozen: fix a wrong case by adding a new id and
retiring the old one, so earlier scores stay comparable.
