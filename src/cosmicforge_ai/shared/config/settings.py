"""Application settings loaded from the environment (Infisical injects secrets at runtime)."""

from functools import lru_cache
from typing import Literal

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from cosmicforge_ai.shared.config import secrets


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_name: str = "CosmicForge AI"
    app_env: Literal["development", "ci", "staging", "production", "research"] = "development"
    app_version: str = "0.1.0"
    log_level: str = "INFO"

    database_url: str = "postgresql+asyncpg://cosmicforge:cosmicforge@localhost:5432/cosmicforge_ai"
    valkey_url: str = "redis://localhost:6379/0"

    model_timeout_seconds: float = 30.0
    # Model routes (models/router). A route is used only when configured.
    # Primary: Groq (free tier for development; real user data needs a paid no-training plan).
    groq_api_key: SecretStr | None = None
    groq_model: str = "openai/gpt-oss-120b"
    # Fallback: our own llama.cpp server, OpenAI-compatible, e.g. http://localhost:8080/v1
    cpu_model_base_url: str | None = None
    cpu_model_api_key: SecretStr | None = None
    cpu_model_name: str = "qwen3-4b"
    # Our own model is slow on a CPU: how long one call may take before the next route
    # (e.g. Groq) is asked instead.
    cpu_model_timeout_seconds: float = 90.0
    # Third route: OpenRouter. Pick a model that supports tool calling.
    openrouter_api_key: SecretStr | None = None
    openrouter_model: str | None = None
    # Commercial providers (spec 14.2). A route is used once its key and model are set.
    openai_api_key: SecretStr | None = None
    openai_model: str | None = None
    anthropic_api_key: SecretStr | None = None
    anthropic_model: str = "claude-opus-5-5"
    # low | medium | high | xhigh | max; empty = the model's default.
    anthropic_effort: str | None = None
    anthropic_max_tokens: int = 16_000
    gemini_api_key: SecretStr | None = None
    gemini_model: str | None = None
    # Hosted open-weight inference providers (independent of Groq).
    together_api_key: SecretStr | None = None
    together_model: str | None = None
    fireworks_api_key: SecretStr | None = None
    fireworks_model: str | None = None

    # Model route health (models/failover/health.py): a route is opened (skipped) after
    # this many failures in a row, rests this long, then one trial call may close it.
    circuit_failure_threshold: int = 3
    circuit_open_seconds: float = 30.0
    # Background probe of every route (free /models calls, no tokens); 0 = off.
    provider_health_interval_seconds: float = 60.0

    # Public brain (/v1/brain): anyone may prompt it without signing in.
    # Route order for its answers: our own model first, then the hosted fallbacks.
    brain_route_order: str = "cpu,groq,openrouter"
    # Signed-in chats: our own model first too (spec 14.2: internal model when it meets the
    # target). Staging and production skip it until it is certified for the assistant task.
    chat_route_order: str = "cpu,groq,openrouter"
    brain_requests_per_minute: int = 10
    brain_requests_per_day: int = 300

    # Embeddings for knowledge search: any OpenAI-compatible /embeddings
    # endpoint (for example llama.cpp started with --embedding). Unset = keyword
    # search only, never faked.
    embedding_base_url: str | None = None
    embedding_api_key: SecretStr | None = None
    embedding_model: str = "multilingual-e5-small"
    # Some embedding models (the e5 family) expect these prefixes.
    embedding_query_prefix: str = "query: "
    embedding_passage_prefix: str = "passage: "
    # Looked up before every answer: knowledge, and the user's earlier chats in this app.
    knowledge_passages_per_turn: int = 4
    # Vector hits further than this (cosine distance) are ignored; None = no cut-off.
    knowledge_max_distance: float | None = None
    history_items_per_turn: int = 6
    grounding_budget_chars: int = 6_000

    # Karryam backend (KarryGo services). Defaults match KarryGo's local ports.
    karryam_customer_url: str = "http://localhost:8101/api/v1/customer"
    karryam_hauling_url: str = "http://localhost:8104/api/v1/hauling"
    karryam_wallet_url: str = "http://localhost:8105/api/v1/payment-wallet"
    karryam_support_url: str = "http://localhost:8107/api/v1/support-disputes"

    # Google Places, for turning typed addresses into coordinates. Unset = place
    # lookup is switched off (dependency-blocked), never faked.
    google_maps_api_key: SecretStr | None = None

    # Central authentication (security/authentication).
    # Ed25519 private key (PEM) that signs assistant tokens. Required in staging and
    # production; in development and CI a temporary key is made at startup (tokens then
    # stop working when the API restarts).
    assistant_token_signing_key: SecretStr | None = None
    assistant_token_ttl_seconds: int = 300  # spec 17.3: delegated user access, 5 minutes max
    service_assertion_max_age_seconds: int = 60  # spec 17.3: signed service token, 60 seconds
    # The old way of signing in: the user's own product token plus an X-CF-Product
    # header. None = on in development and CI only.
    legacy_product_header_auth: bool | None = None
    products_config_dir: str = "configs/products"
    # How long a product's on/off status is cached; a pause takes effect within this.
    kill_switch_cache_seconds: float = 10.0

    # Streaming (Server-Sent Events). Events are kept this long for replay (PDR: 24 h).
    stream_retention_hours: int = 24
    stream_heartbeat_seconds: float = 15.0

    # Central Admin (/v1/admin): staff sign-in, approvals.
    staff_session_idle_minutes: int = 30
    staff_session_hours: int = 12
    staff_lockout_attempts: int = 5
    staff_lockout_minutes: int = 15
    staff_login_per_minute: int = 10  # per client address
    approval_ttl_minutes: int = 30
    # Comma-separated networks allowed to reach /v1/admin (e.g. "10.0.0.0/8,203.0.113.7/32").
    # Empty = any. Set it in production ("restricted access", spec 17.7).
    admin_allowed_networks: str = ""

    # Durable writes (core/orchestration). "dbos": workflows run in the worker process
    # (python -m cosmicforge_ai.workers). "inline": in the API process, for tests and
    # development only (not crash-safe; refused in staging and production).
    orchestrator: Literal["dbos", "inline"] = "dbos"
    # DBOS's own PostgreSQL database. None = DATABASE_URL's database name + "_dbos".
    dbos_database_url: str | None = None
    # A fixed id per worker process: a restarted worker recovers the workflows of the
    # same id. Give each worker its own (worker-1, worker-2, …).
    worker_id: str = "worker-1"
    # Change only when a workflow's steps change incompatibly: unfinished workflows are
    # recovered only by workers of the same version.
    workflow_version: str = "1"
    # How long Confirm waits for the product before answering (the app then polls).
    confirm_wait_seconds: float = 25.0
    # Base URL of the sandbox test product's mock backend (development only).
    sandbox_backend_url: str = "http://127.0.0.1:8190"

    # AI tracing (observability/tracing.py): Langfuse Cloud or self-hosted. Identifiers and
    # numbers only, never message text. Unset = off.
    langfuse_host: str | None = None
    langfuse_public_key: str | None = None
    langfuse_secret_key: SecretStr | None = None

    # Alerts for HQ (observability/alerts.py): always an audit event; also a JSON POST here
    # when set (a chat channel or on-call tool). Carries identifiers only.
    alert_webhook_url: SecretStr | None = None

    # Confirmation cards and spending limits (amounts in kobo).
    confirmation_ttl_seconds: int = 300
    assistant_action_limit_minor: int = 2_000_000  # ₦20,000 per action without reauthentication
    assistant_daily_limit_minor: int = 5_000_000  # ₦50,000 per user per day

    @property
    def is_development(self) -> bool:
        """Development and CI: test-only products and conveniences are allowed."""
        return self.app_env in ("development", "ci")

    @property
    def dbos_system_database_url(self) -> str:
        """DBOS's database: psycopg driver, and its own database next to ours."""
        if self.dbos_database_url:
            return self.dbos_database_url
        url = self.database_url.replace("postgresql+asyncpg://", "postgresql://", 1)
        base, _, name = url.rpartition("/")
        name, sep, query = name.partition("?")
        return f"{base}/{name}_dbos{sep}{query}"

    @property
    def legacy_header_auth_enabled(self) -> bool:
        if self.legacy_product_header_auth is None:
            return self.is_development
        return self.legacy_product_header_auth


@lru_cache
def get_settings() -> Settings:
    """The process settings. Secrets are fetched from Infisical first when it is
    configured (``shared/config/secrets.py``)."""
    secrets.load_into_environ()
    return Settings()
