"""Data models for parsed financial transactions."""

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Optional, TypedDict


class OriginalValues(TypedDict, total=False):
    section: str
    headers: list[str]
    values: list[str]
    source_text: str


@dataclass
class Transaction:
    """Normalized transaction imported from an activity statement."""

    date: str = ""
    type: str = ""
    quantity: Optional[Decimal] = None
    price: Optional[Decimal] = None
    trade_amount: Optional[Decimal] = None
    currency: str = ""
    fees: Optional[Decimal] = None
    fee_currency: str = ""
    taxes: Optional[Decimal] = None
    tax_currency: str = ""
    broker: str = ""
    account_id: str = ""
    source_document_id: str = ""
    source_format: str = ""
    symbol: str = ""
    description: str = ""
    source_reference: str = ""
    is_drip: bool = False
    possible_duplicate: bool = False
    original_values: OriginalValues = field(default_factory=OriginalValues)
    trade_amount_calculated: bool = False
    fees_calculated: bool = False
