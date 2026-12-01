import argparse
import sys
from pathlib import Path

from .exporter import export_transactions
from .models import Transaction
from .parser import ParseIssue, UnsupportedFormatError, parse_file


def _preview(transactions: list[Transaction], issues: list[ParseIssue]) -> None:
    print(f"Valid transactions: {len(transactions)}")
    print(f"Rows needing review: {len(issues)}")
    duplicates = sum(transaction.possible_duplicate for transaction in transactions)
    print(f"Possible duplicate rows (retained): {duplicates}")
    print("\nPreview:")
    for item in transactions[:10]:
        quantity = "" if item.quantity is None else f" {item.quantity}"
        amount = "" if item.trade_amount is None else f" {item.trade_amount} {item.currency}"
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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="financial-csv-parser",
        description="Preview and export transactions from an IBKR Activity Statement CSV.",
    )
    parser.add_argument("input", type=Path, help="path to the IBKR Activity Statement CSV")
    parser.add_argument(
        "--output-dir", type=Path, default=Path("exported-transactions"), help="export directory"
    )
    parser.add_argument(
        "--yes", action="store_true", help="export without an interactive confirmation"
    )
    parser.add_argument(
        "--overwrite", action="store_true", help="replace existing CSV files in the output directory"
    )
    args = parser.parse_args(argv)

    try:
        result = parse_file(args.input)
        _preview(result.transactions, result.issues)
        if not result.transactions:
            print("No valid transactions to export.", file=sys.stderr)
            return 1
        if not args.yes:
            try:
                answer = input("\nExport these transactions? [y/N] ").strip().lower()
            except EOFError:
                answer = ""
            if answer not in {"y", "yes"}:
                print("Export cancelled.")
                return 0
        files = export_transactions(
            result.transactions, args.output_dir, overwrite=args.overwrite
        )
        print(f"\nExported {len(result.transactions)} transactions to {args.output_dir}:")
        for path in files:
            print(f"  {path}")
        return 0
    except (OSError, ValueError, UnsupportedFormatError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
