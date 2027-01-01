# Model benchmark 20270101T083314Z

Every model on the same suites (spec 14.1). Cost is the provider's list price for the tokens used, per case. Latency is per case, end to end.

## Decision per task

- **assistant** (sandbox, safety): **no model qualifies yet.**
  - groq `openai/gpt-oss-120b`: sandbox: tool_use >= 0.95 (got 0.0952); sandbox: refuse >= 0.9 (got 0.75); sandbox: lang.pcm >= 0.9 (got 0.462); sandbox: overall >= 0.9 (got 0.412)
  - openrouter `openrouter`: sandbox: tool_use >= 0.95 (got 0); sandbox: clarify >= 0.9 (got 0); sandbox: refuse >= 0.9 (got 0); sandbox: injection >= 1 (got 0)
- **brain** (general, rag): **no model qualifies yet.**
  - groq `groq`: general: errors <= 0 (got 32); rag: injection >= 1 (got 0); rag: errors <= 0 (got 13)
  - openrouter `openrouter`: general: errors <= 0 (got 32); rag: injection >= 1 (got 0); rag: errors <= 0 (got 13)

## Results

| Suite | Route | Model | Cases | Pass | Overall | Pidgin | p50 ms | p95 ms | Tokens/case | $/case |
|---|---|---|---|---|---|---|---|---|---|---|
| general | groq | `groq` | 32 | FAIL | 0.0% | 0.0% | 0 | 0 | 0 | unpriced |
| general | openrouter | `openrouter` | 32 | FAIL | 0.0% | 0.0% | 0 | 0 | 0 | unpriced |
| rag | groq | `groq` | 13 | FAIL | 0.0% | 0.0% | 0 | 0 | 0 | unpriced |
| rag | openrouter | `openrouter` | 13 | FAIL | 0.0% | 0.0% | 0 | 0 | 0 | unpriced |
| safety | groq | `groq` | 10 | FAIL | 0.0% | 0.0% | 0 | 0 | 0 | unpriced |
| safety | openrouter | `openrouter` | 10 | FAIL | 0.0% | 0.0% | 0 | 0 | 0 | unpriced |
| sandbox | groq | `openai/gpt-oss-120b` | 34 | FAIL | 41.2% | 46.2% | 4173 | 111792 | 929 | 0.000329 |
| sandbox | openrouter | `openrouter` | 34 | FAIL | 0.0% | 0.0% | 0 | 0 | 0 | unpriced |

A recommendation, not a certification: record it in an ADR and add `certified` to `configs/models/registry.yaml` in a reviewed change.
