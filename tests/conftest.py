"""Suite-wide rules.

``CI_FORBID_SKIPS=1`` (set in CI): a skipped test fails the run. Tests that need
PostgreSQL, Valkey or a real worker process skip themselves locally when those are missing,
which is convenient on a laptop but must never hide a mandatory test in CI (Phase 0
acceptance: "all mandatory automated tests pass without unjustified skips").

A test may still be skipped in CI only when it carries ``@pytest.mark.optional`` with a
reason, for example one that needs a paid provider key.
"""

import os

import pytest

FORBID_SKIPS = os.environ.get("CI_FORBID_SKIPS", "").lower() in ("1", "true", "yes")

_unjustified: list[str] = []


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers", "optional(reason): may be skipped in CI, for example without a paid key"
    )


def pytest_runtest_logreport(report: pytest.TestReport) -> None:
    if not FORBID_SKIPS or not report.skipped or getattr(report, "wasxfail", None):
        return
    if "optional" in report.keywords:
        return
    _unjustified.append(report.nodeid)


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    if FORBID_SKIPS and _unjustified and session.exitstatus == 0:
        session.exitstatus = pytest.ExitCode.TESTS_FAILED


def pytest_terminal_summary(terminalreporter) -> None:  # type: ignore[no-untyped-def]
    if FORBID_SKIPS and _unjustified:
        terminalreporter.section("skipped tests are not allowed in CI", red=True)
        for nodeid in _unjustified:
            terminalreporter.write_line(f"SKIPPED (not allowed): {nodeid}")
