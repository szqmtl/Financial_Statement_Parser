import csv
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

from financial_csv_parser.exporter import export_transactions
from financial_csv_parser.models import Transaction


class ExporterTests(unittest.TestCase):
    def test_exports_symbol_and_account_files_with_currency_summaries(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            transactions = [
                Transaction(
                    date="2024-01-01",
                    type="buy",
                    quantity=Decimal(2),
                    price=Decimal(5),
                    trade_amount=Decimal(-10),
                    currency="USD",
                    fees=Decimal(-1),
                    fee_currency="USD",
                    symbol="ABC",
                    source_reference="input.csv:2",
                ),
                Transaction(
                    date="2024-01-02",
                    type="buy",
                    quantity=Decimal(1),
                    price=Decimal(5),
                    trade_amount=Decimal(-5),
                    currency="USD",
                    fees=Decimal("-0.5"),
                    fee_currency="USD",
                    symbol="ABC",
                    is_drip=True,
                ),
                Transaction(
                    date="2024-01-03",
                    type="deposit",
                    trade_amount=Decimal(100),
                    currency="CAD",
                    description="Contribution",
                    source_reference="input.csv:4",
                ),
                Transaction(
                    date="2024-01-04",
                    type="dividend",
                    trade_amount=Decimal(2),
                    currency="USD",
                    symbol="ABC",
                ),
                Transaction(
                    date="2024-01-05",
                    type="buy",
                    quantity=Decimal(1),
                    price=Decimal(7),
                    trade_amount=Decimal(-7),
                    currency="CAD",
                    fees=Decimal("-0.3"),
                    fee_currency="USD",
                    symbol="ABC",
                ),
            ]
            paths = export_transactions(transactions, temp_dir)
            self.assertEqual({path.name for path in paths}, {"ABC.csv", "account_level.csv"})

            with (Path(temp_dir) / "ABC.csv").open(newline="", encoding="utf-8") as file:
                rows = list(csv.DictReader(file))
            summaries = {
                row["summary_label"]: row for row in rows if row["record_kind"] == "summary"
            }
            self.assertEqual(len([row for row in rows if row["record_kind"] == "transaction"]), 4)
            buys = [row for row in rows if row["summary_label"] == "Buy activity (excludes DRIP)"]
            self.assertEqual(
                {row["currency"]: row["trade_amount"] for row in buys},
                {"CAD": "-7", "USD": "-10"},
            )
            self.assertEqual(summaries["Dividends"]["trade_amount"], "2")
            self.assertEqual(summaries["Fees"]["fees"], "-1.8")

    def test_appends_unique_transactions_deduplicates_and_refreshes_summaries(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            initial = [
                Transaction(
                    date="2024-01-01",
                    type="buy",
                    quantity=Decimal(2),
                    price=Decimal(5),
                    trade_amount=Decimal(-10),
                    currency="USD",
                    fees=Decimal(-1),
                    fee_currency="USD",
                    symbol="ABC",
                    description="IBKR trade",
                    source_reference="first.csv:2",
                ),
                Transaction(
                    date="2024-01-02",
                    type="dividend",
                    trade_amount=Decimal(2),
                    currency="USD",
                    symbol="ABC",
                    description="Dividend",
                ),
            ]
            export_transactions(initial, temp_dir)
            additional = [
                Transaction(
                    date="2024-01-01",
                    type="buy",
                    quantity=Decimal("2.0"),
                    price=Decimal("5.00"),
                    trade_amount=Decimal("-10.0"),
                    currency="USD",
                    fees=Decimal("-1.00"),
                    fee_currency="USD",
                    symbol="ABC",
                    description="IBKR trade",
                    source_reference="second.csv:8",
                    possible_duplicate=True,
                ),
                Transaction(
                    date="2024-01-03",
                    type="sell",
                    quantity=Decimal(1),
                    price=Decimal(12),
                    trade_amount=Decimal(12),
                    currency="USD",
                    fees=Decimal("-0.25"),
                    fee_currency="USD",
                    symbol="ABC",
                    description="IBKR trade",
                ),
                Transaction(
                    date="2024-01-03",
                    type="sell",
                    quantity=Decimal(1),
                    price=Decimal(12),
                    trade_amount=Decimal(12),
                    currency="USD",
                    fees=Decimal("-0.25"),
                    fee_currency="USD",
                    symbol="ABC",
                    description="IBKR trade",
                    possible_duplicate=True,
                ),
            ]
            export_transactions(additional, temp_dir)

            with (Path(temp_dir) / "ABC.csv").open(newline="", encoding="utf-8") as file:
                rows = list(csv.DictReader(file))
            transactions = [row for row in rows if row["record_kind"] == "transaction"]
            self.assertEqual(len(transactions), 3)
            self.assertEqual(
                [row["source_reference"] for row in transactions if row["type"] == "buy"],
                ["first.csv:2"],
            )
            self.assertTrue(all(row["possible_duplicate"] == "false" for row in transactions))
            self.assertEqual(
                {
                    row["summary_label"]: (row["trade_amount"], row["fees"])
                    for row in rows
                    if row["record_kind"] == "summary"
                },
                {
                    "Buy activity (excludes DRIP)": ("-10", ""),
                    "Sell activity (excludes DRIP)": ("12", ""),
                    "Dividends": ("2", ""),
                    "Fees": ("", "-1.25"),
                },
            )

    def test_overwrite_replaces_existing_transactions(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            export_transactions([Transaction(date="2024-01-01", symbol="ABC")], temp_dir)
            export_transactions(
                [Transaction(date="2024-01-02", symbol="ABC")], temp_dir, overwrite=True
            )
            with (Path(temp_dir) / "ABC.csv").open(newline="", encoding="utf-8") as file:
                rows = list(csv.DictReader(file))
            transactions = [row for row in rows if row["record_kind"] == "transaction"]
            self.assertEqual([row["date"] for row in transactions], ["2024-01-02"])

    def test_groups_reported_taxes_by_year_and_currency(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            transactions = [
                Transaction(
                    date="2023-12-31",
                    type="withholding_tax",
                    taxes=Decimal("-1"),
                    tax_currency="USD",
                    symbol="ABC",
                    description="ABC tax",
                ),
                Transaction(
                    date="2024-01-01",
                    type="withholding_tax",
                    taxes=Decimal("-2"),
                    tax_currency="USD",
                    symbol="ABC",
                    description="ABC tax",
                ),
                Transaction(
                    date="2024-02-01",
                    type="withholding_tax",
                    taxes=Decimal("-3"),
                    tax_currency="CAD",
                    symbol="ABC",
                    description="ABC tax",
                ),
                Transaction(
                    date="2024-03-01",
                    type="withholding_tax",
                    taxes=Decimal("-4"),
                    tax_currency="USD",
                    description="General tax",
                ),
            ]
            paths = export_transactions(transactions, temp_dir)

            with (Path(temp_dir) / "ABC.csv").open(newline="", encoding="utf-8") as file:
                symbol_rows = list(csv.DictReader(file))
            tax_summaries = [
                (row["summary_label"], row["currency"], row["taxes"])
                for row in symbol_rows
                if row["record_kind"] == "summary" and row["summary_label"].startswith("Reported taxes")
            ]
            self.assertEqual(
                tax_summaries,
                [
                    ("Reported taxes (2023)", "USD", "-1"),
                    ("Reported taxes (2024)", "CAD", "-3"),
                    ("Reported taxes (2024)", "USD", "-2"),
                ],
            )

            with (Path(temp_dir) / "account_level.csv").open(
                newline="", encoding="utf-8"
            ) as file:
                account_rows = list(csv.DictReader(file))
            account_taxes = [
                row for row in account_rows if row["record_kind"] == "transaction"
            ]
            self.assertEqual(len(account_taxes), 1)
            self.assertEqual(account_taxes[0]["symbol"], "")
            self.assertEqual(account_taxes[0]["taxes"], "-4")

    def test_symbol_transactions_sort_stably_across_appends(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            export_transactions(
                [
                    Transaction(
                        date="2024-01-03",
                        type="sell",
                        symbol="ABC",
                        description="existing later",
                    ),
                    Transaction(
                        date="2024-01-01",
                        type="buy",
                        symbol="ABC",
                        description="existing first",
                    ),
                ],
                temp_dir,
            )
            export_transactions(
                [
                    Transaction(
                        date="2024-01-02",
                        type="buy",
                        symbol="ABC",
                        description="incoming date only",
                    ),
                    Transaction(
                        date="2024-01-02T09:30:00",
                        type="buy",
                        symbol="ABC",
                        description="incoming timestamp first",
                    ),
                    Transaction(
                        date="2024-01-02T09:30:00",
                        type="buy",
                        symbol="ABC",
                        description="incoming timestamp equal",
                    ),
                ],
                temp_dir,
            )

            with (Path(temp_dir) / "ABC.csv").open(newline="", encoding="utf-8") as file:
                rows = list(csv.DictReader(file))
            transactions = [row for row in rows if row["record_kind"] == "transaction"]
            self.assertEqual(
                [row["description"] for row in transactions],
                [
                    "existing first",
                    "incoming date only",
                    "incoming timestamp first",
                    "incoming timestamp equal",
                    "existing later",
                ],
            )


if __name__ == "__main__":
    unittest.main()
