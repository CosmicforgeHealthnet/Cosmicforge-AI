"""Central Admin from the server's command line.

    python -m cosmicforge_ai.administration create-owner --email ada@example.com --name "Ada"
    python -m cosmicforge_ai.administration list-staff

``create-owner`` makes the first owner (or another one in an emergency): it asks for a
password without showing it, shows the authenticator secret once, asks for a code from
the app to confirm it, then prints the recovery codes once. Everyone else is invited
through ``/v1/admin`` (an R3 request another person approves). Server access is the
control here, and the action is audited as ``cli:<your OS user>``.

Uses DATABASE_URL and ASSISTANT_TOKEN_SIGNING_KEY (the same as the API).
"""

import argparse
import asyncio
import getpass
import io
import sys

from cosmicforge_ai.database.engine import create_engine
from cosmicforge_ai.database.session import create_session_factory
from cosmicforge_ai.identity import staff
from cosmicforge_ai.identity.staff.secrets import StaffKeys
from cosmicforge_ai.security.authentication.central import signing_key
from cosmicforge_ai.shared.config.settings import get_settings
from cosmicforge_ai.shared.errors import PlatformError


async def _run(args: argparse.Namespace) -> int:
    settings = get_settings()
    if not settings.assistant_token_signing_key:
        print("ASSISTANT_TOKEN_SIGNING_KEY must be set (it protects staff secrets).")
        return 1
    keys = StaffKeys(signing_key(settings))
    engine = create_engine(settings)
    db = create_session_factory(engine)
    try:
        if args.command == "list-staff":
            for s in await staff.list_staff(db):
                mfa = "mfa" if s.mfa_enrolled else "NO MFA"
                print(f"{s.id}  {s.email:<32} {s.role:<15} {s.status:<9} {mfa}")
            return 0

        password = getpass.getpass("Password (at least 12 characters): ")
        if password != getpass.getpass("Repeat it: "):
            print("The passwords don't match.")
            return 1
        view, enrolment = await staff.create_owner(
            db,
            keys,
            email=args.email,
            name=args.name,
            password=password,
            by=getpass.getuser(),
        )
        print("\nAdd this to your authenticator app (shown once):")
        print(f"  secret: {enrolment.secret}")
        print(f"  link:   {enrolment.otpauth_uri}\n")
        for _ in range(3):
            code = await asyncio.to_thread(input, "Enter the 6-digit code from the app: ")
            try:
                codes = await staff.activate_mfa(db, keys, view.id, code)
            except PlatformError as exc:
                print(exc.message)
                continue
            print("\nOwner ready. Recovery codes (shown once; keep them safe):")
            for c in codes:
                print(f"  {c}")
            return 0
        print("Not confirmed. Run create-owner again with another email, or ask for help.")
        return 1
    except PlatformError as exc:
        print(f"error: {exc.message}")
        return 1
    finally:
        await engine.dispose()


def main(argv: list[str] | None = None) -> int:
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(prog="python -m cosmicforge_ai.administration")
    commands = parser.add_subparsers(dest="command", required=True)
    owner = commands.add_parser("create-owner", help="create an owner account")
    owner.add_argument("--email", required=True)
    owner.add_argument("--name", required=True)
    commands.add_parser("list-staff", help="list staff accounts")
    return asyncio.run(_run(parser.parse_args(argv)))


if __name__ == "__main__":
    raise SystemExit(main())
