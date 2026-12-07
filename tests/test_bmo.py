"""Tests for BMO transaction CSV parsing and exports."""

import csv
import contextlib
import io
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

from financial_csv_parser.bmo import HEADERS
from financial_csv_parser.cli import main
from financial_csv_parser.exporter import export_transactions
from financial_csv_parser.parser import UnsupportedFormatError, parse_file


METADATA = ["Transaction Type=ALL", "Product Type=ALL", "Symbol=", "From=2024-01-01", "To=2024-12-31"]
SEPARATOR = ["-" * len(header) for header in HEADERS]


def row(activity, **overrides):
    """Create an anonymous BMO activity row."""

    fields = {
        "Transaction Date": "2024-01-02",
        "Settlement Date": "2024-01-04",
        "Account name": "Example",
        "Account type": "TFSA",
        "Account number": "ACCOUNT-1",
        "Activity Description": activity,
        "Description": "Example security",
        "Symbol": "ABC",
        "Quantity": "1",
        "Price": "0",
        "Price Currency": "",
        "Total Amount": "5",
        "Total Currency": "USD",
    }
    fields.update(overrides)
    return [fields[header] for header in HEADERS]


class BmoTests(unittest.TestCase):
    """Exercise BMO detection, normalization, auditing, and export behavior."""

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.path = Path(self.temp_dir.name) / "bmo.csv"

    def write_rows(self, *rows, metadata=METADATA, headers=HEADERS):
        """Write a test CSV without real account or financial information."""

        with self.path.open("w", encoding="utf-8-sig", newline="") as file:
            writer = csv.writer(file)
            writer.writerow(metadata)
            writer.writerow(headers)
            writer.writerows(rows)

    def test_supported_activities_and_audit_fields(self):
        """Retain supported activities and leave uncertain trade amounts unset."""

        self.write_rows(
            SEPARATOR,
            row("Buy", **{"Quantity": "10", "Price": "12.5", "Price Currency": "USD", "Total Amount": "-130", "Total Currency": "CAD"}),
            row("Sell", **{"Quantity": "-2", "Price": "15", "Price Currency": "USD", "Total Amount": "29"}),
            row("Reinvestment", **{"Quantity": "0.5", "Total Amount": "-5"}),
            row("Dividend"),
            row("Non resident tax", **{"Total Amount": "-0.75"}),
            row("Foreign Exchange", **{"Symbol": "", "Quantity": "0", "Total Amount": "-25"}),
            row("Interest", **{"Symbol": "", "Quantity": "0", "Total Amount": "2"}),
        )
        result = parse_file(self.path)
        self.assertEqual([item.type for item in result.transactions], [
            "buy", "sell", "buy", "dividend", "withholding_tax", "fx_conversion", "interest",
        ])
        self.assertEqual(len(result.issues), 3)
        buy, sell, drip, dividend, tax, exchange, _ = result.transactions
        self.assertEqual((buy.date, buy.quantity, buy.price), ("2024-01-02", Decimal("10"), Decimal("12.5")))
        self.assertEqual((buy.currency, buy.trade_amount, buy.fees), ("USD", None, None))
        original = dict(zip(buy.original_values["headers"], buy.original_values["values"]))
        self.assertEqual((original["Settlement Date"], original["Total Amount"], original["Total Currency"]), ("2024-01-04", "-130", "CAD"))
        self.assertEqual(buy.source_reference, "bmo.csv:4")
        self.assertEqual((buy.broker, buy.account_id, buy.source_format), ("BMO", "ACCOUNT-1", "bmo_transaction_csv"))
        self.assertTrue(buy.source_document_id)
        self.assertEqual(sell.quantity, Decimal("-2"))
        self.assertTrue(drip.is_drip)
        self.assertIsNone(drip.trade_amount)
        self.assertEqual(dividend.trade_amount, Decimal("5"))
        self.assertEqual((tax.taxes, tax.tax_currency), (Decimal("-0.75"), "USD"))
        self.assertEqual(exchange.symbol, "")

    def test_missing_currencies_and_symbols_are_not_inferred(self):
        """Keep symbol-less rows at account level and report unknown currencies."""

        self.write_rows(
            row("Buy", **{"Symbol": "", "Price": "10", "Price Currency": "", "Total Amount": "-10", "Total Currency": "CAD"}),
            row("Dividend", **{"Symbol": "", "Total Currency": ""}),
            row("Non resident tax", **{"Symbol": "", "Total Amount": "-1", "Total Currency": ""}),
        )
        result = parse_file(self.path)
        self.assertEqual(len(result.transactions), 3)
        self.assertEqual([item.currency for item in result.transactions], ["", "", ""])
        self.assertEqual(len(result.issues), 4)
        with tempfile.TemporaryDirectory() as output:
            paths = export_transactions(result.transactions, output)
            self.assertEqual([path.name for path in paths], ["account_level.csv"])

    def test_ambiguous_malformed_and_separator_rows_are_reported(self):
        """Do not silently discard malformed or unknown activity rows."""

        self.write_rows(
            SEPARATOR,
            row("Mystery"),
            row("Sell", **{"Quantity": "2", "Total Amount": "10"}),
            row("Dividend", **{"Total Amount": "-2"}),
            row("Buy", **{"Transaction Date": "bad", "Total Amount": "-10"}),
            ["transaction", "with too few columns"],
            ["-"] * 12 + ["activity"],
        )
        result = parse_file(self.path)
        self.assertEqual(result.transactions, [])
        self.assertEqual(len(result.issues), 6)
        self.assertIn("malformed", result.issues[4].message)
        self.assertIn("invalid date", result.issues[5].message)

    def test_detection_requires_metadata_and_headers(self):
        """Reject missing filters and incompatible BMO headers."""

        self.write_rows(row("Dividend"), metadata=["Transaction Type=ALL"])
        with self.assertRaises(UnsupportedFormatError):
            parse_file(self.path)
        self.write_rows(row("Dividend"), headers=HEADERS[:-1])
        with self.assertRaises(UnsupportedFormatError):
            parse_file(self.path)
        self.write_rows(row("Dividend"), metadata=["not a BMO filter"])
        with self.assertRaises(UnsupportedFormatError):
            parse_file(self.path)

    def test_exports_repeat_imports_summaries_and_mixed_accounts(self):
        """Keep accounts isolated and exclude unknown trade amounts from summaries."""

        self.write_rows(
            row("Buy", **{"Price": "10", "Price Currency": "USD", "Total Amount": "-11"}),
            row("Reinvestment", **{"Total Amount": "-5"}),
            row("Dividend"),
            row("Non resident tax", **{"Total Amount": "-1"}),
            row("Dividend", **{"Account number": "ACCOUNT-2"}),
        )
        result = parse_file(self.path)
        with tempfile.TemporaryDirectory() as output:
            paths = export_transactions(result.transactions, output)
            export_transactions(parse_file(self.path).transactions, output)
            self.assertEqual(len(paths), 2)
            for path in paths:
                with path.open(encoding="utf-8", newline="") as file:
                    records = list(csv.DictReader(file))
                transactions = [r for r in records if r["record_kind"] == "transaction"]
                summaries = [r for r in records if r["record_kind"] == "summary"]
                self.assertEqual(len({r["account_id"] for r in transactions}), 1)
                self.assertFalse(any("activity" in r["summary_label"] for r in summaries))
                self.assertEqual(len(transactions), 4 if transactions[0]["account_id"] == "ACCOUNT-1" else 1)
                if transactions[0]["account_id"] == "ACCOUNT-1":
                    self.assertEqual(next(r for r in summaries if r["summary_label"] == "Dividends")["trade_amount"], "5")
                    self.assertEqual(next(r for r in summaries if r["summary_label"] == "Reported taxes (2024)")["taxes"], "-1")

    def test_mixed_broker_batch_keeps_same_account_number_separate(self):
        """Separate BMO and IBKR records even when their account IDs coincide."""

        self.write_rows(row("Dividend"))
        ibkr = Path(self.temp_dir.name) / "ibkr.csv"
        ibkr.write_text(
            "Statement,Header,Field Name,Field Value\n"
            "Account Information,Header,Field Name,Field Value\n"
            "Account Information,Data,Account,ACCOUNT-1\n"
            "Dividends,Header,Currency,Date,Description,Amount\n"
            "Dividends,Data,USD,2024-01-02,ABC(US123) CASH DIVIDEND,5\n",
            encoding="utf-8",
        )
        ibkr_result = parse_file(ibkr)
        self.assertEqual(len(ibkr_result.transactions), 1)
        with tempfile.TemporaryDirectory() as output:
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(main([str(self.path), str(ibkr), "--output-dir", output, "--yes"]), 0)
            paths = list(Path(output).rglob("ABC.csv"))
            self.assertEqual(len(paths), 2)
            self.assertEqual(len({path.parent for path in paths}), 2)

    def test_duplicates_unknown_accounts_and_invalid_values(self):
        """Flag repeated candidates without deduplicating unknown accounts."""

        duplicate = row("Dividend")
        self.write_rows(
            duplicate,
            duplicate,
            row("Dividend", **{"Account number": ""}),
            row("Dividend", **{"Total Amount": "NaN"}),
            row("Dividend", **{"Settlement Date": "bad"}),
        )
        result = parse_file(self.path)
        self.assertEqual([item.possible_duplicate for item in result.transactions], [True, True, False])
        self.assertEqual(len(result.issues), 3)
        self.assertIn("account identity is unknown", result.issues[0].message)
        with tempfile.TemporaryDirectory() as output:
            export_transactions(result.transactions, output)
            with self.assertRaisesRegex(ValueError, "identity is unknown"):
                export_transactions(parse_file(self.path).transactions, output)
            paths = list(Path(output).rglob("ABC.csv"))
            records = []
            for path in paths:
                with path.open(encoding="utf-8", newline="") as file:
                    records.extend(r for r in csv.DictReader(file) if r["record_kind"] == "transaction")
            self.assertEqual(sum(r["account_id"] == "ACCOUNT-1" for r in records), 2)
            self.assertEqual(sum(r["account_id"] == "" for r in records), 1)


if __name__ == "__main__":
    unittest.main()
