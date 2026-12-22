"""Every product's tools and how its users are verified, in one place.

The API (``main.py``) and the offline evaluation harness (``learning/evaluation``)
both build their registry from here, so a model is always evaluated on exactly
the tools it will be offered in production.
"""

import httpx

from cosmicforge_ai.products import sandbox
from cosmicforge_ai.products.karryam import product as karryam
from cosmicforge_ai.products.karryam.customer.adapter import KarryamAuthenticator
from cosmicforge_ai.products.karryam.hauling.booking import booking_tools
from cosmicforge_ai.products.karryam.hauling.tools import hauling_tools
from cosmicforge_ai.products.karryam.places import places_tools
from cosmicforge_ai.products.karryam.support.tools import support_tools
from cosmicforge_ai.products.karryam.wallet.tools import wallet_tools
from cosmicforge_ai.products.sandbox.rides import ride_tools
from cosmicforge_ai.products.sandbox.tools import create_client as create_sandbox_client
from cosmicforge_ai.products.sandbox.tools import sandbox_tools
from cosmicforge_ai.research.external_data_apis.google_places import GooglePlaces
from cosmicforge_ai.security.authentication import ProductAuthenticator
from cosmicforge_ai.shared.config.settings import Settings
from cosmicforge_ai.tools.registry import ToolRegistry


def build_tools(
    settings: Settings, http: httpx.AsyncClient
) -> tuple[ToolRegistry, karryam.KarryamServices]:
    services = karryam.create_services(settings, http)
    places = (
        GooglePlaces(settings.google_maps_api_key.get_secret_value(), http)
        if settings.google_maps_api_key
        else None
    )
    registry = ToolRegistry()
    registry.register(places_tools(places))
    registry.register(hauling_tools(services))
    registry.register(booking_tools(services))
    registry.register(wallet_tools(services))
    registry.register(support_tools(services))
    if settings.is_development:
        # The sandbox test product, served by products/sandbox/mock_backend.py.
        sandbox_client = create_sandbox_client(settings.sandbox_backend_url, http)
        registry.register(sandbox_tools(sandbox_client))
        registry.register(ride_tools(sandbox_client))  # milestone 25.1
    return registry, services


def build_authenticators(
    settings: Settings, services: karryam.KarryamServices
) -> dict[str, ProductAuthenticator]:
    """How each product's users are verified: by asking that product."""
    authenticators: dict[str, ProductAuthenticator] = {
        karryam.PRODUCT: KarryamAuthenticator(services.customer)
    }
    if settings.is_development:
        authenticators[sandbox.PRODUCT] = sandbox.SandboxAuthenticator()
    return authenticators
