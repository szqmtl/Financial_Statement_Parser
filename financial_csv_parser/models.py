from dataclasses import dataclass, field
from decimal import Decimal
from typing import TypedDict


class OriginalValues(TypedDict, total=False):
    section: str
    headers: list[str]
    values: list[str]


@dataclass(slots=True)
class Transaction:
    date: str = ""
    type: str = ""
    quantity: Decimal | None = None
    price: Decimal | None = None
    trade_amount: Decimal | None = None
    currency: str = ""
    fees: Decimal | None = None
    fee_currency: str = ""
    symbol: str = ""
    description: str = ""
    source_reference: str = ""
    is_drip: bool = False
    possible_duplicate: bool = False
    original_values: OriginalValues = field(default_factory=OriginalValues)
