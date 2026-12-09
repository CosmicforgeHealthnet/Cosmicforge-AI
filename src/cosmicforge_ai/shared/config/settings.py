"""Application settings loaded from the environment (Infisical injects secrets at runtime)."""

from functools import lru_cache
from typing import Literal

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_name: str = "CosmicForge AI"
    app_env: Literal["development", "ci", "staging", "production", "research"] = "development"
    app_version: str = "0.1.0"
    log_level: str = "INFO"

    database_url: str = "postgresql+asyncpg://cosmicforge:cosmicforge@localhost:5432/cosmicforge_ai"
    valkey_url: str = "redis://localhost:6379/0"

    model_routing_profile: str = "default"
    cpu_model_base_url: str | None = None
    inference_base_url: str | None = None
    langfuse_host: str | None = None

    object_storage_endpoint: str | None = None
    object_storage_bucket: str | None = None

    # Karryam backend (KarryGo services). Defaults match KarryGo's local ports.
    karryam_customer_url: str = "http://localhost:8101/api/v1/customer"
    karryam_hauling_url: str = "http://localhost:8104/api/v1/hauling"
    karryam_wallet_url: str = "http://localhost:8105/api/v1/payment-wallet"
    karryam_support_url: str = "http://localhost:8107/api/v1/support-disputes"

    # Google Places, for turning typed addresses into coordinates. Unset = place
    # lookup is switched off (dependency-blocked), never faked.
    google_maps_api_key: SecretStr | None = None

    # Confirmation cards and spending limits (amounts in kobo).
    confirmation_ttl_seconds: int = 300
    assistant_action_limit_minor: int = 2_000_000  # ₦20,000 per action without reauthentication
    assistant_daily_limit_minor: int = 5_000_000  # ₦50,000 per user per day

    trading_engine_url: str | None = None
    otel_exporter_otlp_endpoint: str | None = None


@lru_cache
def get_settings() -> Settings:
    return Settings()
