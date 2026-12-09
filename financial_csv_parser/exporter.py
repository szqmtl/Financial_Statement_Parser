"""CSV export, merging, and summary helpers for normalized transactions."""

import csv
import hashlib
import json
import os
import re
import tempfile
from collections import defaultdict
from datetime import datetime
from decimal import Decimal, InvalidOperation, localcontext
from pathlib import Path
from typing import Optional, Union

from .models import Transaction
from .parser import original_values_json
from .symbols import report_symbol

CSV_FIELDS = [
    "record_kind",
    "date",
    "type",
    "broker",
    "account_id",
    "source_document_id",
    "source_format",
    "quantity",
    "price",
    "trade_amount",
    "trade_amount_calculated",
    "currency",
    "fees",
    "fees_calculated",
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
        "broker": transaction.broker,
        "account_id": transaction.account_id,
        "source_document_id": transaction.source_document_id,
        "source_format": transaction.source_format,
        "quantity": _decimal_text(transaction.quantity),
        "price": _decimal_text(transaction.price),
        "trade_amount": _decimal_text(transaction.trade_amount),
        "trade_amount_calculated": str(transaction.trade_amount_calculated).lower(),
        "currency": transaction.currency,
        "fees": _decimal_text(transaction.fees),
        "fees_calculated": str(transaction.fees_calculated).lower(),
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
        "broker": "",
        "account_id": "",
        "source_document_id": "",
        "source_format": "",
        "quantity": "",
        "price": "",
        "trade_amount": _decimal_text(amount),
        "trade_amount_calculated": "",
        "currency": currency,
        "fees": _decimal_text(fees),
        "fees_calculated": "",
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


def _exact_sum(left: Decimal, right: Decimal) -> Decimal:
    """Add finite decimals without rounding under the default context."""

    with localcontext() as context:
        exponent = min(left.as_tuple().exponent, right.as_tuple().exponent)
        context.prec = max(left.adjusted(), right.adjusted()) - exponent + 2
        return left + right


def _summary_record_rows(records: list[dict[str, str]]) -> list[dict[str, str]]:
    """Summarize transaction components, keeping reinvestments visible separately."""

    rows: list[dict[str, str]] = []
    trade_totals: dict[tuple[str, str, bool], Decimal] = defaultdict(Decimal)
    drip_totals: dict[tuple[str, str, bool, bool], Decimal] = defaultdict(Decimal)
    dividend_totals: dict[str, Decimal] = defaultdict(Decimal)
    interest_totals: dict[str, Decimal] = defaultdict(Decimal)
    fee_totals: dict[tuple[str, bool], Decimal] = defaultdict(Decimal)
    incomplete_bmo_fees: set[str] = set()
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
                key = (record["type"], record["currency"], record["trade_amount_calculated"] == "true")
                trade_totals[key] = _exact_sum(trade_totals[key], trade_amount)
        elif record["type"] in {"buy", "sell"} and trade_amount is not None:
            key = (
                record["type"], record["currency"],
                record["trade_amount_calculated"] == "true",
                record["source_format"] == "questrade_activity_csv",
            )
            drip_totals[key] = _exact_sum(drip_totals[key], trade_amount)
        if record["type"] == "dividend" and trade_amount is not None:
            dividend_totals[record["currency"]] += trade_amount
        if record["type"] == "interest" and trade_amount is not None:
            currency = record["currency"]
            interest_totals[currency] = _exact_sum(interest_totals[currency], trade_amount)
        if fees is not None and record["fee_currency"]:
            fee_key = (record["fee_currency"], record["fees_calculated"] == "true")
            fee_totals[fee_key] = _exact_sum(fee_totals[fee_key], fees)
        elif record["source_format"] == "bmo_transaction_csv" and record["type"] in {"buy", "sell"}:
            incomplete_bmo_fees.add(record["currency"])

    for (transaction_type, currency, calculated), amount in sorted(trade_totals.items()):
        origin = "calculated estimate" if calculated else "reported"
        label = f"{transaction_type.title()} activity ({origin}, excludes DRIP)"
        rows.append(_summary(label, currency, amount=amount))
    for (transaction_type, currency, calculated, net), amount in sorted(drip_totals.items()):
        origin = "calculated estimate" if calculated else "reported"
        detail = f"{origin} net, includes fees" if net else origin
        label = f"{transaction_type.title()} activity ({detail}, DRIP)"
        rows.append(_summary(label, currency, amount=amount))
    for currency, amount in sorted(dividend_totals.items()):
        rows.append(_summary("Dividends", currency, amount=amount))
    for currency, amount in sorted(interest_totals.items()):
        rows.append(_summary("Interest", currency, amount=amount))
    for (currency, calculated), fees in sorted(fee_totals.items()):
        label = "Estimated commissions" if calculated else "Fees"
        summary = _summary(label, currency, fees=fees)
        if calculated and currency in incomplete_bmo_fees:
            summary["description"] += "; incomplete: some BMO trade commissions are unknown"
        rows.append(summary)
    for (tax_year, currency), taxes in sorted(tax_totals.items()):
        rows.append(_summary("Reported taxes ({})".format(tax_year), currency, taxes=taxes))
    return rows


def _net_cash_flow_rows(records: list[dict[str, str]]) -> list[dict[str, str]]:
    """Summarize known symbol cash flows and identify uncertain components."""

    totals: dict[str, Decimal] = {}
    flags: dict[str, set[str]] = defaultdict(set)
    global_flags: set[str] = set()

    def mark(currency: str, reason: str) -> None:
        """Associate a limitation with its currency, or all currencies if unknown."""

        if currency:
            flags[currency].add(reason)
        else:
            global_flags.add(reason)

    def add(amount: Optional[Decimal], currency: str, estimated: bool = False) -> None:
        """Accumulate one component without assuming missing values are zero."""

        if amount is None:
            mark(currency, "missing amount")
            return
        if not currency:
            mark("", "unknown currency")
            if estimated:
                mark("", "estimated")
            return
        totals[currency] = _exact_sum(totals.get(currency, Decimal(0)), amount)
        if estimated:
            mark(currency, "estimated")

    for record in records:
        kind = record["type"]
        excluded_drip_purchase = kind == "buy" and record["is_drip"] == "true"
        currency = record["currency"]
        fee_currency = record["fee_currency"]
        tax_currency = record["tax_currency"]
        amount = _record_decimal(record, "trade_amount")
        fees = _record_decimal(record, "fees")
        taxes = _record_decimal(record, "taxes")
        involved = {value for value in (currency, fee_currency, tax_currency) if value}
        if record["possible_duplicate"] == "true":
            for value in involved or {""}:
                mark(value, "possible duplicates")

        net_reinvestment = False
        if kind in {"buy", "sell"} and not excluded_drip_purchase and record["source_format"] == "questrade_activity_csv":
            try:
                original = json.loads(record["original_values"])
                fields = dict(zip(original["headers"], original["values"]))
                net_reinvestment = fields.get("Activity Type") == "Dividend reinvestment" and fields.get("Action") == "REI"
                if record["is_drip"] == "true" and not net_reinvestment:
                    mark(currency, "ambiguous reinvestment")
                    continue
            except (ValueError, KeyError, TypeError, AttributeError):
                if record["is_drip"] == "true":
                    mark(currency, "ambiguous reinvestment")
                    continue
        if kind in {"buy", "sell", "dividend", "interest"}:
            if not excluded_drip_purchase:
                add(amount, currency, record["trade_amount_calculated"] == "true")
        elif kind in {"fee", "fee_adjustment"}:
            add(fees, fee_currency, record["fees_calculated"] == "true")
        elif kind == "withholding_tax":
            if taxes is None:
                add(amount, currency)
            else:
                add(taxes, tax_currency or currency)
        else:
            for value in involved or {""}:
                mark(value, "unclassified activity")
            continue

        if kind not in {"fee", "fee_adjustment"} and not net_reinvestment:
            if fees is not None:
                add(fees, fee_currency, record["fees_calculated"] == "true")
            elif kind in {"buy", "sell"}:
                mark(fee_currency or currency, "missing trade fee")
        if taxes is not None and kind != "withholding_tax":
            add(taxes, tax_currency, False)

    currencies = sorted(set(totals) | set(flags))
    if not currencies and global_flags:
        currencies = [""]
    rows = []
    for currency in currencies:
        limitations = flags[currency] | global_flags
        labels = set()
        if limitations - {"estimated", "possible duplicates"}:
            labels.add("incomplete")
        if "estimated" in limitations:
            labels.add("estimated")
        if "possible duplicates" in limitations:
            labels.add("possible duplicates")
        label = "Net cash flow"
        if labels:
            label += " (" + ", ".join(sorted(labels)) + ")"
        row = _summary(label, currency, amount=totals.get(currency))
        row["description"] = (
            "Imported-record cash flow excluding DRIP purchase amounts; "
            "not profit or loss or actual cash flow and excludes holdings value."
        )
        if limitations:
            row["description"] += " Review: " + ", ".join(sorted(limitations)) + "."
        rows.append(row)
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
        record["broker"],
        record["account_id"],
        record["is_drip"],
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


def _cross_format_key(record: dict[str, str]) -> tuple[object, ...]:
    """Match likely CSV/PDF overlaps without using source-specific descriptions."""

    return tuple(
        value
        for key, value in zip(
            (
                "date",
                "type",
                "broker",
                "account_id",
                "is_drip",
                "symbol",
                "quantity",
                "price",
                "trade_amount",
                "currency",
                "fees",
                "fee_currency",
                "taxes",
                "tax_currency",
            ),
            _duplicate_key(record),
        )
    )


def _existing_transactions(path: Path) -> list[dict[str, str]]:
    with path.open("r", encoding="utf-8", newline="") as input_file:
        reader = csv.DictReader(input_file)
        legacy_schemas = {
            tuple(CSV_FIELDS),
            tuple(field for field in CSV_FIELDS if field != "source_format"),
            tuple(
                field
                for field in CSV_FIELDS
                if field not in {"broker", "account_id", "source_document_id"}
            ),
            tuple(
                field
                for field in CSV_FIELDS
                if field
                not in {
                    "broker",
                    "account_id",
                    "source_document_id",
                    "source_format",
                }
            ),
            tuple(
                field
                for field in CSV_FIELDS
                if field
                not in {
                    "broker",
                    "account_id",
                    "source_document_id",
                    "source_format",
                    "taxes",
                    "tax_currency",
                }
            ),
            tuple(
                field
                for field in CSV_FIELDS
                if field
                not in {
                    "broker",
                    "account_id",
                    "source_document_id",
                    "taxes",
                    "tax_currency",
                }
            ),
        }
        legacy_schemas |= {
            tuple(field for field in schema if field != "trade_amount_calculated")
            for schema in legacy_schemas
        }
        legacy_schemas |= {
            tuple(field for field in schema if field != "fees_calculated")
            for schema in legacy_schemas
        }
        if tuple(reader.fieldnames or ()) not in legacy_schemas:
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
                if row.get("trade_amount_calculated", "") not in {"", "true", "false"}:
                    raise ValueError(f"existing output file has an invalid calculated-amount flag: {path}")
                if row.get("fees_calculated", "") not in {"", "true", "false"}:
                    raise ValueError(f"existing output file has an invalid calculated-fee flag: {path}")
                records.append({field: row.get(field, "") or "" for field in CSV_FIELDS})
        return records


def _estimated_source_upgrade(existing: dict[str, str], incoming: dict[str, str]) -> bool:
    """Match estimate updates only for the identical known source row."""

    identity = ("broker", "account_id", "source_document_id", "source_reference")
    if (
        not all(incoming[field] for field in identity)
        or any(existing[field] != incoming[field] for field in identity)
    ):
        return False
    upgraded = dict(existing)
    changed = False
    if not existing["trade_amount"] and incoming["trade_amount_calculated"] == "true":
        upgraded["trade_amount"] = incoming["trade_amount"]
        changed = True
    if not existing["fees"] and incoming["fees_calculated"] == "true":
        upgraded["fees"] = incoming["fees"]
        upgraded["fee_currency"] = incoming["fee_currency"]
        changed = True
    elif (
        existing["source_format"] == incoming["source_format"] == "bmo_transaction_csv"
        and existing["original_values"] == incoming["original_values"]
        and existing["fees_calculated"] == "true"
        and not incoming["fees"]
    ):
        upgraded["fees"] = ""
        upgraded["fee_currency"] = ""
        changed = True
    return changed and _duplicate_key(upgraded) == _duplicate_key(incoming)


def _overlapping_ibkr_match(
    record: dict[str, str], records: list[dict[str, str]], claimed: set[int]
) -> bool:
    """Claim an earlier unclaimed IBKR row that is the same row in an overlapping statement."""

    if (
        record["source_format"] != "ibkr_activity_csv"
        or not record["broker"]
        or not record["account_id"]
        or not record["source_document_id"]
        or not record["original_values"]
    ):
        return False
    key = _duplicate_key(record)
    for old in records:
        if (
            id(old) not in claimed
            and old["source_format"] == record["source_format"]
            and old["source_document_id"]
            and old["source_document_id"] != record["source_document_id"]
            and old["original_values"] == record["original_values"]
            and _duplicate_key(old) == key
        ):
            claimed.add(id(old))
            return True
    return False


def _merge_transactions(
    existing: list[dict[str, str]], incoming: list[Transaction]
) -> list[dict[str, str]]:
    records: list[dict[str, str]] = []
    seen_sources: set[tuple[object, ...]] = set()
    claimed: set[int] = set()
    for record in [*existing, *(_record(transaction) for transaction in incoming)]:
        upgraded = (
            next((old for old in records if _estimated_source_upgrade(old, record)), None)
            if record["trade_amount_calculated"] == "true" or record["fees_calculated"] == "true"
            or record["source_format"] == "bmo_transaction_csv"
            else None
        )
        if upgraded is not None:
            if not upgraded["trade_amount"] and record["trade_amount_calculated"] == "true":
                upgraded["trade_amount"] = record["trade_amount"]
                upgraded["trade_amount_calculated"] = "true"
            if not upgraded["fees"] and record["fees_calculated"] == "true":
                upgraded["fees"] = record["fees"]
                upgraded["fee_currency"] = record["fee_currency"]
                upgraded["fees_calculated"] = "true"
            elif upgraded["fees_calculated"] == "true" and not record["fees"]:
                upgraded["fees"] = ""
                upgraded["fee_currency"] = ""
                upgraded["fees_calculated"] = "false"
            seen_sources.add((*_duplicate_key(upgraded), upgraded["source_document_id"], upgraded["source_reference"]))
            continue
        key = _duplicate_key(record)
        overlap_source = (*key, record["source_document_id"], record["source_reference"])
        if overlap_source in seen_sources:
            continue
        if _overlapping_ibkr_match(record, records, claimed):
            seen_sources.add(overlap_source)
            continue
        if (
            record["broker"]
            and record["account_id"]
            and record["source_document_id"]
            and record["source_reference"]
        ):
            source_key = (
                *key,
                record["source_document_id"],
                record["source_reference"],
            )
            if source_key in seen_sources:
                continue
            seen_sources.add(source_key)
        records.append(record)

    match_counts: dict[tuple[object, ...], int] = defaultdict(int)
    cross_format_counts: dict[tuple[object, ...], set[str]] = defaultdict(set)
    for record in records:
        if record["broker"] and record["account_id"]:
            match_counts[_duplicate_key(record)] += 1
            cross_format_counts[_cross_format_key(record)].add(record["source_format"])
    for record in records:
        if record["broker"] and record["account_id"]:
            record["possible_duplicate"] = str(
                match_counts[_duplicate_key(record)] > 1
                or (
                    len(cross_format_counts[_cross_format_key(record)]) > 1
                    and bool(record["source_format"])
                )
            ).lower()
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


def _record_identity(record: dict[str, str]) -> tuple[str, str]:
    return record["broker"], record["account_id"]


def _identity_namespace(broker: str, account_id: str, source_document_id: str) -> str:
    identity = (
        f"{broker}\0{account_id}"
        if broker and account_id
        else f"{broker}\0unknown\0{source_document_id}"
    )
    digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()[:12]
    broker_name = re.sub(r"[^A-Za-z0-9._-]", "_", broker) or "unknown"
    return f"{broker_name}-{digest}"


def flag_existing_duplicates(
    transactions: list[Transaction], output_dir: Union[str, Path]
) -> int:
    """Flag ambiguous duplicates against the matching flat and partitioned output files."""

    output = Path(output_dir)
    if not output.is_dir():
        return 0

    existing_by_path: dict[Path, list[dict[str, str]]] = {}
    confirmed_duplicates = 0
    for transaction in transactions:
        if not transaction.broker or not transaction.account_id:
            continue
        symbol = report_symbol(transaction)
        file_name = f"{_filename(symbol) if symbol else 'account_level'}.csv"
        namespace = _identity_namespace(transaction.broker, transaction.account_id, "")
        candidates = (output / namespace / file_name, output / file_name)
        incoming = _record(transaction)
        incoming_key = _duplicate_key(incoming)
        incoming_overlap_key = _cross_format_key(incoming)
        found_confirmed = False
        found_possible = False
        for path in candidates:
            if not path.is_file():
                continue
            if path not in existing_by_path:
                existing_by_path[path] = _existing_transactions(path)
            for record in existing_by_path[path]:
                if (record["broker"], record["account_id"]) != (
                    transaction.broker,
                    transaction.account_id,
                ):
                    continue
                if _duplicate_key(record) == incoming_key or _estimated_source_upgrade(record, incoming):
                    same_source = (
                        transaction.source_document_id
                        and transaction.source_reference
                        and record["source_document_id"] == transaction.source_document_id
                        and record["source_reference"] == transaction.source_reference
                    )
                    if same_source:
                        found_confirmed = True
                    else:
                        found_possible = True
                elif (
                    record["source_format"]
                    and transaction.source_format
                    and record["source_format"] != transaction.source_format
                    and _cross_format_key(record) == incoming_overlap_key
                ):
                    found_possible = True
        if found_confirmed:
            confirmed_duplicates += 1
        if found_possible:
            transaction.possible_duplicate = True
    return confirmed_duplicates


def _check_existing_identity(
    existing: list[dict[str, str]], incoming: list[Transaction], path: Path
) -> None:
    incoming_identity = {(transaction.broker, transaction.account_id) for transaction in incoming}
    existing_identity = {_record_identity(record) for record in existing}
    if (
        len(incoming_identity) != 1
        or len(existing_identity) != 1
        or any(not broker or not account for broker, account in incoming_identity)
        or any(not broker or not account for broker, account in existing_identity)
        or incoming_identity != existing_identity
    ):
        raise ValueError(
            f"cannot append to {path}: broker/account identity is unknown or differs; "
            "use a separate --output-dir or explicitly replace with --overwrite"
        )


def export_transactions(
    transactions: list[Transaction],
    output_dir: Union[str, Path],
    *,
    overwrite: bool = False,
) -> list[Path]:
    """Merge transactions by symbol, write CSV files, and return destinations."""

    output = Path(output_dir)
    groups: dict[tuple[str, str, str, str], list[Transaction]] = defaultdict(list)
    for transaction in transactions:
        source_scope = (
            transaction.source_document_id
            if not transaction.broker or not transaction.account_id
            else ""
        )
        groups[
            (
                transaction.broker,
                transaction.account_id,
                report_symbol(transaction),
                source_scope,
            )
        ].append(transaction)
    identities = {(broker, account) for broker, account, _, _ in groups}
    multiple_identities = len(identities) > 1

    destinations: dict[Path, list[Transaction]] = {}
    existing_by_destination: dict[Path, list[dict[str, str]]] = {}
    for (broker, account_id, symbol, _), group in groups.items():
        file_name = f"{_filename(symbol) if symbol else 'account_level'}.csv"
        namespace = _identity_namespace(broker, account_id, group[0].source_document_id)
        namespaced_path = output / namespace / file_name
        flat_path = output / file_name
        if symbol == "META":
            legacy_candidates = (output / namespace / "FB.csv", output / "FB.csv")
            for legacy in legacy_candidates:
                pending = legacy.with_name("FB.csv.migration-pending")
                if pending.exists():
                    raise ValueError(f"unfinished FB migration at {pending}; review and recover it first")
                if legacy.exists():
                    legacy_records = _existing_transactions(legacy)
                    if not legacy_records or any(
                        not r["broker"] or not r["account_id"] for r in legacy_records
                    ) or any((r["broker"], r["account_id"]) == (broker, account_id) for r in legacy_records):
                        raise ValueError(
                            f"legacy FB report {legacy} requires explicit migration before "
                            "writing META; use --migrate-fb or a fresh output directory"
                        )

        if namespaced_path.exists():
            destination = namespaced_path
            existing = [] if overwrite else _existing_transactions(destination)
        elif not broker or not account_id:
            destination = namespaced_path
            existing = (
                []
                if overwrite or not destination.exists()
                else _existing_transactions(destination)
            )
        elif flat_path.exists():
            flat_existing = _existing_transactions(flat_path)
            existing_identities = {_record_identity(record) for record in flat_existing}
            current_identity = (broker, account_id)
            if not overwrite and any(
                not old_broker or not old_account
                for old_broker, old_account in existing_identities
            ):
                raise ValueError(
                    f"cannot append to legacy output {flat_path}: broker/account identity "
                    "is unknown; preserve it and use a separate --output-dir"
                )
            if not existing_identities or existing_identities == {current_identity}:
                destination = flat_path
                existing = [] if overwrite else flat_existing
            else:
                destination = namespaced_path
                existing = (
                    []
                    if overwrite or not destination.exists()
                    else _existing_transactions(destination)
                )
        elif multiple_identities:
            destination = namespaced_path
            existing = (
                []
                if overwrite or not destination.exists()
                else _existing_transactions(destination)
            )
        else:
            destination = flat_path
            existing = []

        if destination in destinations:
            raise ValueError(f"output filename collision: {destination}")
        if existing:
            _check_existing_identity(existing, group, destination)
            if symbol == "META" and any(
                report_symbol(_transaction_from_record(record)) != "META"
                for record in existing
            ):
                raise ValueError(
                    f"META report {destination} contains unverified securities; "
                    "review it or use a fresh output directory"
                )
        destinations[destination] = group
        existing_by_destination[destination] = existing

    if len(destinations) != len(groups):
        raise ValueError("output filenames collide")

    output.mkdir(parents=True, exist_ok=True)
    merged_groups = {
        destination: _merge_transactions(existing_by_destination[destination], group)
        for destination, group in destinations.items()
    }

    written: list[Path] = []
    for destination, records in merged_groups.items():
        if destination.name != "account_level.csv":
            records.sort(key=_symbol_sort_key)
        temporary_path: Optional[Path] = None
        try:
            destination.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(
                "w",
                encoding="utf-8",
                newline="",
                dir=destination.parent,
                prefix=f".{destination.name}.",
                suffix=".tmp",
                delete=False,
            ) as output_file:
                temporary_path = Path(output_file.name)
                writer = csv.DictWriter(output_file, fieldnames=CSV_FIELDS)
                writer.writeheader()
                writer.writerows(records)
                writer.writerows(_summary_record_rows(records))
                if records and records[0]["symbol"]:
                    writer.writerows(_net_cash_flow_rows(records))
            os.replace(temporary_path, destination)
        finally:
            if temporary_path is not None:
                temporary_path.unlink(missing_ok=True)
        written.append(destination)
    return written


def _transaction_from_record(record: dict[str, str]) -> Transaction:
    """Reconstruct an exported transaction without losing its source evidence."""

    try:
        original = json.loads(record["original_values"])
    except (ValueError, TypeError) as error:
        raise ValueError("migration requires valid original values") from error
    if not isinstance(original, dict) or any(
        not isinstance(original.get(key, []), list)
        or any(not isinstance(value, str) for value in original.get(key, []))
        for key in ("headers", "values")
    ):
        raise ValueError("migration requires valid original values")
    return Transaction(
        date=record["date"], type=record["type"],
        quantity=_record_decimal(record, "quantity"), price=_record_decimal(record, "price"),
        trade_amount=_record_decimal(record, "trade_amount"), currency=record["currency"],
        fees=_record_decimal(record, "fees"), fee_currency=record["fee_currency"],
        taxes=_record_decimal(record, "taxes"), tax_currency=record["tax_currency"],
        broker=record["broker"], account_id=record["account_id"],
        source_document_id=record["source_document_id"], source_format=record["source_format"],
        symbol=record["symbol"], description=record["description"],
        source_reference=record["source_reference"], is_drip=record["is_drip"] == "true",
        possible_duplicate=record["possible_duplicate"] == "true", original_values=original,
        trade_amount_calculated=record["trade_amount_calculated"] == "true",
        fees_calculated=record["fees_calculated"] == "true",
    )


def inspect_fb_migration(path: Union[str, Path]) -> tuple[Path, Path, list[dict[str, str]]]:
    """Validate a legacy report and its destination before explicit migration."""

    source = Path(path)
    if source.name != "FB.csv" or not source.is_file():
        raise ValueError("migration requires an existing FB.csv")
    destination = source.with_name("META.csv")
    backup = source.with_name("FB.csv.backup")
    pending = source.with_name("FB.csv.migration-pending")
    if pending.exists():
        raise ValueError(f"unfinished FB migration at {pending}; review and recover it first")
    if backup.exists():
        raise ValueError(f"migration backup already exists: {backup}")
    legacy = _existing_transactions(source)
    if not legacy:
        raise ValueError("FB report contains no transactions to migrate")
    identity = _record_identity(legacy[0])
    if not all(identity):
        raise ValueError("FB migration requires a known broker and account")
    if any(_record_identity(record) != identity for record in legacy):
        raise ValueError("FB report contains mixed or unknown broker/account identities")
    if any(
        not record["source_document_id"] or not record["source_reference"]
        or record["symbol"] != "FB" or report_symbol(_transaction_from_record(record)) != "META"
        for record in legacy
    ):
        raise ValueError("FB report contains unverified securities or missing source evidence; review it manually")
    namespace = _identity_namespace(*identity, "")
    if source.parent.name == namespace:
        alternative = source.parent.parent / "META.csv"
    else:
        alternative = source.parent / namespace / "META.csv"
    if alternative.exists():
        raise ValueError(f"another META report exists at {alternative}; resolve it before migration")
    current = _existing_transactions(destination) if destination.exists() else []
    if current and (
        any(_record_identity(record) != identity for record in current)
        or any(report_symbol(_transaction_from_record(record)) != "META" for record in current)
    ):
        raise ValueError("META destination has a different account or unverified securities")
    merged = _merge_transactions(current, [_transaction_from_record(row) for row in legacy])
    merged.sort(key=_symbol_sort_key)
    return destination, backup, merged


def migrate_fb_report(
    path: Union[str, Path], *, expected_records: Optional[list[dict[str, str]]] = None
) -> tuple[Path, Path]:
    """Back up an explicitly approved FB report and rebuild its META destination."""

    source = Path(path)
    destination, backup, records = inspect_fb_migration(source)
    if expected_records is not None and records != expected_records:
        raise ValueError("migration reports changed after preview; review them again")
    temporary_path: Optional[Path] = None
    pending = source.with_name("FB.csv.migration-pending")
    try:
        with tempfile.NamedTemporaryFile(
            "w", encoding="utf-8", newline="", dir=source.parent,
            prefix=".META.csv.", suffix=".tmp", delete=False,
        ) as file:
            temporary_path = Path(file.name)
            writer = csv.DictWriter(file, fieldnames=CSV_FIELDS)
            writer.writeheader()
            writer.writerows(records)
            writer.writerows(_summary_record_rows(records))
            writer.writerows(_net_cash_flow_rows(records))
        with pending.open("x", encoding="utf-8") as marker:
            marker.write("FB migration in progress; inspect FB.csv.backup and META.csv before recovery.\n")
        try:
            os.link(source, backup)
            source.unlink()
            os.replace(temporary_path, destination)
        except OSError:
            if backup.exists() and not source.exists():
                os.link(backup, source)
            if source.exists():
                pending.unlink()
            raise
        pending.unlink()
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)
    return destination, backup
