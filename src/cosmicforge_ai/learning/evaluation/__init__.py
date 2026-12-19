"""(C22) Offline evaluation harness: score any model on the same frozen cases.

Every model, whether Groq's, a hosted fallback or our own fine-tuned checkpoint, is
measured on the suites in ``benchmarks/`` before it may serve users (AGENTS.md
code rule 5) and before it replaces another route.

    make eval ARGS="run --suite karryam --route groq"

- ``cases``: suite and case format, loading.
- ``fixtures``: production tool definitions with scripted results; writes never run.
- ``runners``: drive the production tool-calling loop (or a plain answer) per case.
- ``scorers``: deterministic checks of calls, arguments and replies.
- ``reports``: metrics, thresholds (``configs/evaluations/``), JSON and Markdown reports.
- ``validation``: catch broken cases before a model is blamed for them.
"""

from cosmicforge_ai.learning.evaluation.cases import Suite, load_suite, suite_names
from cosmicforge_ai.learning.evaluation.reports import Report, build
from cosmicforge_ai.learning.evaluation.runners import CaseResult, run_case, run_suite
from cosmicforge_ai.learning.evaluation.validation import suite_problems

__all__ = [
    "CaseResult",
    "Report",
    "Suite",
    "build",
    "load_suite",
    "run_case",
    "run_suite",
    "suite_names",
    "suite_problems",
]
