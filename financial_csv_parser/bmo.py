"""Parser for BMO transaction CSV exports."""

import csv
import re
from collections import Counter
from pathlib import Path
from typing import Union

from .models import Transaction
from .parser import (
    ParseIssue,
    ParseResult,
    UnsupportedFormatError,
    _date,
    _decimal,
    _document_id,
    _duplicate_key,
    _reference,
)

HEADERS = (
    "Transaction Date",
    "Settlement Date",
    "Account name",
    "Account type",
    "Account number",
    "Activity Description",
    "Description",
    "Symbol",
    "Quantity",
    "Price",
    "Price Currency",
    "Total Amount",
    "Total Currency",
)
METADATA_KEYS = ("Transaction Type", "Product Type", "Symbol", "From", "To")
SECTION = "BMO Transactions"


def is_bmo_metadata(row: list[str]) -> bool:
    """Identify a BMO filter line without inspecting its filter values."""

    return bool(row and row[0].strip().startswith("Transaction Type="))


def _separator(row: list[str]) -> bool:
    """Recognize only a complete row of column-separator dashes."""

    return len(row) == len(HEADERS) and all(
        re.fullmatch(r"-+", value.strip()) for value in row
    )


def _build_transaction(
    fields: dict[str, str], headers: list[str], values: list[str], reference: str
) -> tuple[Transaction, list[str]]:
    """Normalize supported activities and return warnings for uncertain fields."""

    date = _date(fields["Transaction Date"])
    _date(fields["Settlement Date"], optional=True)
    activity = fields["Activity Description"].strip().casefold()
    description = fields["Description"].strip()
    if not description:
        raise ValueError("Description is missing")
    quantity = _decimal(fields["Quantity"])
    price = _decimal(fields["Price"])
    total = _decimal(fields["Total Amount"])
    price_currency = fields["Price Currency"].strip()
    total_currency = fields["Total Currency"].strip()
    warnings: list[str] = []
    transaction = Transaction(
        date=date,
        symbol=fields["Symbol"].strip(),
        description=description,
        broker="BMO",
        account_id=fields["Account number"].strip(),
        source_reference=reference,
        source_format="bmo_transaction_csv",
        original_values={"section": SECTION, "headers": headers, "values": values},
    )
    if not transaction.account_id:
        warnings.append("Account number is missing; account identity is unknown")

    if activity in {"buy", "sell", "reinvestment"}:
        if quantity is None or (quantity >= 0 if activity == "sell" else quantity <= 0):
            raise ValueError("trade quantity is missing or has an inconsistent sign")
        if price is not None and price < 0:
            raise ValueError("trade price is negative")
        transaction.type = "sell" if activity == "sell" else "buy"
        transaction.is_drip = activity == "reinvestment"
        transaction.quantity = quantity
        transaction.price = price if price else None
        transaction.currency = price_currency
        warnings.append("trade total is unverified; trade amount and fees are unset")
        if total is None:
            warnings.append("Total Amount is missing")
        elif (activity == "sell" and total <= 0) or (
            activity != "sell" and total >= 0
        ):
            warnings.append("trade total has an inconsistent or ambiguous sign")
        if transaction.price is not None and not price_currency:
            warnings.append("Price Currency is missing")
        if total is not None and not total_currency:
            warnings.append("Total Currency is missing")
    else:
        if total is None:
            raise ValueError("Total Amount is missing")
        if not total_currency:
            warnings.append("Total Currency is missing")
        transaction.currency = total_currency
        transaction.quantity = quantity if quantity else None
        if activity == "dividend" and total > 0:
            transaction.type = "dividend"
            transaction.trade_amount = total
        elif activity == "non resident tax" and total < 0:
            transaction.type = "withholding_tax"
            transaction.taxes = total
            transaction.tax_currency = total_currency
        elif activity == "interest" and total > 0:
            transaction.type = "interest"
            transaction.trade_amount = total
        elif activity == "foreign exchange" and total != 0 and not transaction.symbol:
            transaction.type = "fx_conversion"
            transaction.trade_amount = total
        elif activity in {"other charge", "service charge"} and total < 0:
            transaction.type = "fee"
            transaction.fees = total
            transaction.fee_currency = total_currency
        elif activity == "contribution" and total > 0 and not transaction.symbol:
            transaction.type = "deposit"
            transaction.trade_amount = total
        elif activity == "withdrawal" and total < 0 and not transaction.symbol:
            transaction.type = "withdrawal"
            transaction.trade_amount = total
        else:
            raise ValueError(
                f"unrecognized or ambiguous activity {fields['Activity Description'].strip()!r} "
                "or amount sign"
            )

    return transaction, warnings


def parse_bmo_file(path: Union[str, Path]) -> ParseResult:
    """Parse BMO rows, retaining valid transactions and reporting review issues."""

    source = Path(path)
    document_id = _document_id(source)
    transactions: list[Transaction] = []
    issues: list[ParseIssue] = []
    with source.open("r", encoding="utf-8-sig", newline="") as input_file:
        reader = csv.reader(input_file, strict=True)
        try:
            metadata = next(reader, [])
            keys = [field.partition("=")[0].strip() for field in metadata[:5]]
            if not is_bmo_metadata(metadata) or keys != list(METADATA_KEYS):
                raise UnsupportedFormatError("invalid BMO transaction filter metadata")
            headers = next(reader, [])
            if tuple(headers) != HEADERS:
                raise UnsupportedFormatError("unexpected BMO transaction CSV headers")
            for row in reader:
                reference = _reference(source, reader.line_num)
                if not row or all(not value.strip() for value in row) or _separator(row):
                    continue
                if len(row) != len(headers):
                    issues.append(ParseIssue(reference, SECTION, "malformed CSV row"))
                    continue
                try:
                    transaction, warnings = _build_transaction(
                        dict(zip(headers, row)), headers, row, reference
                    )
                except ValueError as error:
                    issues.append(ParseIssue(reference, SECTION, str(error)))
                    continue
                transaction.source_document_id = document_id
                transactions.append(transaction)
                issues.extend(ParseIssue(reference, SECTION, warning) for warning in warnings)
        except csv.Error as error:
            raise ValueError(f"could not read CSV near line {reader.line_num}: {error}") from error

    counts = Counter(_duplicate_key(item) for item in transactions)
    for transaction in transactions:
        transaction.possible_duplicate = counts[_duplicate_key(transaction)] > 1
    return ParseResult(transactions, issues)
