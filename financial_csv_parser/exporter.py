"""CSV export, merging, and summary helpers for normalized transactions."""

import csv
import os
import re
import tempfile
from collections import defaultdict
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Optional, Union

from .models import Transaction
from .parser import original_values_json

CSV_FIELDS = [
    "record_kind",
    "date",
    "type",
    "quantity",
    "price",
    "trade_amount",
    "currency",
    "fees",
    "fee_currency",
    "taxes",
    "tax_currency",
    "symbol",
    "description",
    "source_reference",
    "is_drip",
    "possible_duplicate",
    "summary_label",
    "original_values",
]


def _decimal_text(value: Optional[Decimal]) -> str:
    """Format an optional decimal for CSV output."""

    return "" if value is None else format(value, "f")


def _record(transaction: Transaction) -> dict[str, str]:
    return {
        "record_kind": "transaction",
        "date": transaction.date,
        "type": transaction.type,
        "quantity": _decimal_text(transaction.quantity),
        "price": _decimal_text(transaction.price),
        "trade_amount": _decimal_text(transaction.trade_amount),
        "currency": transaction.currency,
        "fees": _decimal_text(transaction.fees),
        "fee_currency": transaction.fee_currency,
        "taxes": _decimal_text(transaction.taxes),
        "tax_currency": transaction.tax_currency,
        "symbol": transaction.symbol,
        "description": transaction.description,
        "source_reference": transaction.source_reference,
        "is_drip": str(transaction.is_drip).lower(),
        "possible_duplicate": str(transaction.possible_duplicate).lower(),
        "summary_label": "",
        "original_values": original_values_json(transaction),
    }


def _summary(
    label: str,
    currency: str,
    *,
    amount: Optional[Decimal] = None,
    fees: Optional[Decimal] = None,
    taxes: Optional[Decimal] = None,
) -> dict[str, str]:
    """Build an aggregate summary row."""

    return {
        "record_kind": "summary",
        "date": "",
        "type": "summary",
        "quantity": "",
        "price": "",
        "trade_amount": _decimal_text(amount),
        "currency": currency,
        "fees": _decimal_text(fees),
        "fee_currency": currency if fees is not None else "",
        "taxes": _decimal_text(taxes),
        "tax_currency": currency if taxes is not None else "",
        "symbol": "",
        "description": f"Summary: {label}",
        "source_reference": "",
        "is_drip": "",
        "possible_duplicate": "",
        "summary_label": label,
        "original_values": "",
    }


def _summary_record_rows(records: list[dict[str, str]]) -> list[dict[str, str]]:
    rows: list[dict[str, str]] = []
    trade_totals: dict[tuple[str, str], Decimal] = defaultdict(Decimal)
    dividend_totals: dict[str, Decimal] = defaultdict(Decimal)
    fee_totals: dict[str, Decimal] = defaultdict(Decimal)
    tax_totals: dict[tuple[str, str], Decimal] = defaultdict(Decimal)

    for record in records:
        trade_amount = _record_decimal(record, "trade_amount")
        fees = _record_decimal(record, "fees")
        taxes = _record_decimal(record, "taxes")
        if taxes is None and record["type"] == "withholding_tax":
            taxes = trade_amount
        if record["type"] == "withholding_tax" and taxes is not None:
            tax_year = record["date"][:4] if record["date"] else ""
            if tax_year:
                tax_currency = record["tax_currency"] or record["currency"]
                tax_totals[(tax_year, tax_currency)] += taxes
        if record["type"] in {"buy", "sell"} and record["is_drip"] != "true":
            if trade_amount is not None:
                trade_totals[(record["type"], record["currency"])] += trade_amount
        if record["type"] == "dividend" and trade_amount is not None:
            dividend_totals[record["currency"]] += trade_amount
        if fees is not None and record["fee_currency"]:
            fee_totals[record["fee_currency"]] += fees

    for (transaction_type, currency), amount in sorted(trade_totals.items()):
        label = f"{transaction_type.title()} activity (excludes DRIP)"
        rows.append(_summary(label, currency, amount=amount))
    for currency, amount in sorted(dividend_totals.items()):
        rows.append(_summary("Dividends", currency, amount=amount))
    for currency, fees in sorted(fee_totals.items()):
        rows.append(_summary("Fees", currency, fees=fees))
    for (tax_year, currency), taxes in sorted(tax_totals.items()):
        rows.append(_summary("Reported taxes ({})".format(tax_year), currency, taxes=taxes))
    return rows


def _filename(symbol: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]", "_", symbol) or "unknown"


def _record_decimal(record: dict[str, str], field: str) -> Optional[Decimal]:
    """Read and validate an optional decimal output field."""

    value = record[field]
    if not value:
        return None
    try:
        parsed = Decimal(value)
    except InvalidOperation as error:
        raise ValueError(f"invalid numeric value for {field!r} in output record") from error
    if not parsed.is_finite():
        raise ValueError(f"invalid numeric value for {field!r} in output record")
    return parsed


def _duplicate_key(record: dict[str, str]) -> tuple[object, ...]:
    return (
        record["date"],
        record["type"],
        record["symbol"],
        _record_decimal(record, "quantity"),
        _record_decimal(record, "price"),
        _record_decimal(record, "trade_amount"),
        record["currency"],
        _record_decimal(record, "fees"),
        record["fee_currency"],
        _record_decimal(record, "taxes"),
        record["tax_currency"],
        record["description"],
    )


def _existing_transactions(path: Path) -> list[dict[str, str]]:
    with path.open("r", encoding="utf-8", newline="") as input_file:
        reader = csv.DictReader(input_file)
        legacy_fields = [field for field in CSV_FIELDS if field not in {"taxes", "tax_currency"}]
        if reader.fieldnames not in (CSV_FIELDS, legacy_fields):
            raise ValueError(f"existing output file has an unexpected format: {path}")
        records: list[dict[str, str]] = []
        for row in reader:
            if (
                None in row
                or any(value is None for value in row.values())
                or row.get("record_kind") not in {"transaction", "summary"}
            ):
                raise ValueError(f"existing output file has an invalid row: {path}")
            if row["record_kind"] == "transaction":
                records.append({field: row.get(field, "") or "" for field in CSV_FIELDS})
        return records


def _merge_transactions(
    existing: list[dict[str, str]], incoming: list[Transaction]
) -> list[dict[str, str]]:
    records: list[dict[str, str]] = []
    seen: set[tuple[object, ...]] = set()
    for record in [*existing, *(_record(transaction) for transaction in incoming)]:
        key = _duplicate_key(record)
        if key in seen:
            continue
        seen.add(key)
        record["possible_duplicate"] = "false"
        records.append(record)
    return records


def _symbol_sort_key(record: dict[str, str]) -> tuple:
    """Return a stable chronological key for a stock transaction."""

    value = record["date"].strip()
    if not value:
        return (datetime.max, 2)
    try:
        if "T" in value:
            parsed = datetime.fromisoformat(value)
            return (parsed, 1)
        if "," in value:
            parsed = datetime.strptime(value, "%Y-%m-%d, %H:%M:%S")
            return (parsed, 1)
        parsed = datetime.strptime(value, "%Y-%m-%d")
        return (parsed, 0)
    except ValueError:
        return (datetime.max, 2)


def export_transactions(
    transactions: list[Transaction],
    output_dir: Union[str, Path],
    *,
    overwrite: bool = False,
) -> list[Path]:
    """Merge transactions by symbol, write CSV files, and return destinations."""

    output = Path(output_dir)
    groups: dict[str, list[Transaction]] = defaultdict(list)
    for transaction in transactions:
        groups[transaction.symbol].append(transaction)

    file_groups = {
        (_filename(symbol) if symbol else "account_level"): group
        for symbol, group in groups.items()
    }
    if len(file_groups) != len(groups):
        raise ValueError("different symbols map to the same output filename")
    destinations = {output / f"{name}.csv": group for name, group in file_groups.items()}
    if len(destinations) != len(file_groups):
        raise ValueError("output filenames collide")

    output.mkdir(parents=True, exist_ok=True)
    merged_groups = {
        destination: _merge_transactions(
            [] if overwrite or not destination.exists() else _existing_transactions(destination),
            group,
        )
        for destination, group in destinations.items()
    }

    written: list[Path] = []
    for destination, records in merged_groups.items():
        if destination.name != "account_level.csv":
            records.sort(key=_symbol_sort_key)
        temporary_path: Optional[Path] = None
        try:
            with tempfile.NamedTemporaryFile(
                "w",
                encoding="utf-8",
                newline="",
                dir=output,
                prefix=f".{destination.name}.",
                suffix=".tmp",
                delete=False,
            ) as output_file:
                temporary_path = Path(output_file.name)
                writer = csv.DictWriter(output_file, fieldnames=CSV_FIELDS)
                writer.writeheader()
                writer.writerows(records)
                writer.writerows(_summary_record_rows(records))
            os.replace(temporary_path, destination)
        finally:
            if temporary_path is not None:
                temporary_path.unlink(missing_ok=True)
        written.append(destination)
    return written
