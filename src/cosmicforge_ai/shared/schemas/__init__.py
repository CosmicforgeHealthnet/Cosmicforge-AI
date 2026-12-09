"""Pydantic models shared across modules."""

from pydantic import BaseModel

_SYMBOLS = {"NGN": "₦"}


class Money(BaseModel):
    """An amount exactly as the product reported it, in minor units (kobo for NGN).

    ``display`` is formatted in code so the model never does arithmetic on money.
    """

    amount_minor: int
    currency: str
    display: str

    @classmethod
    def from_minor(cls, amount_minor: int, currency: str = "NGN") -> "Money":
        major, minor = divmod(abs(amount_minor), 100)
        sign = "-" if amount_minor < 0 else ""
        symbol = _SYMBOLS.get(currency, f"{currency} ")
        cents = f".{minor:02d}" if minor else ""
        return cls(
            amount_minor=amount_minor,
            currency=currency,
            display=f"{sign}{symbol}{major:,}{cents}",
        )
