"""Command line for the administrative audit log.

python -m cosmicforge_ai.security.auditing verify
python -m cosmicforge_ai.security.auditing recent [--limit 50] [--action kill_switch]
"""

import argparse
import asyncio
import io
import sys

from cosmicforge_ai.database.engine import create_engine
from cosmicforge_ai.database.session import create_session_factory
from cosmicforge_ai.security import auditing
from cosmicforge_ai.shared.config.settings import get_settings


async def _run(args: argparse.Namespace) -> int:
    engine = create_engine(get_settings())
    db = create_session_factory(engine)
    try:
        if args.command == "verify":
            check = await auditing.verify(db)
            if check.ok:
                print(f"audit chain intact: {check.events} events")
                return 0
            print(f"AUDIT CHAIN BROKEN at event {check.first_broken_id} ({check.events} intact)")
            return 2
        for event in reversed(
            await auditing.recent(db, limit=args.limit, action_prefix=args.action)
        ):
            target = f"{event.target_type}:{event.target_id}" if event.target_id else "-"
            print(
                f"{event.id:>6} {event.at:%Y-%m-%d %H:%M:%S} {event.actor_type}:{event.actor_id} "
                f"{event.action} {event.outcome} {target} {event.reason or ''}"
            )
        return 0
    finally:
        await engine.dispose()


def main(argv: list[str] | None = None) -> int:
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(prog="python -m cosmicforge_ai.security.auditing")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("verify", help="check the hash chain")
    recent = commands.add_parser("recent", help="latest events")
    recent.add_argument("--limit", type=int, default=50)
    recent.add_argument("--action", help="only actions starting with this")
    return asyncio.run(_run(parser.parse_args(argv)))


if __name__ == "__main__":
    raise SystemExit(main())
