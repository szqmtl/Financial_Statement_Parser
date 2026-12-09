"""Conservative routing for known historical symbol changes."""

import re
from datetime import date

from .models import Transaction


def report_symbol(transaction: Transaction) -> str:
    """Route verified Facebook/Meta shares together without changing source symbols."""

    symbol = transaction.symbol
    if symbol not in {"FB", "META"}:
        return symbol
    try:
        day = date.fromisoformat(transaction.date[:10])
    except ValueError:
        return symbol + "-unverified"
    if transaction.currency != "USD":
        return symbol + "-unverified"
    if symbol == "FB" and not date(2012, 5, 18) <= day <= date(2022, 6, 8):
        return "FB-unverified"
    if symbol == "META" and day < date(2022, 6, 9):
        return "META-unverified"
    description = transaction.description.upper().strip()
    fields = dict(zip(
        transaction.original_values.get("headers", []),
        transaction.original_values.get("values", []),
    ))
    asset = fields.get("Asset Category", "").strip().casefold()
    named = bool(re.match(r"^(FACEBOOK|META PLATFORMS)\b", description))
    evidence = (
        description + " " + " ".join(transaction.original_values.get("values", []))
    ).upper()
    identifiers = set(re.findall(r"\b[A-Z]{2}[A-Z0-9]{9}[0-9]\b", evidence))
    isin = "US30303M1027" in identifiers
    if identifiers - {"US30303M1027"} or (asset and asset != "stocks"):
        return symbol + "-unverified"
    generic_ibkr = (
        transaction.broker == "IBKR"
        and transaction.type in {"buy", "sell"}
        and (description in {"IBKR TRADE", "IBKR TRADE (STOCKS)"})
        and asset == "stocks"
    )
    if transaction.type not in {"buy", "sell", "dividend", "withholding_tax", "fee"}:
        return symbol + "-unverified"
    if re.search(r"\b(?:OPTION|CALL|PUT|WARRANT|PREFERRED|BOND|ETF|FUND)\b", description):
        return symbol + "-unverified"
    return "META" if named or isin or generic_ibkr else symbol + "-unverified"
