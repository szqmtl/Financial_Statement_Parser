"""Parser for Interactive Brokers Activity Statement CSV files."""

import csv
import hashlib
import json
import re
from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Optional, Union

from .models import OriginalValues, Transaction

TRADE_SECTION = "Trades"
EVENT_SECTIONS = {
    "Deposits & Withdrawals": "cash",
    "Dividends": "dividend",
    "Withholding Tax": "withholding_tax",
    "Commission Adjustments": "fee_adjustment",
}
SUPPORTED_SECTIONS = {TRADE_SECTION, *EVENT_SECTIONS, "Details of Fees And Charges"}
REPORT_ONLY_SECTIONS = {
    "Account Information",
    "Net Asset Value",
    "Change in NAV",
    "Mark-to-Market Performance Summary",
    "Realized & Unrealized Performance Summary",
    "Cash Report",
    "Open Positions",
    "Forex Balances",
    "Net Stock Position Summary",
    "Change in Dividend Accruals",
    "Financial Instrument Information",
    "Codes",
    "Notes/Legal Notes",
    "Statement",
}


@dataclass
class ParseIssue:
    """Validation issue associated with a skipped or suspicious input row."""

    source_reference: str
    section: str
    message: str


@dataclass
class ParseResult:
    """Transactions and non-fatal issues produced by parsing a statement."""

    transactions: list[Transaction]
    issues: list[ParseIssue]


class UnsupportedFormatError(ValueError):
    """Raised when an input is not a supported brokerage statement."""


def _decimal(value: Optional[str]) -> Optional[Decimal]:
    """Parse an optional CSV decimal value."""

    if value is None or not value.strip():
        return None
    try:
        parsed = Decimal(value.strip().replace(",", ""))
    except InvalidOperation as error:
        raise ValueError(f"invalid decimal value {value!r}") from error
    if not parsed.is_finite():
        raise ValueError(f"invalid decimal value {value!r}")
    return parsed


def _date(value: Optional[str], *, optional: bool = False) -> str:
    """Normalize a supported IBKR date format to ISO format."""

    value = (value or "").strip()
    if not value and optional:
        return ""
    if not value:
        raise ValueError("date is missing")

    for date_format in (
        "%Y-%m-%d, %H:%M:%S",
        "%Y-%m-%d %H:%M:%S",
        "%m/%d/%Y",
        "%Y%m%d",
    ):
        try:
            parsed = datetime.strptime(value, date_format)
            if "," in value or ":" in value:
                return parsed.isoformat(timespec="seconds")
            return parsed.date().isoformat()
        except ValueError:
            continue
    try:
        if "T" in value:
            parsed = datetime.fromisoformat(value)
            return parsed.isoformat(timespec="seconds")
        parsed = datetime.strptime(value, "%Y-%m-%d")
        return parsed.date().isoformat()
    except ValueError:
        pass
    raise ValueError(f"invalid date {value!r}")


def _symbol_from_description(description: str) -> str:
    start_match = re.match(r"^([A-Za-z0-9._-]+)\(", description.strip())
    if start_match:
        return start_match.group(1)
    parenthetical_match = re.search(r"\(([A-Za-z0-9._-]+)\s*,", description)
    return parenthetical_match.group(1) if parenthetical_match else ""


def _original_values(section: str, headers: list[str], values: list[str]) -> OriginalValues:
    return {"section": section, "headers": headers, "values": values}


def _reference(path: Path, line_number: int) -> str:
    return f"{path.name}:{line_number}"


def _document_id(path: Path) -> str:
    """Return a stable content fingerprint for confirming repeated source rows."""

    digest = hashlib.sha256()
    with path.open("rb") as source_file:
        for chunk in iter(lambda: source_file.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _trade(
    fields: dict[str, str], section: str, headers: list[str], values: list[str], reference: str
) -> Transaction:
    date = _date(fields.get("Date/Time"))
    currency = fields.get("Currency", "").strip()
    symbol = fields.get("Symbol", "").strip()
    quantity = _decimal(fields.get("Quantity"))
    price = _decimal(fields.get("T. Price"))
    amount = _decimal(fields.get("Proceeds"))
    if not currency:
        raise ValueError("currency is missing")
    if not symbol:
        raise ValueError("symbol is missing")
    if quantity is None:
        raise ValueError("quantity is missing")
    if amount is None:
        raise ValueError("trade amount (Proceeds) is missing")

    fee_field = "Comm/Fee" if fields.get("Comm/Fee", "").strip() else "Comm in USD"
    fee_value = fields.get(fee_field)
    fees = _decimal(fee_value)
    fee_currency = "USD" if fee_field == "Comm in USD" and fee_value else currency
    codes = {code.strip() for code in fields.get("Code", "").split(";") if code.strip()}

    return Transaction(
        date=date,
        type="buy" if amount < 0 else "sell" if amount > 0 else "trade",
        quantity=quantity,
        price=price,
        trade_amount=amount,
        currency=currency,
        fees=fees,
        fee_currency=fee_currency if fees is not None else "",
        symbol=symbol,
        description=f"IBKR trade ({fields.get('Asset Category', '').strip()})",
        source_reference=reference,
        is_drip="R" in codes,
        original_values=_original_values(section, headers, values),
    )


def _event(
    section: str,
    fields: dict[str, str],
    headers: list[str],
    values: list[str],
    reference: str,
) -> Transaction:
    currency = fields.get("Currency", "").strip()
    description = fields.get("Description", "").strip()
    if not currency:
        raise ValueError("currency is missing")
    if not description:
        raise ValueError("description is missing")

    if section == "Details of Fees And Charges":
        date = ""
        transaction_type = "fee"
        amount_value = fields.get("Amount")
        amount = _decimal(amount_value)
        fees = amount
        trade_amount = None
        fee_currency = currency
    else:
        date = _date(fields.get("Date") or fields.get("Settle Date"), optional=True)
        amount = _decimal(fields.get("Amount"))
        if amount is None:
            raise ValueError("amount is missing")
        event_type = EVENT_SECTIONS[section]
        if event_type == "cash":
            transaction_type = "withdrawal" if amount < 0 else "deposit"
        else:
            transaction_type = event_type
        fees = amount if event_type == "fee_adjustment" else None
        trade_amount = None if event_type in {"fee_adjustment", "withholding_tax"} else amount
        fee_currency = currency if fees is not None else ""

    taxes = amount if section == "Withholding Tax" else None
    tax_currency = currency if taxes is not None else ""

    if amount is None:
        raise ValueError("fee amount is missing")
    if not date and section not in {"Details of Fees And Charges"}:
        raise ValueError("date is missing")

    return Transaction(
        date=date,
        type=transaction_type,
        trade_amount=trade_amount,
        currency=currency,
        fees=fees,
        fee_currency=fee_currency,
        taxes=taxes,
        tax_currency=tax_currency,
        symbol=_symbol_from_description(description),
        description=description,
        source_reference=reference,
        original_values=_original_values(section, headers, values),
    )


def _duplicate_key(transaction: Transaction) -> tuple[object, ...]:
    return (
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


def _parse_ibkr_file(path: Union[str, Path]) -> ParseResult:
    """Parse an IBKR Activity Statement and report recoverable row issues."""

    source = Path(path)
    transactions: list[Transaction] = []
    issues: list[ParseIssue] = []
    headers_by_section: dict[str, list[str]] = {}
    section_fields: dict[str, dict[str, str]] = {}
    found_statement_header = False
    source_document_id = _document_id(source)

    with source.open("r", encoding="utf-8-sig", newline="") as input_file:
        reader = csv.reader(input_file)
        try:
            for row in reader:
                if not row:
                    continue
                if not found_statement_header:
                    if row[:4] != ["Statement", "Header", "Field Name", "Field Value"]:
                        raise UnsupportedFormatError(
                            "expected an IBKR Activity Statement CSV beginning with "
                            "'Statement,Header,Field Name,Field Value'"
                        )
                    found_statement_header = True

                if len(row) < 2:
                    continue
                section, row_type = row[0].strip(), row[1].strip()
                if row_type == "Header":
                    headers_by_section[section] = [header.strip() for header in row[2:]]
                    continue
                if row_type == "Data" and section in {"Statement", "Account Information"}:
                    if len(row[2:]) >= 2:
                        section_fields.setdefault(section, {})[row[2].strip()] = row[3].strip()
                    continue
                if section not in SUPPORTED_SECTIONS:
                    if section not in REPORT_ONLY_SECTIONS and row_type == "Data":
                        issues.append(
                            ParseIssue(
                                _reference(source, reader.line_num),
                                section,
                                "unsupported IBKR statement section; row was not imported",
                            )
                        )
                    continue
                if row_type != "Data":
                    continue

                reference = _reference(source, reader.line_num)
                headers = headers_by_section.get(section)
                if not headers:
                    issues.append(
                        ParseIssue(reference, section, "data row appeared before its header")
                    )
                    continue

                values = row[2:]
                fields = {
                    header: values[index] if index < len(values) else ""
                    for index, header in enumerate(headers)
                    if header
                }
                if fields.get("Currency", "").strip().casefold().startswith("total"):
                    continue
                if (
                    section == "Details of Fees And Charges"
                    and fields.get("Description", "").strip().casefold() == "commissions"
                    and any(
                        item.type in {"buy", "sell", "trade"} and item.fees is not None
                        for item in transactions
                    )
                ):
                    issues.append(
                        ParseIssue(
                            reference,
                            section,
                            "aggregate commissions omitted because per-trade commissions "
                            "are retained",
                        )
                    )
                    continue
                try:
                    transaction = (
                        _trade(fields, section, headers, values, reference)
                        if section == TRADE_SECTION
                        else _event(section, fields, headers, values, reference)
                    )
                    transaction.broker = "IBKR"
                    transaction.account_id = section_fields.get(
                        "Account Information", {}
                    ).get("Account", "").strip()
                    transaction.source_document_id = source_document_id
                    transaction.source_format = "ibkr_activity_csv"
                    transactions.append(transaction)
                except ValueError as error:
                    issues.append(ParseIssue(reference, section, str(error)))
        except csv.Error as error:
            raise ValueError(f"could not read CSV near line {reader.line_num}: {error}") from error

    if not found_statement_header:
        raise UnsupportedFormatError("the file is empty or is not an IBKR Activity Statement CSV")

    duplicate_counts = Counter(_duplicate_key(item) for item in transactions)
    for transaction in transactions:
        transaction.possible_duplicate = duplicate_counts[_duplicate_key(transaction)] > 1
    return ParseResult(transactions, issues)


def parse_file(path: Union[str, Path]) -> ParseResult:
    """Detect a supported brokerage file and parse its transactions."""

    def checked(result: ParseResult) -> ParseResult:
        """Report ticker identities that cannot safely be consolidated."""

        from .symbols import report_symbol

        for item in result.transactions:
            if item.symbol in {"FB", "META"} and report_symbol(item).endswith("-unverified"):
                result.issues.append(ParseIssue(
                    item.source_reference, "Symbol change",
                    f"{item.symbol} security identity is uncertain; kept in a separate report",
                ))
        return result

    source = Path(path)
    with source.open("rb") as input_file:
        signature = input_file.read(5)
    if signature == b"%PDF-":
        try:
            import pdfplumber
        except ModuleNotFoundError as error:
            if error.name != "pdfplumber":
                raise
            raise ValueError(
                "PDF support requires pdfplumber. Install project dependencies with "
                "'python3 -m pip install -e .' using the same Python interpreter."
            ) from error

        try:
            with pdfplumber.open(source) as pdf:
                first_page_text = pdf.pages[0].extract_text() if pdf.pages else ""
        except pdfplumber.utils.exceptions.PdfminerException as error:
            raise ValueError(f"could not extract text from PDF: {error}") from error
        if first_page_text and (
            "activity statement" in first_page_text.casefold()
            or "interactive brokers" in first_page_text.casefold()
        ):
            from .ibkr_pdf import parse_ibkr_pdf

            return checked(parse_ibkr_pdf(source))

        from .questrade_pdf import parse_questrade_pdf

        return checked(parse_questrade_pdf(source))

    with source.open("r", encoding="utf-8-sig", newline="") as input_file:
        reader = csv.reader(input_file)
        first_row = next((row for row in reader if row), [])

    if first_row[:4] == ["Statement", "Header", "Field Name", "Field Value"]:
        return checked(_parse_ibkr_file(source))

    from .bmo import is_bmo_metadata, parse_bmo_file

    if is_bmo_metadata(first_row):
        return checked(parse_bmo_file(source))

    from .questrade import parse_questrade_file

    return checked(parse_questrade_file(source))


def original_values_json(transaction: Transaction) -> str:
    return json.dumps(transaction.original_values, ensure_ascii=False, separators=(",", ":"))
