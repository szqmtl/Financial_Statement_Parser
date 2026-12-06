"""Position-aware parser for text-based Questrade historical statement PDFs."""

import re
from collections import Counter
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Optional

import pdfplumber

from .models import OriginalValues, Transaction
from .parser import ParseIssue, ParseResult, UnsupportedFormatError, _document_id

SECTION = "Questrade Historical Statement"
DATE_TRANSLATION = str.maketrans({"O": "0", "o": "0", "I": "1", "l": "1"})
DATE_TOKEN = re.compile(r"[0-9OIl]{2}-[0-9OIl]{2}-[0-9OIl]{4}")
FIELD_POSITIONS = {
    "quantity": 400,
    "cad_price": 430,
    "cad_gross": 459,
    "cad_commission": 499,
    "cad_net": 544,
    "usd_price": 584,
    "usd_gross": 618,
    "usd_commission": 666,
    "usd_net": 712,
}


def _normalise_token(value: str) -> str:
    """Normalize a PDF label while discarding report footnote markers."""

    return re.sub(r"[^a-z]", "", value.casefold())


def _line_groups(words: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    """Group position-extracted words by their vertical line."""

    lines: list[list[dict[str, Any]]] = []
    for word in sorted(words, key=lambda item: (item["top"], item["x0"])):
        if not lines or word["top"] - lines[-1][0]["top"] > 3.5:
            lines.append([word])
        else:
            lines[-1].append(word)
    return lines


def _is_activity_table_header(line: list[dict[str, Any]]) -> bool:
    """Recognize the documented Questrade transaction-table column headings."""

    regions = {
        "transaction_date": (0, 80),
        "settlement_date": (70, 135),
        "activity_type": (130, 187),
        "symbol": (180, 235),
        "description": (230, 400),
    }
    labels = {
        key: {_normalise_token(word["text"]) for word in line if low <= word["x0"] < high}
        for key, (low, high) in regions.items()
    }
    return (
        {"trans", "date"}.issubset(labels["transaction_date"])
        and {"settle", "date"}.issubset(labels["settlement_date"])
        and {"activity", "type"}.issubset(labels["activity_type"])
        and "symbol" in labels["symbol"]
        and "description" in labels["description"]
    )


def _parse_date(value: str) -> str:
    """Parse the statement's month-day-year date without adding a timezone."""

    normalised = value.translate(DATE_TRANSLATION)
    for date_format in ("%m-%d-%Y", "%Y-%m-%d", "%m/%d/%Y"):
        try:
            return datetime.strptime(normalised, date_format).date().isoformat()
        except ValueError:
            continue
    raise ValueError(f"invalid statement date {value!r}")


def _parse_number(value: str) -> Optional[Decimal]:
    """Parse a positioned statement amount, treating dashes as empty cells."""

    normalised = value.strip().replace(",", "").replace("$", "").replace("−", "-")
    normalised = normalised.replace("¹", "").replace("²", "").replace("³", "")
    if normalised in {"", "-", "--", "—", "–"}:
        return None
    negative = normalised.startswith("(") and normalised.endswith(")")
    if negative:
        normalised = normalised[1:-1]
    try:
        amount = Decimal(normalised)
    except InvalidOperation as error:
        raise ValueError(f"invalid statement amount {value!r}") from error
    if not amount.is_finite():
        raise ValueError(f"invalid statement amount {value!r}")
    return -amount if negative else amount


def _account_id(words: list[dict[str, Any]]) -> Optional[str]:
    """Extract one account number from a page, or mark a conflicting label unknown."""

    candidates: set[str] = set()
    found_label = False
    for line in _line_groups(words):
        for index, word in enumerate(line):
            if _normalise_token(word["text"]) not in {"account", "accountnumber"}:
                continue
            found_label = True
            following = [
                item
                for item in line[index + 1 :]
                if 0 < item["x0"] - word["x1"] < 160
            ]
            identifiers = [
                item["text"]
                for item in following
                if re.fullmatch(r"\d{6,12}", item["text"])
            ]
            candidates.update(identifiers)
    if not found_label:
        return None
    return next(iter(candidates)) if len(candidates) == 1 else ""


def _currency_columns(
    words: list[dict[str, Any]], header_top: float
) -> dict[str, str]:
    """Read currency labels above the table's left and right amount groups."""

    currencies: dict[str, str] = {}
    for word in words:
        if not header_top - 55 <= word["top"] <= header_top:
            continue
        currency = word["text"].strip().upper()
        if not re.fullmatch(r"[A-Z]{3}", currency):
            continue
        if 450 <= word["x0"] < 580:
            currencies["cad"] = currency
        elif 580 <= word["x0"] < 760:
            currencies["usd"] = currency
    return currencies


def _date_anchors(
    words: list[dict[str, Any]], header_top: float
) -> list[tuple[float, dict[str, Any]]]:
    """Find transaction rows beginning with a date in the first table column."""

    anchors = [
        (word["top"], word)
        for word in words
        if word["top"] > header_top + 4
        and word["x0"] < 80
        and DATE_TOKEN.fullmatch(word["text"])
    ]
    return sorted(anchors, key=lambda item: item[0])


def _statement_cells(
    line: list[dict[str, Any]],
) -> tuple[dict[str, Optional[Decimal]], Optional[str]]:
    """Assign numeric tokens to the nearest documented statement column."""

    cells: dict[str, Optional[Decimal]] = {}
    for word in line:
        if word["x0"] < 390 or word["x0"] > 760:
            continue
        value_text = word["text"].strip()
        if not re.fullmatch(r"[$()−+\-–—\d,.¹²³]+", value_text):
            continue
        nearest = min(FIELD_POSITIONS, key=lambda field: abs(FIELD_POSITIONS[field] - word["x0"]))
        if abs(FIELD_POSITIONS[nearest] - word["x0"]) > 24:
            continue
        if nearest in cells:
            return {}, f"multiple values found in the {nearest.replace('_', ' ')} column"
        try:
            cells[nearest] = _parse_number(value_text)
        except ValueError as error:
            return {}, str(error)
    return cells, None


def _row_transaction(
    row_words: list[dict[str, Any]],
    baseline: float,
    row_number: int,
    page_number: int,
    source_name: str,
    account_id: str,
    source_document_id: str,
    currencies: dict[str, str],
    next_baseline: float,
) -> tuple[Optional[Transaction], Optional[str]]:
    """Normalize one unambiguous Questrade PDF activity row."""

    source_reference = f"{source_name}:p{page_number}:r{row_number}"
    line = [word for word in row_words if abs(word["top"] - baseline) <= 4]
    transaction_date = next(
        (word["text"] for word in line if word["x0"] < 80 and DATE_TOKEN.fullmatch(word["text"])),
        "",
    )
    settlement_date = next(
        (
            word["text"]
            for word in line
            if 80 <= word["x0"] < 135 and DATE_TOKEN.fullmatch(word["text"])
        ),
        "",
    )
    try:
        date = _parse_date(transaction_date)
        settlement = _parse_date(settlement_date)
    except ValueError as error:
        return None, str(error)

    activity = " ".join(
        word["text"] for word in sorted(line, key=lambda item: item["x0"])
        if 130 <= word["x0"] < 187
    ).strip()
    symbol = " ".join(
        word["text"] for word in sorted(line, key=lambda item: item["x0"])
        if 180 <= word["x0"] < 235
    ).strip()
    description_words = [
        word for word in row_words
        if 235 <= word["x0"] < 398 and baseline - 1 <= word["top"] < next_baseline
    ]
    description = " ".join(
        word["text"]
        for word in sorted(description_words, key=lambda item: (item["top"], item["x0"]))
    ).strip()
    if not activity or not description:
        return None, "activity type or description is missing"

    cells, cell_error = _statement_cells(line)
    if cell_error:
        return None, cell_error
    active_blocks = []
    for block in ("cad", "usd"):
        block_values = [cells.get(f"{block}_{field}") for field in ("price", "gross", "commission", "net")]
        if any(value is not None for value in block_values):
            active_blocks.append(block)
    if len(active_blocks) != 1:
        return None, "amounts are missing or occupy multiple currency columns"
    block = active_blocks[0]
    currency = currencies.get(block, "")
    if not currency:
        return None, "currency label for the populated amount columns is missing"
    quantity = cells.get("quantity")
    reported_quantity = quantity
    price = cells.get(f"{block}_price")
    gross = cells.get(f"{block}_gross")
    commission = cells.get(f"{block}_commission")
    net = cells.get(f"{block}_net")
    lowered_activity = activity.casefold()

    transaction_type = ""
    is_drip = False
    fees = None
    taxes = None
    trade_amount = None
    if lowered_activity in {"buy", "purchase"}:
        transaction_type = "buy"
        is_drip = "reinv" in description.casefold()
        if not symbol or quantity is None or quantity <= 0 or price is None or price <= 0:
            return None, "buy row is missing a symbol, quantity, or positive price"
        if gross is None or gross >= 0:
            return None, "buy row has a missing or inconsistent gross amount"
        if commission is not None and commission > 0:
            return None, "buy row has an inconsistent positive commission"
        trade_amount = gross
        fees = commission
    elif lowered_activity in {"sell", "sale"}:
        transaction_type = "sell"
        if not symbol or quantity is None or quantity == 0 or price is None or price <= 0:
            return None, "sell row is missing a symbol or has inconsistent quantity or price"
        quantity = -abs(quantity)
        if gross is None or gross <= 0:
            return None, "sell row has a missing or inconsistent gross amount"
        if commission is not None and commission > 0:
            return None, "sell row has an inconsistent positive commission"
        trade_amount = gross
        fees = commission
    elif lowered_activity in {"div", "dividend"}:
        transaction_type = "dividend"
        trade_amount = net if net is not None else gross
        if trade_amount is None:
            return None, "dividend row has no reported amount"
    elif lowered_activity in {"tax", "withholding tax"}:
        transaction_type = "withholding_tax"
        taxes = net if net is not None else gross
        if taxes is None:
            return None, "tax row has no reported amount"
    elif lowered_activity in {"fee", "fees", "commission", "service fee"}:
        transaction_type = "fee"
        fees = net if net is not None else gross
        if fees is None:
            return None, "fee row has no reported amount"
    elif lowered_activity in {"deposit", "withdrawal"}:
        transaction_type = lowered_activity
        trade_amount = net if net is not None else gross
        if trade_amount is None:
            return None, "account activity row has no reported amount"
        symbol = ""
    elif lowered_activity in {"cil", "cash in lieu"}:
        transaction_type = "cash_in_lieu"
        trade_amount = net if net is not None else gross
    elif lowered_activity in {"mgr", "stock merger"}:
        transaction_type = "stock_merger"
        trade_amount = net if net is not None else gross
    elif lowered_activity in {"rev", "reversal"}:
        transaction_type = "reversal"
        trade_amount = net if net is not None else gross
    else:
        return None, f"unrecognized or ambiguous PDF activity type {activity!r}"

    row_text = " ".join(
        word["text"] for word in sorted(row_words, key=lambda item: (item["top"], item["x0"]))
        if baseline - 1 <= word["top"] < next_baseline
    )
    fields = {
        "Transaction Date": transaction_date,
        "Settlement Date": settlement_date,
        "Activity Type": activity,
        "Symbol": symbol,
        "Description": description,
        "Quantity": "" if reported_quantity is None else format(reported_quantity, "f"),
        "Price": "" if price is None else format(price, "f"),
        "Gross Amount": "" if gross is None else format(gross, "f"),
        "Commission": "" if commission is None else format(commission, "f"),
        "Net Amount": "" if net is None else format(net, "f"),
        "Currency": currency,
    }
    original_values: OriginalValues = {
        "section": SECTION,
        "headers": list(fields),
        "values": list(fields.values()),
        "source_text": row_text,
    }
    return (
        Transaction(
            date=date,
            type=transaction_type,
            quantity=quantity,
            price=price,
            trade_amount=trade_amount,
            currency=currency,
            fees=fees,
            fee_currency=currency if fees is not None else "",
            taxes=taxes,
            tax_currency=currency if taxes is not None else "",
            broker="Questrade",
            account_id=account_id,
            source_document_id=source_document_id,
            source_format="questrade_historical_pdf",
            symbol=symbol,
            description=description,
            source_reference=source_reference,
            is_drip=is_drip,
            original_values=original_values,
        ),
        None,
    )


def parse_questrade_pdf(path: str | Path) -> ParseResult:
    """Extract transaction rows from a text-based Questrade statement PDF."""

    source = Path(path)
    source_document_id = _document_id(source)
    transactions: list[Transaction] = []
    issues: list[ParseIssue] = []
    page_words: list[list[dict[str, Any]]] = []

    try:
        with pdfplumber.open(source) as pdf:
            for page in pdf.pages:
                page_words.append(page.extract_words(x_tolerance=2, y_tolerance=3) or [])
    except pdfplumber.utils.exceptions.PdfminerException as error:
        raise ValueError(f"could not extract text from PDF: {error}") from error

    if not any(page_words):
        raise UnsupportedFormatError(
            "PDF contains no extractable text; scanned PDFs and OCR are not supported"
        )

    found_table = False
    last_currencies: dict[str, str] = {}
    account_id = ""
    ambiguous_account = False
    for page_number, words in enumerate(page_words, 1):
        page_account_id = _account_id(words)
        if page_account_id is not None:
            account_id = page_account_id
            ambiguous_account = not page_account_id
        lines = _line_groups(words)
        header_lines = [line for line in lines if _is_activity_table_header(line)]
        if not header_lines:
            continue
        found_table = True
        if ambiguous_account:
            issues.append(
                ParseIssue(
                    f"{source.name}:p{page_number}",
                    SECTION,
                    "multiple account numbers are associated with this page; "
                    "its transactions were not imported",
                )
            )
            continue
        header_top = min(word["top"] for word in header_lines[0])
        page_currencies = _currency_columns(words, header_top)
        if page_currencies:
            last_currencies = page_currencies
        currencies = page_currencies or last_currencies
        anchors = _date_anchors(words, header_top)
        for row_number, (baseline, _) in enumerate(anchors, 1):
            if row_number < len(anchors):
                next_baseline = anchors[row_number][0]
            else:
                following_left_column = [
                    word["top"]
                    for word in words
                    if word["top"] > baseline + 4 and word["x0"] < 135
                ]
                next_baseline = min(
                    following_left_column,
                    default=max(word["bottom"] for word in words) + 1,
                )
            row_words = [
                word for word in words
                if baseline - 1 <= word["top"] < next_baseline
            ]
            transaction, issue = _row_transaction(
                row_words,
                baseline,
                row_number,
                page_number,
                source.name,
                account_id,
                source_document_id,
                currencies,
                next_baseline,
            )
            if issue:
                issues.append(
                    ParseIssue(
                        f"{source.name}:p{page_number}:r{row_number}",
                        SECTION,
                        issue,
                    )
                )
            elif transaction is not None:
                transactions.append(transaction)

    if not found_table:
        raise UnsupportedFormatError(
            "no supported Questrade transaction table was found in the text-based PDF"
        )
    if not transactions and not issues:
        issues.append(
            ParseIssue(source.name, SECTION, "statement contains no supported transaction rows")
        )

    from .questrade import _resolve_security_symbols

    _resolve_security_symbols(transactions, issues)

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
