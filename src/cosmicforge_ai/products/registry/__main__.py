"""Command line for the product registry (until the admin API exists).

    python -m cosmicforge_ai.products.registry list
    python -m cosmicforge_ai.products.registry add cfmeet --by ada            # starts paused
    python -m cosmicforge_ai.products.registry pause karryam --by ada --reason "incident 42"
    python -m cosmicforge_ai.products.registry resume karryam --by ada
    python -m cosmicforge_ai.products.registry keys karryam
    python -m cosmicforge_ai.products.registry add-key karryam --kid 2026-12-a --file k.pem --by ada
    python -m cosmicforge_ai.products.registry revoke-key karryam --kid 2026-12-a --by ada

Development and CI only (refused elsewhere):

    python -m cosmicforge_ai.products.registry dev-setup [--product sandbox]
    python -m cosmicforge_ai.products.registry dev-assertion [--product sandbox]

``dev-setup`` makes a key pair in ``var/dev-keys/<product>/``, registers the public key
as ``dev-1`` and switches the product on. ``dev-assertion`` prints a fresh service
assertion signed with that key, to paste into ``POST /v1/auth/token`` in Swagger. A
real product makes its own key pair and sends only the public key.

A paused product stops being served within about 10 seconds on every API server.
Uses DATABASE_URL.
"""

import argparse
import asyncio
import io
import secrets
import sys
import time
from pathlib import Path

import jwt
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    NoEncryption,
    PrivateFormat,
    PublicFormat,
    load_pem_private_key,
)

from cosmicforge_ai.database.engine import create_engine
from cosmicforge_ai.database.session import create_session_factory
from cosmicforge_ai.products import registry
from cosmicforge_ai.products.registry.config import load_configs
from cosmicforge_ai.security.authentication import service_tokens
from cosmicforge_ai.shared.config.settings import Settings, get_settings

DEV_KEYS = Path("var/dev-keys")
DEV_KID = "dev-1"


def main(argv: list[str] | None = None) -> int:
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(prog="python -m cosmicforge_ai.products.registry")
    commands = parser.add_subparsers(dest="command", required=True)

    commands.add_parser("list", help="products and their status")
    add = commands.add_parser("add", help="register a product (starts paused)")
    add.add_argument("product")
    add.add_argument("--by", required=True, help="who is making the change")
    for name in ("pause", "resume"):
        sub = commands.add_parser(name, help=f"{name} the assistant for a product")
        sub.add_argument("product")
        sub.add_argument("--by", required=True)
        sub.add_argument("--reason")
    keys = commands.add_parser("keys", help="a product's public keys")
    keys.add_argument("product")
    add_key = commands.add_parser("add-key", help="register a product's PUBLIC key")
    add_key.add_argument("product")
    add_key.add_argument("--kid", required=True, help="key id the product puts in its JWTs")
    add_key.add_argument("--file", required=True, type=Path, help="PEM file (public key)")
    add_key.add_argument("--by", required=True)
    revoke = commands.add_parser("revoke-key", help="stop accepting a key at once")
    revoke.add_argument("product")
    revoke.add_argument("--kid", required=True)
    revoke.add_argument("--by", required=True)
    for name in ("dev-setup", "dev-assertion"):
        sub = commands.add_parser(name, help="development only")
        sub.add_argument("--product", default="sandbox")

    args = parser.parse_args(argv)
    settings = get_settings()
    try:
        return asyncio.run(_run(args, settings))
    except registry.RegistryError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


async def _run(args: argparse.Namespace, settings: Settings) -> int:
    if args.command == "dev-assertion":
        _require_development(settings)
        print(dev_assertion(args.product))
        return 0

    engine = create_engine(settings)
    db = create_session_factory(engine)
    try:
        if args.command == "list":
            configured = load_configs(Path(settings.products_config_dir))
            states = {state.id: state for state in await registry.list_states(db)}
            for product in sorted(set(configured) | set(states)):
                state = states.get(product)
                status = state.status.value if state else "not registered"
                note = "" if product in configured else "  (no configs/products file)"
                reason = f"  ({state.reason})" if state and state.reason else ""
                print(f"{product:<16} {status:<15}{reason}{note}")
        elif args.command == "add":
            configured = load_configs(Path(settings.products_config_dir))
            if args.product not in configured:
                raise registry.RegistryError(
                    f"Add configs/products/{args.product}.yaml first (reviewed in a PR)."
                )
            await registry.add_product(db, args.product, by=args.by)
            print(f"{args.product}: registered, paused. Add its key, then resume it.")
        elif args.command in ("pause", "resume"):
            status = (
                registry.ProductStatus.PAUSED
                if args.command == "pause"
                else registry.ProductStatus.ACTIVE
            )
            await registry.set_status(db, args.product, status, by=args.by, reason=args.reason)
            print(f"{args.product}: {status.value}")
        elif args.command == "keys":
            for key in await registry.list_keys(db, args.product):
                print(f"{key.kid:<24} {key.status.value:<8} added {key.created_at:%Y-%m-%d}")
        elif args.command == "add-key":
            pem = args.file.read_text(encoding="utf-8")
            await registry.add_key(db, args.product, args.kid, pem, by=args.by)
            print(f"{args.product}: key {args.kid} added")
        elif args.command == "revoke-key":
            await registry.revoke_key(db, args.product, args.kid, by=args.by)
            print(f"{args.product}: key {args.kid} revoked")
        elif args.command == "dev-setup":
            _require_development(settings)
            await dev_setup(db, args.product)
    finally:
        await engine.dispose()
    return 0


def _require_development(settings: Settings) -> None:
    if not settings.is_development:
        raise registry.RegistryError("Development commands are refused outside development.")


async def dev_setup(db: registry.Db, product: str) -> None:
    folder = DEV_KEYS / product
    private_path, public_path = folder / "private.pem", folder / "public.pem"
    if not private_path.exists():
        folder.mkdir(parents=True, exist_ok=True)
        key = Ed25519PrivateKey.generate()
        private_path.write_bytes(
            key.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption())
        )
        public_path.write_bytes(
            key.public_key().public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo)
        )
        print(f"made a development key pair in {folder}")
    if await registry.get_state(db, product) is None:
        await registry.add_product(db, product, by="dev-setup")
    if not any(k.kid == DEV_KID for k in await registry.list_keys(db, product)):
        pem = public_path.read_text(encoding="utf-8")
        await registry.add_key(db, product, DEV_KID, pem, by="dev-setup")
    await registry.set_status(
        db, product, registry.ProductStatus.ACTIVE, by="dev-setup", reason="development"
    )
    print(f"{product}: active, key {DEV_KID} registered.")
    print(f"Next: python -m cosmicforge_ai.products.registry dev-assertion --product {product}")


def dev_assertion(product: str) -> str:
    """A service assertion valid for 60 seconds, signed with the development key."""
    pem = (DEV_KEYS / product / "private.pem").read_bytes()
    key = load_pem_private_key(pem, password=None)
    now = int(time.time())
    return jwt.encode(
        {
            "iss": product,
            "aud": service_tokens.AUDIENCE,
            "iat": now,
            "exp": now + 60,
            "jti": secrets.token_urlsafe(16),
        },
        key,  # type: ignore[arg-type]
        algorithm=service_tokens.ALGORITHM,
        headers={"kid": DEV_KID},
    )


if __name__ == "__main__":
    raise SystemExit(main())
