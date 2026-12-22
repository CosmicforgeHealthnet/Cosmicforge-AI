"""Break-glass command line for kill switches, for use on the server when the admin
portal or staff sign-in is unavailable. Every change is audited as ``cli:<--by>``.

    python -m cosmicforge_ai.security.kill_switches list
    python -m cosmicforge_ai.security.kill_switches on platform --by ada --reason "incident 42"
    python -m cosmicforge_ai.security.kill_switches on writes --by ada --reason "booking bug"
    python -m cosmicforge_ai.security.kill_switches on provider groq --by ada --reason "outage"
    python -m cosmicforge_ai.security.kill_switches on tool sandbox.orders.create --by ada \\
        --reason "wrong prices"
    python -m cosmicforge_ai.security.kill_switches off <switch id> --by ada --reason "fixed"

Scopes: platform, writes, product, provider, model, tool, agent. Through the admin API,
turning a switch off needs a second person (R3); here, server access is the control,
so use it only in emergencies and follow docs/security/kill-switch-procedure.md.
Uses DATABASE_URL and VALKEY_URL (to tell running processes at once).
"""

import argparse
import asyncio
import getpass
import io
import sys

from cosmicforge_ai.database.engine import create_engine
from cosmicforge_ai.database.session import create_session_factory
from cosmicforge_ai.infrastructure.messaging import create_valkey
from cosmicforge_ai.security.auditing import Actor
from cosmicforge_ai.security.kill_switches import signals, store
from cosmicforge_ai.security.kill_switches.board import Scope
from cosmicforge_ai.shared.config.settings import get_settings
from cosmicforge_ai.shared.errors import PlatformError


async def _run(args: argparse.Namespace) -> int:
    settings = get_settings()
    engine = create_engine(settings)
    db = create_session_factory(engine)
    valkey = create_valkey(settings)

    async def notify() -> None:
        await signals.publish(valkey)

    by = getattr(args, "by", None) or getpass.getuser()
    actor = Actor("cli", by)
    try:
        if args.command == "list":
            switches = await store.active(db)
            if not switches:
                print("no kill switches are on")
            for s in switches:
                target = f" {s.target}" if s.target else ""
                print(
                    f"{s.id}  {s.scope.value}{target}  since {s.set_at:%Y-%m-%d %H:%M}  "
                    f"by {s.set_by}: {s.reason}"
                )
        elif args.command == "on":
            s = await store.turn_on(
                db, Scope(args.scope), args.target, reason=args.reason, actor=actor, notify=notify
            )
            print(f"ON  {s.scope.value} {s.target}  id {s.id}")
        elif args.command == "off":
            s = await store.turn_off(
                db, args.switch_id, reason=args.reason, actor=actor, notify=notify
            )
            print(f"OFF {s.scope.value} {s.target}")
        return 0
    except PlatformError as exc:
        print(f"error: {exc.message}", file=sys.stderr)
        return 1
    finally:
        await valkey.aclose()
        await engine.dispose()


def main(argv: list[str] | None = None) -> int:
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(prog="python -m cosmicforge_ai.security.kill_switches")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("list", help="switches that are on")
    on = commands.add_parser("on", help="switch something off (stop it)")
    on.add_argument("scope", choices=[s.value for s in Scope])
    on.add_argument("target", nargs="?", default="")
    on.add_argument("--by", required=True, help="your name, for the audit log")
    on.add_argument("--reason", required=True)
    off = commands.add_parser("off", help="turn a switch off again (resume)")
    off.add_argument("switch_id")
    off.add_argument("--by", required=True)
    off.add_argument("--reason", required=True)
    return asyncio.run(_run(parser.parse_args(argv)))


if __name__ == "__main__":
    raise SystemExit(main())
