"""Valkey (cache, rate limits, stream fan-out, kill-switch signals)"""

from redis.asyncio import Redis

from cosmicforge_ai.shared.config.settings import Settings


def create_valkey(settings: Settings) -> Redis:
    """Connections are opened on first use."""
    return Redis.from_url(settings.valkey_url, decode_responses=True)
