"""Command-line entry point for parsing and exporting activity statements."""

import argparse
from collections import Counter, defaultdict
import sys
from pathlib import Path
from typing import Optional

from .exporter import (
    export_transactions,
    flag_existing_duplicates,
    inspect_fb_migration,
    migrate_fb_report,
)
from .models import Transaction
from .parser import ParseIssue, UnsupportedFormatError, parse_file


SUPPORTED_INPUT_SUFFIXES = {".csv", ".pdf"}


def _input_files(inputs: list[Path]) -> list[Path]:
    """Expand folders recursively and preserve each explicitly supplied file."""

    discovered: list[Path] = []
    for path in inputs:
        if path.is_dir():
            discovered.extend(
                sorted(
                    (
                        item
                        for item in path.rglob("*")
                        if item.is_file()
                        and item.suffix.casefold() in SUPPORTED_INPUT_SUFFIXES
                    ),
                    key=lambda item: str(item).casefold(),
                )
            )
        else:
            discovered.append(path)
    unique_paths: list[Path] = []
    seen: set[Path] = set()
    for path in discovered:
        resolved = path.resolve()
        if resolved not in seen:
            seen.add(resolved)
            unique_paths.append(path)
    return unique_paths


def _batch_duplicate_key(transaction: Transaction) -> tuple[object, ...]:
    """Return normalized fields used to flag duplicate candidates across files."""

    return (
        transaction.date,
        transaction.type,
        transaction.broker,
        transaction.account_id,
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


def _batch_overlap_key(transaction: Transaction) -> tuple[object, ...]:
    """Return fields for spotting possible CSV/PDF overlaps with different descriptions."""

    return _batch_duplicate_key(transaction)[:-1]


def _flag_batch_duplicates(transactions: list[Transaction]) -> None:
    """Flag exact duplicates and possible cross-format overlaps in a batch."""

    duplicate_counts = Counter(_batch_duplicate_key(item) for item in transactions)
    formats_by_overlap: dict[tuple[object, ...], set[str]] = defaultdict(set)
    for item in transactions:
        if item.source_format:
            formats_by_overlap[_batch_overlap_key(item)].add(item.source_format)
    for item in transactions:
        item.possible_duplicate = item.possible_duplicate or (
            duplicate_counts[_batch_duplicate_key(item)] > 1
            or (
                len(formats_by_overlap[_batch_overlap_key(item)]) > 1
                and bool(item.source_format)
            )
        )


def _preview(
    transactions: list[Transaction],
    issues: list[ParseIssue],
    confirmed_duplicates: int = 0,
) -> None:
    """Print a concise validation preview of parsed records."""

    print(f"Valid transactions: {len(transactions)}")
    print(f"Rows needing review: {len(issues)}")
    duplicates = sum(transaction.possible_duplicate for transaction in transactions)
    print(f"Rows flagged as possible duplicates: {duplicates}")
    print(f"Confirmed duplicates already in output: {confirmed_duplicates}")
    print("\nPreview:")
    for item in transactions[:10]:
        quantity = "" if item.quantity is None else f" {item.quantity}"
        amount = "" if item.trade_amount is None else f" {item.trade_amount} {item.currency}"
        if item.trade_amount_calculated:
            amount += " (calculated estimate)"
        if item.fees_calculated:
            amount += f" fee {item.fees} {item.fee_currency} (estimated commission)"
        print(
            f"  {item.date or '(no date)'}  {item.type}{quantity}  "
            f"{item.symbol or '(account)'}{amount}  [{item.source_reference}]"
        )
    if len(transactions) > 10:
        print(f"  ... and {len(transactions) - 10} more")
    if issues:
        print("\nValidation details:")
        for issue in issues:
            print(f"  {issue.source_reference} ({issue.section}): {issue.message}")


def main(argv: Optional[list[str]] = None) -> int:
    """Parse a statement, preview its records, and optionally export them."""

    parser = argparse.ArgumentParser(
        prog="financial-csv-parser",
        description=(
            "Preview and export transactions from one or more Interactive Brokers CSV, "
            "Interactive Brokers PDF, Questrade CSV, text-based Questrade PDF, "
            "or BMO CSV statements."
        ),
    )
    parser.add_argument(
        "input",
        type=Path,
        nargs="+",
        help="one or more supported CSV/PDF paths or folders to scan recursively",
    )
    parser.add_argument(
        "--output-dir", type=Path, default=Path("data"), help="export directory (default: data)"
    )
    parser.add_argument(
        "--yes", action="store_true", help="export without an interactive confirmation"
    )
    parser.add_argument(
        "--overwrite",
        action="store_true",
        help="replace existing CSV files instead of appending to them",
    )
    parser.add_argument(
        "--migrate-fb", action="store_true",
        help="review and migrate one existing FB.csv into its META.csv",
    )
    args = parser.parse_args(argv)

    try:
        if args.migrate_fb:
            if len(args.input) != 1 or args.overwrite:
                raise ValueError("--migrate-fb requires exactly one FB.csv and cannot use --overwrite")
            source = args.input[0]
            destination, backup, records = inspect_fb_migration(source)
            print(f"Migration: {source} -> {destination}")
            print(f"Backup: {backup}; resulting transactions: {len(records)}")
            for record in records:
                duplicate = " (possible duplicate)" if record["possible_duplicate"] == "true" else ""
                print(
                    f"  {record['date']} {record['symbol']} {record['type']} "
                    f"[{record['source_reference']}]{duplicate}"
                )
            try:
                answer = input("Migrate this report? [y/N] ").strip().lower()
            except EOFError:
                answer = ""
            if answer not in {"y", "yes"}:
                print("Migration cancelled.")
                return 0
            destination, backup = migrate_fb_report(source, expected_records=records)
            print(f"Migrated to {destination}; original backed up at {backup}")
            return 0
        input_files = _input_files(args.input)
        if not input_files:
            raise ValueError("no CSV or PDF files were found in the supplied folders")
        transactions: list[Transaction] = []
        issues: list[ParseIssue] = []
        failures: list[tuple[Path, str]] = []
        for input_file in input_files:
            try:
                result = parse_file(input_file)
            except (OSError, ValueError) as error:
                failures.append((input_file, str(error)))
                continue
            transactions.extend(result.transactions)
            issues.extend(result.issues)
            print(
                f"{input_file}: {len(result.transactions)} transaction(s), "
                f"{len(result.issues)} row(s) needing review"
            )
        if failures:
            print("\nFiles that could not be parsed:", file=sys.stderr)
            for input_file, message in failures:
                print(f"  {input_file}: {message}", file=sys.stderr)
        if not transactions:
            print("No valid transactions to export.", file=sys.stderr)
            return 1 if not failures else 2
        _flag_batch_duplicates(transactions)
        confirmed_duplicates = flag_existing_duplicates(transactions, args.output_dir)
        _preview(transactions, issues, confirmed_duplicates)
        if failures:
            question = (
                f"\n{len(failures)} file(s) failed. Export transactions from the "
                "successfully parsed files? [y/N] "
            )
            try:
                answer = input(question).strip().lower()
            except EOFError:
                answer = ""
            if answer not in {"y", "yes"}:
                print("Export cancelled.")
                return 0
        elif not args.yes:
            try:
                answer = input("\nExport these transactions? [y/N] ").strip().lower()
            except EOFError:
                answer = ""
            if answer not in {"y", "yes"}:
                print("Export cancelled.")
                return 0
        files = export_transactions(
            transactions, args.output_dir, overwrite=args.overwrite
        )
        print(f"\nUpdated {len(files)} CSV file(s) in {args.output_dir}:")
        for path in files:
            print(f"  {path}")
        return 0
    except (OSError, ValueError, UnsupportedFormatError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
