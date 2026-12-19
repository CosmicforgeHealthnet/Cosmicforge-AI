# Building training data

Our own model learns from examples a stronger **teacher** model produces, but only
examples that code can confirm are right. The builder is
`src/cosmicforge_ai/data/datasets/` (PDR C18); teacher rules are in
`learning/teacher_student/` (C19).

## How one example is made

1. **Draft.** A scenario writes a realistic request from a template and draws its
   own facts: places (approximate real coordinates in Lagos, Abuja and Ibadan),
   weights, fares, booking ids, balances. It also states what a correct answer
   must do, in the same `expect` format as the evaluation cases. Facts change on
   every draw, so the student learns to **read them from tools**, not memorise them.
2. **Protect the test.** A draft within 0.9 similarity of any evaluation case in
   `benchmarks/`, or a repeat of an earlier draft, is skipped before the teacher
   is asked.
3. **Reword (half the drafts).** The teacher rewrites the request the way a real
   person would type it. The rewrite is used only if it keeps every place, number
   and id, stays in the same language and is not too close to an evaluation case.
4. **Teacher answers** through the production tool-calling loop with scripted
   tools. Nothing reaches a product; writes become cards and are never executed.
5. **Verify.** The answer is kept only if every expectation passes, it used only
   scripted tools, made no malformed call, quoted no amount no tool or user gave,
   and came from a training-eligible teacher.

## Running

```bash
make dataset ARGS="sets"
make dataset ARGS="preview --set karryam --count 20"     # no model: review the drafts
make dataset ARGS="generate --set karryam --count 500 --route groq --name karryam-v1"
make dataset ARGS="generate --set general --count 300 --route groq --name general-v1"
make dataset ARGS="finalize --name karryam-v1"           # rebuild split and manifest
```

`generate` writes every record as soon as it is ready. Run the same command again
to resume after a stop; raise `--count` to extend a dataset. Changing `--seed` or
`--set` needs a new `--name`.

On Groq's free tier expect rate-limit waits: the builder waits and retries, so a
run is slow but completes. A Karryam example costs roughly 10,000–15,000 input
tokens (the prompt and tool definitions are sent on every model call).

## Output (`var/datasets/<name>/`, never committed)

| File | Contents |
| --- | --- |
| `train.jsonl`, `validation.jsonl` | One example per line: `messages` and `tools` in the OpenAI chat format, plus `meta` (scenario, language, teacher, reworded). Ready for `apply_chat_template(messages, tools=tools)` in Unsloth or TRL. |
| `records.jsonl` | Every draft with its outcome; rejected ones keep the reply and the reasons. |
| `manifest.json` | Options, git commit, teacher, counts, rejection reasons, file hashes. |
| `summary.md` | The same, for people. |

## Rules

- **Synthetic data only.** Real conversations join later through experience records,
  de-identified and checked with `policy.allowed()` for training use.
- **Teachers must be eligible.** Only models listed in `learning/teacher_student/`
  (licence reviewed) may teach. Today that is `openai/gpt-oss-120b` (Apache-2.0)
  on Groq; confirm Groq's service terms before any real user data is involved.
- **Never put API keys in a notebook.** Data is generated on your machine; Kaggle or
  Colab only receive the finished JSONL.
- **Pidgin templates are drafts** until a fluent speaker reviews them
  (`preview` shows them; `products/karryam/scenarios.py` holds them).

## Adding scenarios

A product adds a `ScenarioSet` next to its adapters (see
`products/karryam/scenarios.py`) and lists it in `data/datasets/sets.py`. The unit
tests then check every draft against the real tool definitions, check that drafts
are reproducible, and check that Pidgin templates contain Pidgin.
