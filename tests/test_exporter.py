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
                    quantity=Decimal("2"),
                    price=Decimal("5"),
                    trade_amount=Decimal("-10"),
                    currency="USD",
                    fees=Decimal("-1"),
                    fee_currency="USD",
                    symbol="ABC",
                    source_reference="input.csv:2",
                ),
                Transaction(
                    date="2024-01-02",
                    type="buy",
                    quantity=Decimal("1"),
                    price=Decimal("5"),
                    trade_amount=Decimal("-5"),
                    currency="USD",
                    fees=Decimal("-0.5"),
                    fee_currency="USD",
                    symbol="ABC",
                    is_drip=True,
                ),
                Transaction(
                    date="2024-01-03",
                    type="deposit",
                    trade_amount=Decimal("100"),
                    currency="CAD",
                    description="Contribution",
                    source_reference="input.csv:4",
                ),
                Transaction(
                    date="2024-01-04",
                    type="dividend",
                    trade_amount=Decimal("2"),
                    currency="USD",
                    symbol="ABC",
                ),
                Transaction(
                    date="2024-01-05",
                    type="buy",
                    quantity=Decimal("1"),
                    price=Decimal("7"),
                    trade_amount=Decimal("-7"),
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

    def test_refuses_to_overwrite_unless_requested(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            transactions = [Transaction(symbol="ABC")]
            export_transactions(transactions, temp_dir)
            with self.assertRaises(FileExistsError):
                export_transactions(transactions, temp_dir)
            export_transactions(transactions, temp_dir, overwrite=True)


if __name__ == "__main__":
    unittest.main()
