"""DBOS worker entry point. Workflow state lives in PostgreSQL.

The DBOS launch is added in week 1 after the DBOS proof of concept passes its gate
(a booking workflow survives a worker kill, waits for confirmation and never books twice).
If the gate fails, the recorded fallback is Celery with a PostgreSQL state machine.
"""


def main() -> None:
    raise SystemExit("DBOS worker not implemented yet: see docs/requirements, section 5.5.")


if __name__ == "__main__":
    main()
