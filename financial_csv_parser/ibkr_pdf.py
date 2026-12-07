"""Position-aware parser for text-based Interactive Brokers statement PDFs."""

import re
from collections import Counter
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Optional, Union

import pdfplumber

from .models import OriginalValues, Transaction
from .parser import (
    ParseIssue,
    ParseResult,
    UnsupportedFormatError,
    _document_id,
    _duplicate_key,
    _event,
    _symbol_from_description,
    _trade,
)

SECTION_TYPES = {
    "trades": "Trades",
    "dividends": "Dividends",
    "withholding tax": "Withholding Tax",
    "deposits & withdrawals": "Deposits & Withdrawals",
}
KNOWN_CURRENCIES = {
    "AUD", "CAD", "CHF", "CNH", "CNY", "DKK", "EUR", "GBP", "HKD", "INR",
    "JPY", "KRW", "MXN", "NOK", "NZD", "SEK", "SGD", "USD", "ZAR",
}
NUMBER_TOKEN = re.compile(r"[$€£¥()−+\-–—\d,.]+")


def _normalise(value: str) -> str:
    """Normalize extracted headings for layout matching."""

    return re.sub(r"[^a-z/&.]", "", value.casefold())


def _line_groups(words: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    """Group words sharing a PDF text baseline."""

    lines: list[list[dict[str, Any]]] = []
    for word in sorted(words, key=lambda item: (item["top"], item["x0"])):
        if not lines or word["top"] - lines[-1][0]["top"] > 3.5:
            lines.append([word])
        else:
            lines[-1].append(word)
    return lines


def _line_text(line: list[dict[str, Any]]) -> str:
    """Join positioned words in reading order."""

    return " ".join(word["text"] for word in sorted(line, key=lambda item: item["x0"]))


def _section_markers(
    lines: list[list[dict[str, Any]]],
) -> list[tuple[float, float, str]]:
    """Find explicit transaction section titles and their horizontal positions."""

    markers = []
    for line in lines:
        normalized = _normalise(_line_text(line))
        for label, section in SECTION_TYPES.items():
            if normalized.startswith(_normalise(label)):
                markers.append(
                    (line[0]["top"], min(word["x0"] for word in line), section)
                )
                break
    return markers


def _header_value_x(
    line: list[dict[str, Any]], labels: set[str], *, after: float = -1
) -> Optional[float]:
    """Find a column heading's horizontal coordinate."""

    matches = [
        word["x0"]
        for word in line
        if _normalise(word["text"]) in labels and word["x0"] > after
    ]
    return min(matches) if matches else None


def _trade_headers(
    lines: list[list[dict[str, Any]]],
) -> list[dict[str, Any]]:
    """Recognize the two supported IBKR trade-table header variants."""

    headers = []
    for line in lines:
        date_x = _header_value_x(line, {"date/time"})
        symbol_x = _header_value_x(line, {"symbol"})
        quantity_x = _header_value_x(line, {"quantity"})
        amount_x = _header_value_x(line, {"amount"})
        proceeds_x = _header_value_x(line, {"proceeds"})
        if date_x is None or symbol_x is None or quantity_x is None:
            continue
        if proceeds_x is not None:
            price_x = _header_value_x(line, {"t.", "t.price"})
            if price_x is None:
                price_x = _header_value_x(line, {"price"}, after=quantity_x)
            commission_x = _header_value_x(line, {"comm/fee", "comm"})
            if price_x is None:
                continue
            headers.append(
                {
                    "top": line[0]["top"],
                    "kind": "standard_trade",
                    "date_x": date_x,
                    "date_end_x": quantity_x,
                    "symbol_x": symbol_x,
                    "quantity_x": quantity_x,
                    "price_x": price_x,
                    "amount_x": proceeds_x,
                    "commission_x": commission_x,
                    "commission_in_usd": (
                        commission_x is not None
                        and any(
                            word["text"].casefold() == "usd"
                            for word in line
                            if commission_x <= word["x0"] < commission_x + 45
                        )
                    ),
                    "code_x": _header_value_x(line, {"code"}),
                }
            )
        elif amount_x is not None:
            description_x = _header_value_x(line, {"description"})
            price_x = _header_value_x(
                line, {"trade", "tradeprice"}, after=quantity_x
            )
            if description_x is None or price_x is None:
                continue
            headers.append(
                {
                    "top": line[0]["top"],
                    "kind": "simple_trade",
                    "date_x": date_x,
                    "date_end_x": symbol_x,
                    "symbol_x": symbol_x,
                    "description_x": description_x,
                    "quantity_x": quantity_x,
                    "price_x": price_x,
                    "amount_x": amount_x,
                    "commission_x": None,
                    "code_x": _header_value_x(line, {"code"}),
                }
            )
    return headers


def _event_headers(lines: list[list[dict[str, Any]]]) -> list[dict[str, Any]]:
    """Find one or two side-by-side date/description/amount tables on a line."""

    result = []
    for line in lines:
        date_positions = sorted(
            word["x0"] for word in line if _normalise(word["text"]) == "date"
        )
        normalized = {_normalise(word["text"]) for word in line}
        if "symbol" in normalized and (
            "quantity" in normalized
            or any("collateral" in word["text"].casefold() for word in line)
        ):
            continue
        for index, date_x in enumerate(date_positions):
            boundary = date_positions[index + 1] if index + 1 < len(date_positions) else 800
            description_x = _header_value_x(
                line, {"description"}, after=date_x
            )
            if description_x is None or description_x >= boundary:
                continue
            amount_x = _header_value_x(line, {"amount"}, after=description_x)
            if amount_x is None or amount_x >= boundary:
                continue
            result.append(
                {
                    "top": line[0]["top"],
                    "kind": "event",
                    "date_x": date_x,
                    "date_end_x": description_x,
                    "description_x": description_x,
                    "amount_x": amount_x,
                    "code_x": _header_value_x(line, {"code"}, after=amount_x),
                    "column_end": boundary,
                }
            )
    return result


def _section_for_header(
    header: dict[str, Any],
    markers: list[tuple[float, float, str]],
    inherited: str,
) -> str:
    """Associate a table with the nearest visible section heading."""

    x = header["date_x"]
    prior = [
        marker
        for marker in markers
        if marker[0] <= header["top"] + 2 and abs(marker[1] - x) <= 400
    ]
    if prior:
        return min(
            prior,
            key=lambda marker: (
                header["top"] - marker[0],
                abs(marker[1] - x),
            ),
        )[2]
    return inherited


def _date_from_row(
    words: list[dict[str, Any]], date_x: float, date_end_x: Optional[float] = None
) -> Optional[str]:
    """Parse an IBKR PDF date/time from the given table column."""

    if not words:
        return None
    baseline = min(word["top"] for word in words)
    column = [
        word
        for word in words
        if date_x - 6 <= word["x0"] < (date_end_x or date_x + 75)
        and abs(word["top"] - baseline) < 8
    ]
    column.sort(key=lambda word: word["x0"])
    text = " ".join(word["text"] for word in column).strip().rstrip(",")
    text = re.sub(r"\s+", " ", text)
    for fmt in (
        "%Y-%m-%d, %H:%M:%S",
        "%Y-%m-%d %H:%M:%S",
        "%m/%d/%Y, %H:%M:%S",
        "%m/%d/%Y %H:%M:%S",
        "%Y-%m-%d",
        "%m/%d/%Y",
    ):
        try:
            parsed = datetime.strptime(text, fmt)
            return (
                parsed.isoformat(timespec="seconds")
                if "%H" in fmt
                else parsed.date().isoformat()
            )
        except ValueError:
            continue
    date_match = re.match(r"^(\d{4}-\d{2}-\d{2})(.*)$", text)
    if date_match:
        time_text = re.sub(r"[, ]+", " ", date_match.group(2)).strip()
        try:
            parsed = datetime.strptime(
                f"{date_match.group(1)} {time_text}", "%Y-%m-%d %H:%M:%S"
            )
            return parsed.isoformat(timespec="seconds")
        except ValueError:
            pass
    return None


def _number(words: list[dict[str, Any]], column_x: Optional[float]) -> Optional[Decimal]:
    """Parse the numeric token nearest a known column anchor."""

    if column_x is None:
        return None
    candidates = [
        word
        for word in words
        if abs(word["x0"] - column_x) <= 35
        and NUMBER_TOKEN.fullmatch(word["text"].strip())
        and any(character.isdigit() for character in word["text"])
    ]
    if not candidates:
        return None
    word = min(candidates, key=lambda item: abs(item["x0"] - column_x))
    value = word["text"].strip().replace(",", "").replace("−", "-")
    value = value.replace("$", "").replace("€", "").replace("£", "").replace("¥", "")
    negative = value.startswith("(") and value.endswith(")")
    if negative:
        value = value[1:-1]
    try:
        amount = Decimal(value)
    except InvalidOperation as error:
        raise ValueError(f"invalid statement amount {word['text']!r}") from error
    if not amount.is_finite():
        raise ValueError(f"invalid statement amount {word['text']!r}")
    return -amount if negative else amount


def _currency(
    words: list[dict[str, Any]],
    row_top: float,
    header: dict[str, Any],
    prior_markers: list[tuple[float, float, str]],
) -> str:
    """Resolve a row currency from its text or the nearest currency subsection."""

    inline = {
        word["text"].upper()
        for word in words
        if word["text"].upper() in KNOWN_CURRENCIES
        and word["x0"]
        >= (
            header["description_x"]
            if "description_x" in header
            else header["symbol_x"]
        )
    }
    if header["kind"] == "standard_trade":
        inline = set()
    if len(inline) == 1:
        return next(iter(inline))
    if len(inline) > 1:
        return ""
    matching = [
        (top, currency)
        for top, x, currency in prior_markers
        if top < row_top
        and abs(
            x
            - (
                header["symbol_x"]
                if "symbol_x" in header
                else header["date_x"]
            )
        )
        < 90
    ]
    return max(matching, key=lambda item: item[0])[1] if matching else ""


def _currency_markers(
    words: list[dict[str, Any]], header: dict[str, Any]
) -> list[tuple[float, float, str]]:
    """Collect standalone currency labels in the table's currency column."""

    x = header["symbol_x"] if "symbol_x" in header else header["date_x"]
    markers = []
    for word in words:
        currency = word["text"].upper()
        if (
            currency in KNOWN_CURRENCIES
            and word["top"] > header["top"]
            and abs(word["x0"] - x) < 40
        ):
            markers.append((word["top"], word["x0"], currency))
    return markers


def _account_id(page_words: list[list[dict[str, Any]]]) -> str:
    """Extract a single account identifier when explicitly associated with its label."""

    identifiers = set()
    for words in page_words[:2]:
        for line in _line_groups(words):
            for index, word in enumerate(line):
                if _normalise(word["text"]) not in {
                    "account",
                    "accountid",
                    "accountnumber",
                }:
                    continue
                following = [
                    item
                    for item in line[index + 1 :]
                    if 0 < item["x0"] - word["x1"] < 180
                ]
                identifiers.update(
                    item["text"]
                    for item in following
                    if re.fullmatch(r"[A-Z]\d{5,12}", item["text"], re.IGNORECASE)
                )
    return next(iter(identifiers)) if len(identifiers) == 1 else ""


def _source_text(words: list[dict[str, Any]]) -> str:
    """Retain the original positioned row text for audit."""

    return " ".join(
        word["text"] for word in sorted(words, key=lambda item: (item["top"], item["x0"]))
    )


def _row_words(
    words: list[dict[str, Any]],
    baseline: float,
    next_baseline: float,
    header: dict[str, Any],
) -> list[dict[str, Any]]:
    """Select words belonging to one row, excluding nearby table columns."""

    return [
        word
        for word in words
        if baseline - 1 <= word["top"] < next_baseline
        and word["x0"]
        >= min(
            header["date_x"],
            header.get("symbol_x", header["date_x"]),
            header.get("description_x", header["date_x"]),
        )
        - 6
        and word["x0"] < header.get("column_end", 800)
    ]


def _transaction_from_row(
    row_words: list[dict[str, Any]],
    baseline: float,
    header: dict[str, Any],
    section: str,
    currency_markers: list[tuple[float, float, str]],
    page_number: int,
    row_number: int,
    source_name: str,
    account_id: str,
    document_id: str,
) -> tuple[Optional[Transaction], Optional[str]]:
    """Normalize one identifiable IBKR PDF trade or activity row."""

    date_words = [
        word
        for word in row_words
        if header["date_x"] - 6
        <= word["x0"]
        < header.get("date_end_x", header["date_x"] + 75)
    ]
    date = _date_from_row(
        date_words, header["date_x"], header.get("date_end_x")
    )
    reference = f"{source_name}:p{page_number}:r{row_number}"
    if not date:
        return None, "invalid or missing transaction date"

    if header["kind"] in {"standard_trade", "simple_trade"}:
        symbols = [
            word["text"]
            for word in row_words
            if abs(word["x0"] - header["symbol_x"]) < 35
            and word not in date_words
            and re.fullmatch(r"[A-Za-z0-9._/-]+", word["text"])
        ]
        symbol = symbols[0] if symbols else ""
        quantity = _number(row_words, header["quantity_x"])
        price = _number(row_words, header["price_x"])
        amount = _number(row_words, header["amount_x"])
        commission = _number(row_words, header["commission_x"])
        if not symbol or quantity is None or price is None or amount is None:
            return None, "trade row is missing a symbol, quantity, price, or proceeds"
        currency = _currency(row_words, baseline, header, currency_markers)
        if not currency:
            return None, "trade currency is missing or ambiguous"
        codes = [
            word["text"]
            for word in row_words
            if header.get("code_x") is not None
            and abs(word["x0"] - header["code_x"]) < 35
            and re.fullmatch(r"[A-Za-z;]+", word["text"])
        ]
        commission_field = (
            "Comm in USD" if header.get("commission_in_usd") else "Comm/Fee"
        )
        fields = {
            "Date/Time": date,
            "Currency": currency,
            "Symbol": symbol,
            "Quantity": format(quantity, "f"),
            "T. Price": format(price, "f"),
            "Proceeds": format(amount, "f"),
            commission_field: "" if commission is None else format(commission, "f"),
            "Code": ";".join(codes),
        }
        description = ""
        if header["kind"] == "simple_trade":
            description_words = [
                word
                for word in row_words
                if word["x0"] >= header["description_x"]
                and word["x0"] < header["quantity_x"] - 10
            ]
            description = " ".join(
                word["text"]
                for word in sorted(
                    description_words, key=lambda item: (item["top"], item["x0"])
                )
                if word["text"].upper() not in KNOWN_CURRENCIES
            ).strip()
            fields["Description"] = description
        values = list(fields.values())
        original_values: OriginalValues = {
            "section": section,
            "headers": list(fields),
            "values": values,
            "source_text": _source_text(row_words),
        }
        transaction = _trade(fields, section, list(fields), values, reference)
        transaction.description = description or f"IBKR trade"
        transaction.original_values = original_values
    else:
        description_words = [
            word
            for word in row_words
            if word["x0"] >= header["description_x"]
            and word["x0"] < header["amount_x"] - 10
        ]
        description = " ".join(
            word["text"]
            for word in sorted(
                description_words, key=lambda item: (item["top"], item["x0"])
            )
        ).strip()
        amount = _number(row_words, header["amount_x"])
        currency = _currency(row_words, baseline, header, currency_markers)
        if not description or amount is None:
            return None, "activity row is missing a description or amount"
        if not currency:
            return None, "activity currency is missing or ambiguous"
        fields = {
            "Date": date,
            "Currency": currency,
            "Description": description,
            "Amount": format(amount, "f"),
        }
        values = list(fields.values())
        original_values = {
            "section": section,
            "headers": list(fields),
            "values": values,
            "source_text": _source_text(row_words),
        }
        transaction = _event(section, fields, list(fields), values, reference)
        transaction.original_values = original_values

    transaction.broker = "IBKR"
    transaction.account_id = account_id
    transaction.source_document_id = document_id
    transaction.source_format = "ibkr_activity_pdf"
    transaction.source_reference = reference
    return transaction, None


def parse_ibkr_pdf(path: Union[str, Path]) -> ParseResult:
    """Extract supported transaction sections from a text-based IBKR statement."""

    source = Path(path)
    document_id = _document_id(source)
    page_words: list[list[dict[str, Any]]] = []
    page_texts: list[str] = []
    try:
        with pdfplumber.open(source) as pdf:
            for page in pdf.pages:
                page_words.append(page.extract_words(x_tolerance=2, y_tolerance=3) or [])
                page_texts.append(page.extract_text() or "")
    except pdfplumber.utils.exceptions.PdfminerException as error:
        raise ValueError(f"could not extract text from PDF: {error}") from error

    combined_text = "\n".join(page_texts).casefold()
    if not any(page_words):
        raise UnsupportedFormatError(
            "PDF contains no extractable text; scanned PDFs and OCR are not supported"
        )
    if "activity statement" not in combined_text:
        raise UnsupportedFormatError("PDF is not a supported IBKR Activity Statement")

    account_id = _account_id(page_words)
    transactions: list[Transaction] = []
    issues: list[ParseIssue] = []
    inherited_section = ""
    for page_number, words in enumerate(page_words, 1):
        lines = _line_groups(words)
        markers = _section_markers(lines)
        previous_section = inherited_section
        headers = sorted(
            [*_trade_headers(lines), *_event_headers(lines)],
            key=lambda item: item["top"],
        )
        page_row_number = 0
        for header_index, header in enumerate(headers):
            section = _section_for_header(header, markers, previous_section)
            if section not in SECTION_TYPES.values():
                continue
            if header["kind"] in {"standard_trade", "simple_trade"} and section != "Trades":
                continue
            if header["kind"] == "event" and section == "Trades":
                continue
            table_end = min(
                (
                    next_header["top"]
                    for next_header in headers[header_index + 1 :]
                    if next_header["top"] > header["top"] + 2
                ),
                default=float("inf"),
            )
            next_markers = [
                top
                for top, marker_x, _ in markers
                if top > header["top"] and abs(marker_x - header["date_x"]) < 400
            ]
            if next_markers:
                table_end = min(table_end, min(next_markers))
            anchors = []
            for line in lines:
                row_date = _date_from_row(
                    line, header["date_x"], header.get("date_end_x")
                )
                if row_date and header["top"] + 3 < line[0]["top"] < table_end:
                    anchors.append(line[0]["top"])
            anchors = sorted(set(anchors))
            if not anchors:
                continue
            currency_markers = _currency_markers(words, header)
            for anchor_index, baseline in enumerate(anchors):
                page_row_number += 1
                next_baseline = (
                    anchors[anchor_index + 1]
                    if anchor_index + 1 < len(anchors)
                    else table_end
                )
                if next_baseline == float("inf"):
                    next_baseline = max(
                        (word["bottom"] for word in words), default=baseline + 1
                    ) + 1
                row_words = _row_words(words, baseline, next_baseline, header)
                transaction, issue = _transaction_from_row(
                    row_words,
                    baseline,
                    header,
                    section,
                    currency_markers,
                    page_number,
                    page_row_number,
                    source.name,
                    account_id,
                    document_id,
                )
                if issue:
                    issues.append(
                        ParseIssue(
                            f"{source.name}:p{page_number}:r{page_row_number}",
                            section,
                            issue,
                        )
                    )
                elif transaction is not None:
                    transactions.append(transaction)
        if markers:
            inherited_section = markers[-1][2]

    if not transactions and not issues:
        raise UnsupportedFormatError(
            "no supported IBKR transaction tables were found in the text-based PDF"
        )
    duplicate_counts = Counter(_duplicate_key(item) for item in transactions)
    for item in transactions:
        item.possible_duplicate = duplicate_counts[_duplicate_key(item)] > 1
    return ParseResult(transactions, issues)
