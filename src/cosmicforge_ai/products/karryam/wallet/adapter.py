"""Read calls to KarryGo payment-wallet-service, as the signed-in customer."""

from typing import Any

from pydantic import BaseModel

from cosmicforge_ai.products.framework.client import ProductClient
from cosmicforge_ai.shared.schemas import Money


class WalletBalance(BaseModel):
    available: Money
    held_for_trips: Money


def to_wallet_balance(data: dict[str, Any]) -> WalletBalance:
    currency = str(data.get("currency") or "NGN")
    return WalletBalance(
        available=Money.from_minor(int(data.get("available_kobo", 0)), currency),
        held_for_trips=Money.from_minor(int(data.get("escrow_kobo", 0)), currency),
    )


async def get_balance(client: ProductClient, token: str) -> WalletBalance:
    data = await client.get("/wallets/me", token=token)
    return to_wallet_balance(data)
