# Milestone 25.1 live check: "Book me a ride to the airport"

Runs the first milestone (spec 25.1) against your **running** API, worker and the sandbox
product's mock backend, with **real models**, and prints PASS or FAIL for each requirement.
Development only. The automated version, with scripted models, is
`tests/integration/test_milestone_25_1.py`.

## Start the pieces (4 terminals, in the project folder)

```bash
uv run alembic upgrade head
uv run python -m cosmicforge_ai.products.registry dev-setup                # once
uv run uvicorn cosmicforge_ai.products.sandbox.mock_backend:app --port 8190   # 1: product
uv run python -m cosmicforge_ai.workers                                       # 2: worker
uv run uvicorn cosmicforge_ai.main:app --port 8000                            # 3: API
```

## Run the check (terminal 4)

```bash
uv run python examples/ride-milestone/check.py                   # the basic flow
uv run python examples/ride-milestone/check.py --block-primary   # Groq off: fallback answers
uv run python examples/ride-milestone/check.py --restart-worker  # you restart the worker mid-booking
```

| Requirement (25.1) | How it is checked |
|---|---|
| Identify missing information | The first reply asks a question and shows no card |
| Mock quote | The card's fare equals the mock product's own quote |
| Exact confirmation card | From Lekki Phase 1, to the airport, the product's fare |
| Execute, verify, reference | The worker books it, reads it back; reference `RIDE-…` |
| Survives a worker restart | `--restart-worker`: the booking is held at the product while you stop and start the worker |
| Repeated confirmation, no duplicates | Confirm three more times: same reference, exactly one ride created |
| Fallback when the primary is blocked | `--block-primary`: the Groq kill switch is turned on for the run (and off after); "answered by" shows the route |

Notes:

- With `--block-primary`, answers come from CPU Qwen, which is slow (20–40 s per step) and
  may need a nudge or two. The script allows two.
- The script uses the development sign-in header (`Bearer sandbox:<user>`), a fresh user
  each run, so earlier rides don't get in the way.
- Mock execution shows foundation readiness only. Production certification needs the
  real Karryam staging and production APIs.
