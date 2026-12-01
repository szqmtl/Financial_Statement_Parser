import csv
import re
from collections import defaultdict
from decimal import Decimal
from pathlib import Path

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
    "symbol",
    "description",
    "source_reference",
    "is_drip",
    "possible_duplicate",
    "summary_label",
    "original_values",
]


def _decimal_text(value: Decimal | None) -> str:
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
        "symbol": transaction.symbol,
        "description": transaction.description,
        "source_reference": transaction.source_reference,
        "is_drip": str(transaction.is_drip).lower(),
        "possible_duplicate": str(transaction.possible_duplicate).lower(),
        "summary_label": "",
        "original_values": original_values_json(transaction),
    }


def _summary(
    label: str, currency: str, *, amount: Decimal | None = None, fees: Decimal | None = None
) -> dict[str, str]:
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
        "symbol": "",
        "description": f"Summary: {label}",
        "source_reference": "",
        "is_drip": "",
        "possible_duplicate": "",
        "summary_label": label,
        "original_values": "",
    }


def _summary_rows(transactions: list[Transaction]) -> list[dict[str, str]]:
    rows: list[dict[str, str]] = []
    trade_totals: dict[tuple[str, str], Decimal] = defaultdict(Decimal)
    dividend_totals: dict[str, Decimal] = defaultdict(Decimal)
    fee_totals: dict[str, Decimal] = defaultdict(Decimal)

    for transaction in transactions:
        if transaction.type in {"buy", "sell"} and not transaction.is_drip:
            if transaction.trade_amount is not None:
                trade_totals[(transaction.type, transaction.currency)] += transaction.trade_amount
        if transaction.type == "dividend" and transaction.trade_amount is not None:
            dividend_totals[transaction.currency] += transaction.trade_amount
        if transaction.fees is not None and transaction.fee_currency:
            fee_totals[transaction.fee_currency] += transaction.fees

    for (transaction_type, currency), amount in sorted(trade_totals.items()):
        label = f"{transaction_type.title()} activity (excludes DRIP)"
        rows.append(_summary(label, currency, amount=amount))
    for currency, amount in sorted(dividend_totals.items()):
        rows.append(_summary("Dividends", currency, amount=amount))
    for currency, fees in sorted(fee_totals.items()):
        rows.append(_summary("Fees", currency, fees=fees))
    return rows


def _filename(symbol: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]", "_", symbol) or "unknown"


def export_transactions(
    transactions: list[Transaction], output_dir: str | Path, *, overwrite: bool = False
) -> list[Path]:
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
    existing = [path for path in destinations if path.exists()]
    if existing and not overwrite:
        paths = ", ".join(str(path) for path in existing)
        raise FileExistsError(f"output file(s) already exist: {paths}; use --overwrite to replace")

    output.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    for destination, group in destinations.items():
        with destination.open("w", encoding="utf-8", newline="") as output_file:
            writer = csv.DictWriter(output_file, fieldnames=CSV_FIELDS)
            writer.writeheader()
            writer.writerows(_record(transaction) for transaction in group)
            writer.writerows(_summary_rows(group))
        written.append(destination)
    return written
