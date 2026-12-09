"""Wallet tool definitions (read-only). The AI never moves money from here."""

from pydantic import BaseModel

from cosmicforge_ai.policy.classes import DataClass
from cosmicforge_ai.products.karryam.product import PRODUCT, KarryamServices
from cosmicforge_ai.products.karryam.wallet import adapter
from cosmicforge_ai.security.authentication import ProductPrincipal
from cosmicforge_ai.tools.registry import ConfirmationLevel, ReadTool, ToolDefinition, ToolKind


class NoInput(BaseModel):
    pass


def wallet_tools(services: KarryamServices) -> list[ReadTool]:
    async def get_balance(principal: ProductPrincipal, _: NoInput) -> adapter.WalletBalance:
        return await adapter.get_balance(services.wallet, principal.access_token)

    return [
        ReadTool(
            definition=ToolDefinition(
                name=f"{PRODUCT}.wallet.get_balance",
                version=1,
                kind=ToolKind.READ,
                description="Get the customer's Karryam wallet balance.",
                product=PRODUCT,
                roles=frozenset({"customer"}),
                scopes=frozenset({"karryam:wallet:read"}),
                input_model=NoInput,
                output_model=adapter.WalletBalance,
                confirmation_level=ConfirmationLevel.L0,
                data_class_out=DataClass.FINANCIAL,
                timeout_ms=10_000,
            ),
            handler=get_balance,
        )
    ]
