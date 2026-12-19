"""Product configs, public keys and the product kill switch."""

from datetime import UTC, datetime
from pathlib import Path

import pytest
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    NoEncryption,
    PrivateFormat,
    PublicFormat,
)
from tests.fixtures.auth import public_pem

from cosmicforge_ai.products.registry import (
    ProductState,
    ProductStatus,
    RegistryError,
    parse_public_key,
)
from cosmicforge_ai.products.registry.config import ConfigError, load_configs
from cosmicforge_ai.security.authentication.central import load_products, signing_key
from cosmicforge_ai.security.kill_switches import ProductSwitch
from cosmicforge_ai.shared.config.settings import Settings
from cosmicforge_ai.shared.errors import PlatformError

# ─── public keys ──────────────────────────────────────────────────────────────


def test_an_ed25519_public_key_is_accepted() -> None:
    key = Ed25519PrivateKey.generate()

    assert parse_public_key(public_pem(key)) == key.public_key()


def test_a_private_key_is_refused() -> None:
    pem = (
        Ed25519PrivateKey.generate()
        .private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption())
        .decode()
    )

    with pytest.raises(RegistryError, match="private key"):
        parse_public_key(pem)


def test_other_key_types_are_refused() -> None:
    pem = (
        ec.generate_private_key(ec.SECP256R1())
        .public_key()
        .public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo)
        .decode()
    )

    with pytest.raises(RegistryError, match="Ed25519"):
        parse_public_key(pem)


def test_garbage_is_refused() -> None:
    with pytest.raises(RegistryError, match="valid PEM"):
        parse_public_key("-----BEGIN PUBLIC KEY-----\nnope\n-----END PUBLIC KEY-----\n")


# ─── configs/products ─────────────────────────────────────────────────────────


def write(folder: Path, name: str, text: str) -> None:
    (folder / f"{name}.yaml").write_text(text, encoding="utf-8")


def test_the_repository_configs_load() -> None:
    configs = load_configs()

    assert configs["karryam"].roles == {"customer"}
    assert configs["sandbox"].development_only


def test_a_config_must_match_its_file_name(tmp_path: Path) -> None:
    write(tmp_path, "karryam", "id: cfmeet\nname: X\nroles: [user]\n")

    with pytest.raises(ConfigError, match="does not match"):
        load_configs(tmp_path)


@pytest.mark.parametrize(
    "text",
    [
        "id: shop\nname: Shop\n",  # no roles
        "id: shop\nname: Shop\nroles: [user]\ncolour: blue\n",  # unknown field
        "id: shop\nname: Shop\nroles: [user]\ndata_class: medical\n",  # unknown class
    ],
)
def test_bad_configs_stop_startup(tmp_path: Path, text: str) -> None:
    write(tmp_path, "shop", text)

    with pytest.raises(ConfigError):
        load_configs(tmp_path)


def test_development_only_products_are_dropped_outside_development() -> None:
    development = Settings(_env_file=None)  # type: ignore[call-arg]
    production = Settings(_env_file=None, app_env="production")  # type: ignore[call-arg]

    assert "sandbox" in load_products(development)
    assert "sandbox" not in load_products(production)
    assert "karryam" in load_products(production)


def test_a_signing_key_is_required_outside_development() -> None:
    production = Settings(_env_file=None, app_env="staging")  # type: ignore[call-arg]

    with pytest.raises(RuntimeError, match="ASSISTANT_TOKEN_SIGNING_KEY"):
        signing_key(production)


def test_a_one_line_signing_key_from_env_is_read() -> None:
    key = Ed25519PrivateKey.generate()
    pem = key.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption()).decode()
    one_line = pem.replace("\n", "\\n")
    settings = Settings(  # type: ignore[call-arg]
        _env_file=None, app_env="production", assistant_token_signing_key=one_line
    )

    assert signing_key(settings).public_key() == key.public_key()


def test_legacy_header_sign_in_is_off_in_staging_and_production() -> None:
    for env, expected in (("development", True), ("ci", True), ("staging", False)):
        settings = Settings(_env_file=None, app_env=env)  # type: ignore[call-arg]
        assert settings.legacy_header_auth_enabled is expected


# ─── kill switch ──────────────────────────────────────────────────────────────


class Statuses:
    def __init__(self) -> None:
        self.status: dict[str, ProductStatus] = {"karryam": ProductStatus.ACTIVE}
        self.down = False
        self.reads = 0

    async def __call__(self, product: str) -> ProductState | None:
        self.reads += 1
        if self.down:
            raise ConnectionError("database down")
        status = self.status.get(product)
        return ProductState(product, status, None, None, datetime.now(UTC)) if status else None


async def code(switch: ProductSwitch, product: str = "karryam") -> str | None:
    try:
        await switch.ensure_enabled(product)
    except PlatformError as exc:
        return exc.code
    return None


async def test_a_pause_takes_effect_when_the_cache_expires() -> None:
    statuses, now = Statuses(), [0.0]
    switch = ProductSwitch(statuses, {"karryam"}, cache_seconds=10, clock=lambda: now[0])
    assert await code(switch) is None

    statuses.status["karryam"] = ProductStatus.PAUSED
    now[0] = 5
    assert await code(switch) is None  # still cached
    now[0] = 11
    assert await code(switch) == "PRODUCT_PAUSED"
    assert statuses.reads == 2


async def test_status_unreadable_fails_closed() -> None:
    statuses = Statuses()
    statuses.down = True

    assert await code(ProductSwitch(statuses, {"karryam"})) == "ASSISTANT_UNAVAILABLE"


async def test_configured_but_unregistered_product_is_not_served() -> None:
    switch = ProductSwitch(Statuses(), {"karryam", "cfmeet"})

    assert await code(switch, "cfmeet") == "UNKNOWN_PRODUCT"


async def test_registered_but_unconfigured_product_is_not_served() -> None:
    statuses = Statuses()
    statuses.status["stray"] = ProductStatus.ACTIVE

    assert await code(ProductSwitch(statuses, {"karryam"}), "stray") == "UNKNOWN_PRODUCT"
