"""Tests for verified FB-to-META routing and deliberate report migration."""

import contextlib
import csv
import io
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from financial_csv_parser.cli import main
from financial_csv_parser.exporter import CSV_FIELDS, _record, export_transactions
from financial_csv_parser.models import Transaction
from financial_csv_parser.parser import parse_file


def trade(symbol, day, *, account="A", broker="IBKR", description="IBKR trade (Stocks)"):
    """Create an anonymous historical stock trade."""

    return Transaction(
        symbol=symbol, date=day, type="buy", quantity=Decimal("1"),
        price=Decimal("10"), trade_amount=Decimal("-10"), currency="USD",
        fees=Decimal("-1"), fee_currency="USD", broker=broker, account_id=account,
        description=description, source_document_id=f"doc-{symbol}-{account}",
        source_reference=f"{symbol}-{account}.csv:1", source_format="ibkr_activity_csv",
        original_values={"headers": ["Asset Category", "Symbol"], "values": ["Stocks", symbol]},
    )


def old_report(path, transactions):
    """Write an old-format symbol report without invoking new routing."""

    with path.open("w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=CSV_FIELDS)
        writer.writeheader()
        writer.writerows(_record(item) for item in transactions)


def read_transactions(path):
    """Read transactions and summaries from a report."""

    with path.open(newline="", encoding="utf-8") as file:
        return list(csv.DictReader(file))


class SymbolChangeTests(unittest.TestCase):
    """Verify conservative consolidation, isolation, and migration."""

    def test_batch_and_sequential_imports_preserve_symbols_and_accounts(self):
        """Route eligible symbols together without losing history or deduplication."""

        fb = trade("FB", "2021-01-02")
        meta = trade("META", "2023-01-02")
        with tempfile.TemporaryDirectory() as output:
            path = export_transactions([fb], output)[0]
            self.assertEqual(path.name, "META.csv")
            export_transactions([meta], output)
            export_transactions([fb, meta], output)
            records = read_transactions(path)
            txs = [row for row in records if row["record_kind"] == "transaction"]
            self.assertEqual([row["symbol"] for row in txs], ["FB", "META"])
            self.assertEqual([row["source_reference"] for row in txs], [fb.source_reference, meta.source_reference])
            self.assertTrue(any(row["summary_label"].startswith("Net cash flow") and row["trade_amount"] == "-22" for row in records))
            second = export_transactions([trade("FB", "2021-01-02", account="B")], output)[0]
            self.assertNotEqual(second, path)
            self.assertEqual([r["account_id"] for r in read_transactions(second) if r["record_kind"] == "transaction"], ["B"])

    def test_unverified_or_reused_tickers_stay_separate(self):
        """Avoid mixing reused symbols, unsupported units, and unknown identities."""

        cases = [
            trade("FB", "2023-01-01"),
            trade("META", "2021-01-01"),
            trade("FB", "2021-01-01", description="OTHER COMPANY"),
            trade("FB", "2021-01-01", description="FACEBOOK CALL"),
            trade("FB", "2021-01-01", description="FACEBOOK ETF"),
        ]
        with tempfile.TemporaryDirectory() as output:
            paths = export_transactions(cases, output)
            self.assertEqual({p.name for p in paths}, {"FB-unverified.csv", "META-unverified.csv"})
            self.assertFalse((Path(output) / "META.csv").exists())

    def test_parser_reports_unverified_symbol(self):
        """Show ambiguous source symbols as review issues."""

        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "x.csv"
            path.write_text(
                "Statement,Header,Field Name,Field Value\n"
                "Trades,Header,Asset Category,Currency,Symbol,Date/Time,Quantity,T. Price,Proceeds\n"
                "Trades,Data,Stocks,USD,FB,2023-01-01,1,10,-10\n",
                encoding="utf-8",
            )
            result = parse_file(path)
            self.assertTrue(any("identity is uncertain" in issue.message for issue in result.issues))

    def test_migration_requires_confirmation_and_preserves_backup(self):
        """Migrate only after explicit approval and avoid subsequent duplicate rows."""

        fb, meta = trade("FB", "2021-01-02"), trade("META", "2023-01-02")
        with tempfile.TemporaryDirectory() as output:
            source = Path(output) / "FB.csv"
            old_report(source, [fb])
            original = source.read_bytes()
            old_report(Path(output) / "META.csv", [meta])
            with self.assertRaisesRegex(ValueError, "explicit migration"):
                export_transactions([fb], output)
            with patch("builtins.input", return_value="n"), contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(main(["--migrate-fb", str(source), "--yes"]), 0)
            self.assertEqual(source.read_bytes(), original)
            with patch("builtins.input", return_value="y"), contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(main(["--migrate-fb", str(source), "--yes"]), 0)
            self.assertFalse(source.exists())
            self.assertEqual(source.with_name("FB.csv.backup").read_bytes(), original)
            export_transactions([fb, meta], output)
            records = read_transactions(Path(output) / "META.csv")
            self.assertEqual([r["symbol"] for r in records if r["record_kind"] == "transaction"], ["FB", "META"])
            self.assertTrue(any(r["summary_label"].startswith("Net cash flow") and r["trade_amount"] == "-22" for r in records))

    def test_migration_rejects_unverified_and_different_accounts(self):
        """Leave both reports intact if identities are uncertain or incompatible."""

        with tempfile.TemporaryDirectory() as output:
            source = Path(output) / "FB.csv"
            dest = Path(output) / "META.csv"
            old_report(source, [trade("FB", "2023-01-01")])
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(main(["--migrate-fb", str(source)]), 2)
            self.assertTrue(source.exists())
            self.assertFalse(source.with_name("FB.csv.backup").exists())
            old_report(source, [trade("FB", "2021-01-01")])
            old_report(dest, [trade("META", "2023-01-01", account="B")])
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(main(["--migrate-fb", str(source)]), 2)
            self.assertTrue(source.exists())
            self.assertEqual([r["account_id"] for r in read_transactions(dest)], ["B"])

    def test_existing_unverified_meta_cannot_be_combined(self):
        """Do not append verified history to a reused META ticker's old report."""

        with tempfile.TemporaryDirectory() as output:
            dest = Path(output) / "META.csv"
            old_report(dest, [trade("META", "2020-01-01")])
            before = dest.read_bytes()
            with self.assertRaisesRegex(ValueError, "unverified securities"):
                export_transactions([trade("FB", "2021-01-01")], output)
            self.assertEqual(dest.read_bytes(), before)

    def test_pending_migration_blocks_import_until_reviewed(self):
        """Do not create a misleading report after an interrupted migration."""

        with tempfile.TemporaryDirectory() as output:
            pending = Path(output) / "FB.csv.migration-pending"
            pending.write_text("unfinished", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "unfinished FB migration"):
                export_transactions([trade("FB", "2021-01-01")], output)
            self.assertFalse((Path(output) / "META.csv").exists())

    def test_migration_backup_conflict_does_not_change_reports(self):
        """Do not overwrite a pre-existing migration backup."""

        with tempfile.TemporaryDirectory() as output:
            source = Path(output) / "FB.csv"
            old_report(source, [trade("FB", "2021-01-01")])
            backup = source.with_name("FB.csv.backup")
            backup.write_text("existing backup", encoding="utf-8")
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(main(["--migrate-fb", str(source)]), 2)
            self.assertTrue(source.exists())
            self.assertEqual(backup.read_text(encoding="utf-8"), "existing backup")

    def test_conflicting_security_identifier_and_asset_class_are_unverified(self):
        """Do not route derivatives or a different ISIN based on the ticker alone."""

        other = trade("FB", "2021-01-01", description="FACEBOOK INC")
        other.original_values["headers"].append("ISIN")
        other.original_values["values"].append("US0378331005")
        option = trade("FB", "2021-01-02", description="FACEBOOK INC")
        option.original_values["values"][0] = "Options"
        with tempfile.TemporaryDirectory() as output:
            path = export_transactions([other, option], output)[0]
            self.assertEqual(path.name, "FB-unverified.csv")

    def test_named_and_isin_identified_activities_are_consolidated(self):
        """Accept supported nontrade activities when identity evidence is present."""

        named = trade("FB", "2021-01-01", broker="Questrade", description="FACEBOOK INC")
        named.type = "dividend"
        identified = trade("META", "2023-01-01", broker="Questrade", description="US30303M1027")
        identified.type = "withholding_tax"
        with tempfile.TemporaryDirectory() as output:
            path = export_transactions([named, identified], output)[0]
            self.assertEqual(path.name, "META.csv")
            self.assertEqual(
                [row["symbol"] for row in read_transactions(path) if row["record_kind"] == "transaction"],
                ["FB", "META"],
            )

    def test_migration_write_failure_restores_legacy_report(self):
        """Keep both active reports intact if replacement fails."""

        with tempfile.TemporaryDirectory() as output:
            source = Path(output) / "FB.csv"
            destination = Path(output) / "META.csv"
            old_report(source, [trade("FB", "2021-01-01")])
            old_report(destination, [trade("META", "2023-01-01")])
            before_source, before_destination = source.read_bytes(), destination.read_bytes()
            with patch("builtins.input", return_value="y"), \
                    patch("financial_csv_parser.exporter.os.replace", side_effect=OSError("write failed")), \
                    contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(main(["--migrate-fb", str(source)]), 2)
            self.assertEqual(source.read_bytes(), before_source)
            self.assertEqual(destination.read_bytes(), before_destination)
            self.assertFalse(source.with_name("FB.csv.migration-pending").exists())

    def test_migration_changed_after_preview_requires_new_confirmation(self):
        """Refuse migration if the reviewed destination changes during confirmation."""

        with tempfile.TemporaryDirectory() as output:
            source = Path(output) / "FB.csv"
            destination = Path(output) / "META.csv"
            old_report(source, [trade("FB", "2021-01-01")])

            def change_destination(_):
                """Simulate another process changing the output during review."""
                old_report(destination, [trade("META", "2023-01-01")])
                return "y"

            with patch("builtins.input", side_effect=change_destination):
                with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                    self.assertEqual(main(["--migrate-fb", str(source)]), 2)
            self.assertTrue(source.exists())
            self.assertFalse(source.with_name("FB.csv.backup").exists())

    def test_overlapping_ibkr_statements_do_not_duplicate_rows(self):
        """Identical rows from overlapping statements merge; same-document twins stay."""

        def row(doc, line, symbol="YTSL"):
            item = trade(symbol, "2026-10-13T09:30:00")
            item.source_document_id, item.source_reference = doc, f"{doc}.csv:{line}"
            return item

        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "out"
            export_transactions([row("a", 195)], output)
            path = export_transactions([row("b", 189)], output)[0]
            rows = [r for r in read_transactions(path) if r["record_kind"] == "transaction"]
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["possible_duplicate"], "false")
            path = export_transactions([row("c", 1), row("c", 2)], output)[0]
            rows = [r for r in read_transactions(path) if r["record_kind"] == "transaction"]
            self.assertEqual(len(rows), 2)
            path = export_transactions([row("a", 195), row("b", 189)], output)[0]
            rows = [r for r in read_transactions(path) if r["record_kind"] == "transaction"]
            self.assertEqual(len(rows), 2)


if __name__ == "__main__":
    unittest.main()
