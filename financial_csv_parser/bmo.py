"""Parser for BMO transaction CSV exports."""

import csv
import re
from collections import Counter
from decimal import Decimal, DecimalException, Inexact, Rounded, localcontext
from pathlib import Path
from typing import Optional, Union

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

SHARE_UNITS = re.compile(r"\b(?:COM|COMMON SHARES?|SHARES?|SHS|ETF)\s*$", re.I)
ORDINARY_TICKER = re.compile(r"[A-Z]{1,6}(?:[.-][A-Z]{1,3})?", re.I)
UNSUPPORTED_UNITS = re.compile(
    r"\b(?:OPTION|OPTIONS|CALL|PUT|WARRANT|WARRANTS|RIGHT|RIGHTS|"
    r"FUTURE|FUTURES|BOND|BONDS|DEBENTURE|NOTE|NOTES|PREFERRED|PFD)\b",
    re.I,
)
KNOWN_SHARE_IDENTITIES = {("NVDA", "NVIDIA", "USD")}


def is_bmo_metadata(row: list[str]) -> bool:
    """Identify a BMO filter line without inspecting its filter values."""

    return bool(row and row[0].strip().startswith("Transaction Type="))


def _separator(row: list[str]) -> bool:
    """Recognize only a complete row of column-separator dashes."""

    return len(row) == len(HEADERS) and all(
        re.fullmatch(r"-+", value.strip()) for value in row
    )


def _estimate_trade(transaction: Transaction) -> str:
    """Estimate gross for supported per-share instruments with reliable inputs."""

    if transaction.trade_amount is not None:
        return ""
    quantity, price = transaction.quantity, transaction.price
    if quantity is None or not quantity.is_finite() or not quantity:
        return "quantity is missing or invalid"
    if price is None or not price.is_finite() or price <= 0:
        return "price is missing or invalid"
    if transaction.currency not in {"CAD", "USD"}:
        return "price currency is missing or unsupported"
    identity = (transaction.symbol.upper(), transaction.description.upper(), transaction.currency)
    if (
        not (
            SHARE_UNITS.search(transaction.description)
            or identity in KNOWN_SHARE_IDENTITIES
            or ORDINARY_TICKER.fullmatch(transaction.symbol)
        )
        or UNSUPPORTED_UNITS.search(transaction.description)
        or re.search(r"\d{6}[CP]\d{8}$", transaction.symbol, re.I)
    ):
        return "instrument units are unknown or unsupported"
    try:
        with localcontext() as context:
            context.prec = len(quantity.as_tuple().digits) + len(price.as_tuple().digits)
            context.traps[Inexact] = True
            context.traps[Rounded] = True
            amount = quantity.copy_abs() * price
            transaction.trade_amount = amount.copy_negate() if transaction.type == "buy" else amount
    except DecimalException:
        return "quantity times price cannot be calculated exactly"
    transaction.trade_amount_calculated = True
    return ""


def _estimate_commission(
    transaction: Transaction, total: Optional[Decimal], total_currency: str
) -> str:
    """Estimate a nonpositive commission from a valid same-currency total."""

    if transaction.fees is not None:
        return ""
    gross = transaction.trade_amount
    if not transaction.trade_amount_calculated or gross is None:
        return "calculated gross is unavailable"
    if total is None or not total.is_finite():
        return "Total Amount is missing or invalid"
    if not transaction.currency or total_currency != transaction.currency:
        return "price and total currencies are missing or differ"
    if (transaction.type == "buy" and (gross >= 0 or total >= 0)) or (
        transaction.type == "sell" and (gross <= 0 or total <= 0)
    ):
        return "trade total or gross has an ambiguous sign"
    try:
        with localcontext() as context:
            exponent = min(total.as_tuple().exponent, gross.as_tuple().exponent)
            context.prec = max(total.adjusted(), gross.adjusted()) - exponent + 2
            context.traps[Inexact] = True
            context.traps[Rounded] = True
            commission = total - gross
    except DecimalException:
        return "commission cannot be calculated exactly"
    if commission > 0:
        return "calculated commission is positive and ambiguous"
    transaction.fees = commission
    transaction.fee_currency = transaction.currency
    transaction.fees_calculated = True
    return ""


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
    trade = activity in {"buy", "sell", "reinvestment"}
    numeric_warnings: list[str] = []
    try:
        quantity = _decimal(fields["Quantity"])
    except ValueError:
        if not trade:
            raise
        quantity = None
        numeric_warnings.append("Quantity is invalid")
    try:
        price = _decimal(fields["Price"])
    except ValueError:
        if not trade:
            raise
        price = None
        numeric_warnings.append("Price is invalid")
    try:
        total = _decimal(fields["Total Amount"])
    except ValueError:
        if not trade:
            raise
        total = None
        numeric_warnings.append("Total Amount is invalid")
    price_currency = fields["Price Currency"].strip()
    total_currency = fields["Total Currency"].strip()
    warnings: list[str] = numeric_warnings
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

    if trade:
        if quantity and (quantity > 0 if activity == "sell" else quantity < 0):
            raise ValueError("trade quantity has an inconsistent sign")
        if price is not None and price < 0:
            warnings.append("Price is negative")
            price = None
        transaction.type = "sell" if activity == "sell" else "buy"
        transaction.is_drip = activity == "reinvestment"
        transaction.quantity = quantity
        transaction.price = price if price else None
        transaction.currency = price_currency
        reason = _estimate_trade(transaction)
        if reason:
            warnings.append(f"trade amount cannot be estimated: {reason}")
        elif (
            transaction.trade_amount_calculated
            and not SHARE_UNITS.search(transaction.description)
            and (transaction.symbol.upper(), transaction.description.upper(), transaction.currency)
            not in KNOWN_SHARE_IDENTITIES
        ):
            warnings.append("instrument units assumed to be shares; verify instrument and multiplier")
        commission_reason = _estimate_commission(transaction, total, total_currency)
        if commission_reason:
            warnings.append(f"commission cannot be estimated: {commission_reason}")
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


def _flag_possible_combined_totals(
    transactions: list[Transaction], issues: list[ParseIssue]
) -> None:
    """Suppress commissions when adjacent fills may share one reported total."""

    def group_key(transaction: Transaction) -> Optional[tuple[str, ...]]:
        """Identify comparable trades without assuming an order identifier."""

        if transaction.type not in {"buy", "sell"} or not (
            transaction.account_id and transaction.symbol and transaction.currency
        ):
            return None
        fields = dict(zip(transaction.original_values["headers"], transaction.original_values["values"]))
        settlement = fields["Settlement Date"].strip()
        if not settlement:
            return None
        return (
            transaction.account_id, transaction.symbol, transaction.type,
            transaction.date, settlement, transaction.currency, transaction.description,
        )

    def process(group: list[Transaction]) -> None:
        """Flag groups containing both a zero and a nonzero reported total."""

        totals: list[Decimal] = []
        for item in group:
            fields = dict(zip(item.original_values["headers"], item.original_values["values"]))
            try:
                total = _decimal(fields["Total Amount"])
            except ValueError:
                continue
            if total is not None:
                totals.append(total)
        if (
            not any(total == 0 for total in totals)
            or not any(total != 0 for total in totals)
            or not any(item.fees_calculated for item in group)
        ):
            return
        for item in group:
            if item.fees_calculated:
                item.fees = None
                item.fee_currency = ""
                item.fees_calculated = False
            issues.append(ParseIssue(item.source_reference, SECTION, "commission cannot be estimated: possible combined trade total across adjacent rows"))

    group: list[Transaction] = []
    previous_line = 0
    for transaction in transactions:
        key = group_key(transaction)
        line = int(transaction.source_reference.rsplit(":", 1)[1])
        if not key or not group or group_key(group[-1]) != key or line != previous_line + 1:
            process(group)
            group = []
        if key:
            group.append(transaction)
        previous_line = line
    process(group)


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

    _flag_possible_combined_totals(transactions, issues)
    counts = Counter(_duplicate_key(item) for item in transactions)
    for transaction in transactions:
        transaction.possible_duplicate = counts[_duplicate_key(transaction)] > 1
    return ParseResult(transactions, issues)
