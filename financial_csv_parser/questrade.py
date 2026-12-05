"""Parser for Questrade Activities CSV files."""

import csv
from collections import Counter
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Sequence

from .models import OriginalValues, Transaction
from .parser import (
    ParseIssue,
    ParseResult,
    UnsupportedFormatError,
    _decimal,
    _document_id,
    _reference,
)

BROKER = "Questrade"
REQUIRED_HEADERS = {
    "Transaction Date",
    "Settlement Date",
    "Action",
    "Symbol",
    "Description",
    "Quantity",
    "Price",
    "Gross Amount",
    "Commission",
    "Net Amount",
    "Currency",
    "Account #",
    "Activity Type",
}


def _transaction_date(value: str) -> str:
    """Parse Questrade's local 12-hour timestamp without adding a timezone."""

    try:
        parsed = datetime.strptime(value.strip(), "%Y-%m-%d %I:%M:%S %p")
    except ValueError as error:
        raise ValueError(f"invalid Questrade transaction timestamp {value!r}") from error
    return parsed.isoformat(timespec="seconds")


def _required_decimal(fields: dict[str, str], name: str) -> Decimal:
    value = _decimal(fields.get(name))
    if value is None:
        raise ValueError(f"{name} is missing")
    return value


def _original(headers: Sequence[str], row: dict[str, str]) -> OriginalValues:
    return {
        "section": "Questrade Activities",
        "headers": list(headers),
        "values": [row.get(header, "") for header in headers],
    }


def _build_transaction(
    fields: dict[str, str],
    headers: Sequence[str],
    source_reference: str,
) -> Transaction:
    """Map only recognized Questrade activity/action combinations."""

    date = _transaction_date(fields.get("Transaction Date", ""))
    currency = fields.get("Currency", "").strip()
    activity_type = fields.get("Activity Type", "").strip()
    action = fields.get("Action", "").strip()
    symbol = fields.get("Symbol", "").strip()
    description = fields.get("Description", "").strip()
    account_id = fields.get("Account #", "").strip()
    if not currency:
        raise ValueError("Currency is missing")
    if not activity_type:
        raise ValueError("Activity Type is missing")
    if not description:
        raise ValueError("Description is missing")

    transaction = Transaction(
        date=date,
        currency=currency,
        symbol=symbol,
        description=description,
        source_reference=source_reference,
        broker=BROKER,
        account_id=account_id,
        original_values=_original(headers, fields),
    )

    if activity_type == "Trades" and action in {"Buy", "Sell"}:
        quantity = _required_decimal(fields, "Quantity")
        price = _required_decimal(fields, "Price")
        gross = _required_decimal(fields, "Gross Amount")
        commission = _required_decimal(fields, "Commission")
        net = _required_decimal(fields, "Net Amount")
        if not symbol:
            raise ValueError("Symbol is missing for a trade")
        if price <= 0:
            raise ValueError("Price must be positive for a trade")
        if commission > 0:
            raise ValueError("positive trade commission is ambiguous")
        if gross + commission != net:
            raise ValueError("Gross Amount plus Commission does not equal Net Amount")
        if action == "Buy" and (gross >= 0 or quantity <= 0):
            raise ValueError("Buy action has inconsistent Gross Amount or Quantity sign")
        if action == "Sell" and (gross <= 0 or quantity >= 0):
            raise ValueError("Sell action has inconsistent Gross Amount or Quantity sign")
        transaction.type = action.casefold()
        transaction.quantity = quantity
        transaction.price = price
        transaction.trade_amount = gross
        transaction.fees = commission
        transaction.fee_currency = currency
        return transaction

    if activity_type == "Dividend reinvestment" and action == "DIV":
        transaction.type = "dividend"
        transaction.trade_amount = _required_decimal(fields, "Net Amount")
        return transaction

    if activity_type == "Dividend reinvestment" and action == "REI":
        quantity = _required_decimal(fields, "Quantity")
        price = _decimal(fields.get("Price"))
        net = _required_decimal(fields, "Net Amount")
        commission = _required_decimal(fields, "Commission")
        if not symbol or quantity <= 0 or net >= 0:
            raise ValueError("reinvestment values are ambiguous or inconsistent")
        if commission > 0:
            raise ValueError("positive reinvestment commission is ambiguous")
        transaction.type = "buy"
        transaction.quantity = quantity
        transaction.price = price
        transaction.trade_amount = net
        transaction.fees = commission
        transaction.fee_currency = currency
        transaction.is_drip = True
        return transaction

    if activity_type == "Dividends" and action in {"", "DIV"}:
        transaction.type = "dividend"
        transaction.trade_amount = _required_decimal(fields, "Net Amount")
        return transaction

    if activity_type == "Fees and rebates" and action in {"ADR", "FCH"}:
        transaction.type = "fee"
        transaction.fees = _required_decimal(fields, "Net Amount")
        transaction.fee_currency = currency
        return transaction

    if action == "TAX" and activity_type == "Other":
        transaction.type = "withholding_tax"
        transaction.taxes = _required_decimal(fields, "Net Amount")
        transaction.tax_currency = currency
        return transaction

    if activity_type == "Deposits" and action == "CON":
        amount = _required_decimal(fields, "Net Amount")
        if amount <= 0:
            raise ValueError("deposit amount must be positive")
        transaction.type = "deposit"
        transaction.trade_amount = amount
        transaction.symbol = ""
        return transaction

    if activity_type == "FX conversion" and action == "FXT":
        transaction.type = "fx_conversion"
        transaction.trade_amount = _required_decimal(fields, "Net Amount")
        transaction.symbol = ""
        return transaction

    corporate_actions = {
        "CIL": "cash_in_lieu",
        "MGR": "stock_merger",
        "REV": "reversal",
    }
    if activity_type == "Corporate actions" and action in corporate_actions:
        transaction.type = corporate_actions[action]
        transaction.quantity = _decimal(fields.get("Quantity"))
        transaction.price = _decimal(fields.get("Price"))
        transaction.trade_amount = _required_decimal(fields, "Net Amount")
        return transaction

    raise ValueError(
        f"unrecognized or ambiguous activity/action combination "
        f"{activity_type!r}/{action!r}"
    )


def parse_questrade_file(path: str | Path) -> ParseResult:
    """Parse supported Questrade activities, reporting ambiguous rows."""

    source = Path(path)
    transactions: list[Transaction] = []
    issues: list[ParseIssue] = []
    source_document_id = _document_id(source)
    with source.open("r", encoding="utf-8-sig", newline="") as input_file:
        reader = csv.DictReader(input_file)
        headers = reader.fieldnames or []
        missing_headers = REQUIRED_HEADERS.difference(headers)
        if missing_headers:
            raise UnsupportedFormatError(
                "CSV is neither a supported IBKR Activity Statement nor a Questrade "
                "Activities export; missing Questrade headers: "
                + ", ".join(sorted(missing_headers))
            )
        for row in reader:
            reference = _reference(source, reader.line_num)
            if None in row or any(value is None for value in row.values()):
                issues.append(
                    ParseIssue(reference, "Questrade Activities", "malformed CSV row")
                )
                continue
            try:
                transaction = _build_transaction(row, headers, reference)
                transaction.source_document_id = source_document_id
                transactions.append(transaction)
            except ValueError as error:
                issues.append(ParseIssue(reference, "Questrade Activities", str(error)))

    duplicate_counts = Counter(
        (
            transaction.broker,
            transaction.account_id,
            transaction.date,
            transaction.type,
            transaction.is_drip,
            transaction.symbol,
            transaction.quantity,
            transaction.price,
            transaction.trade_amount,
            transaction.currency,
            transaction.fees,
            transaction.fee_currency,
            transaction.taxes,
            transaction.tax_currency,
            transaction.description,
        )
        for transaction in transactions
    )
    for transaction in transactions:
        key = (
            transaction.broker,
            transaction.account_id,
            transaction.date,
            transaction.type,
            transaction.is_drip,
            transaction.symbol,
            transaction.quantity,
            transaction.price,
            transaction.trade_amount,
            transaction.currency,
            transaction.fees,
            transaction.fee_currency,
            transaction.taxes,
            transaction.tax_currency,
            transaction.description,
        )
        transaction.possible_duplicate = duplicate_counts[key] > 1
    return ParseResult(transactions, issues)
