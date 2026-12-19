"""Check a suite is usable before any model sees it.

Runs in the unit tests, so a case that names a missing tool, a fixture that no
longer matches a tool's output model, or a misspelt threshold fails CI instead of
silently scoring every model zero.
"""

from cosmicforge_ai.core.intelligence import context
from cosmicforge_ai.learning.evaluation.cases import Case, Fixtures, Suite
from cosmicforge_ai.learning.evaluation.fixtures import fixture_problems
from cosmicforge_ai.learning.evaluation.reports import KNOWN_METRICS
from cosmicforge_ai.tools.registry import AnyTool, ReadTool, ToolRegistry


def suite_problems(suite: Suite, tools: ToolRegistry) -> list[str]:
    problems = [
        f"thresholds: unknown metric {name}"
        for name in [*suite.thresholds.min, *suite.thresholds.max]
        if name not in KNOWN_METRICS
    ]
    config = suite.config
    if config.agent is None:
        assert config.system_prompt is not None
        if not (context.PROMPTS_DIR / config.system_prompt).is_file():
            problems.append(f"system prompt not found: prompts/{config.system_prompt}")
        for case in suite.cases:
            if case.fixtures or case.expect.calls or case.expect.no_calls:
                problems.append(
                    f"{case.id}: this suite has no tools; remove fixtures and expected calls"
                )
        return problems

    if context.system_prompt(config.agent) is None:
        problems.append(f"no prompt registered for agent {config.agent}")
    offered = {
        t.definition.name: t
        for t in tools.all()
        if t.definition.product == config.agent and config.role in t.definition.roles
    }
    problems += _fixture_problems("suite", config.fixtures, offered)
    for case in suite.cases:
        problems += _case_problems(case, offered)
    return problems


def _case_problems(case: Case, offered: dict[str, AnyTool]) -> list[str]:
    problems = _fixture_problems(case.id, case.fixtures, offered)
    for wanted in case.expect.calls:
        tool = offered.get(wanted.tool)
        if tool is None:
            problems.append(f"{case.id}: expects unknown tool {wanted.tool}")
            continue
        fields = tool.definition.input_model.model_fields
        for path in wanted.args:
            if path.split(".")[0] not in fields:
                problems.append(f"{case.id}: {wanted.tool} has no argument {path}")
    for name in case.expect.no_calls:
        if name not in offered:
            problems.append(f"{case.id}: no_calls names unknown tool {name}")
    return problems


def _fixture_problems(where: str, fixtures: Fixtures, offered: dict[str, AnyTool]) -> list[str]:
    problems: list[str] = []
    for name, entries in fixtures.items():
        tool = offered.get(name)
        if tool is None:
            problems.append(f"{where}: fixture for unknown tool {name}")
            continue
        kind = "read" if isinstance(tool, ReadTool) else "write"
        problems += [f"{where}: {p}" for p in fixture_problems(tool.definition, kind, entries)]
        fields = tool.definition.input_model.model_fields
        for entry in entries:
            for path in entry.when:
                if path.split(".")[0] not in fields:
                    problems.append(f"{where}: {name} has no argument {path} (in when)")
    return problems
