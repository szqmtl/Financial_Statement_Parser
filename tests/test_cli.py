import csv
import contextlib
import io
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from financial_csv_parser.cli import main


STATEMENT = """Statement,Header,Field Name,Field Value
Trades,Header,DataDiscriminator,Asset Category,Currency,Symbol,Date/Time,Quantity,T. Price,Proceeds,Comm/Fee,Code
Trades,Data,Order,Stocks,USD,ABC,2024-01-02,1,10,-10,-0.5,O
"""
QUESTRADE_HEADERS = (
    "Transaction Date,Settlement Date,Action,Symbol,Description,Quantity,Price,"
    "Gross Amount,Commission,Net Amount,Currency,Account #,Activity Type,Account Type"
)


def questrade_statement(symbol="ABC", date="2024-01-02 03:04:05 PM", account="ACCT-1"):
    """Create one anonymous Questrade trade row for batch workflow tests."""

    return (
        f'{QUESTRADE_HEADERS}\n"{date}",2024-01-04,Buy,{symbol},"Stock buy",'
        f"1,10,-10,-0.5,-10.5,USD,{account},Trades,TFSA\n"
    )


class CliTests(unittest.TestCase):
    def test_pdf_without_dependency_reports_installation_instructions(self):
        """Report how to install the PDF dependency instead of a traceback."""
        with tempfile.TemporaryDirectory() as temp_dir:
            input_path = Path(temp_dir) / "statement.pdf"
            input_path.write_bytes(b"%PDF-1.4\n")
            result = subprocess.run(
                [sys.executable, "-S", "-m", "financial_csv_parser", str(input_path)],
                capture_output=True,
                text=True,
                check=False,
                cwd=Path(__file__).resolve().parent.parent,
            )

        self.assertEqual(result.returncode, 2)
        self.assertIn("PDF support requires pdfplumber", result.stderr)
        self.assertIn("python3 -m pip install -e .", result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_previews_and_requires_confirmation_before_export(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            input_path = Path(temp_dir) / "statement.csv"
            output_path = Path(temp_dir) / "output"
            input_path.write_text(STATEMENT, encoding="utf-8")
            output = io.StringIO()

            with patch("builtins.input", return_value="n"):
                with contextlib.redirect_stdout(output):
                    result = main([str(input_path), "--output-dir", str(output_path)])

            self.assertEqual(result, 0)
            self.assertIn("Preview:", output.getvalue())
            self.assertIn("Export cancelled.", output.getvalue())
            self.assertFalse(output_path.exists())

    def test_yes_flag_exports_without_prompt(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            input_path = Path(temp_dir) / "statement.csv"
            output_path = Path(temp_dir) / "output"
            input_path.write_text(STATEMENT, encoding="utf-8")
            output = io.StringIO()

            with contextlib.redirect_stdout(output):
                result = main(
                    [str(input_path), "--output-dir", str(output_path), "--yes"]
                )

            self.assertEqual(result, 0)
            self.assertTrue(next(output_path.rglob("ABC.csv")).exists())
            self.assertIn("Updated 1 CSV file", output.getvalue())

    def test_default_output_directory_is_data(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            input_path = Path(temp_dir) / "statement.csv"
            input_path.write_text(STATEMENT, encoding="utf-8")
            original_directory = Path.cwd()
            try:
                os.chdir(temp_dir)
                with contextlib.redirect_stdout(io.StringIO()):
                    result = main([str(input_path), "--yes"])
            finally:
                os.chdir(original_directory)

            self.assertEqual(result, 0)
            self.assertTrue(
                next((Path(temp_dir) / "data").rglob("ABC.csv")).exists()
            )

    def test_batch_paths_flag_cross_file_duplicates_and_keep_both_records(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            first = Path(temp_dir) / "first.csv"
            second = Path(temp_dir) / "second.csv"
            output_path = Path(temp_dir) / "output"
            content = questrade_statement()
            first.write_text(content, encoding="utf-8")
            second.write_text(content, encoding="utf-8")
            output = io.StringIO()

            with contextlib.redirect_stdout(output):
                result = main(
                    [str(first), str(second), "--output-dir", str(output_path), "--yes"]
                )

            self.assertEqual(result, 0)
            self.assertIn("Rows flagged as possible duplicates: 2", output.getvalue())
            with (output_path / "ABC.csv").open(newline="", encoding="utf-8") as file:
                transactions = [
                    row
                    for row in csv.DictReader(file)
                    if row["record_kind"] == "transaction"
                ]
            self.assertEqual(len(transactions), 2)
            self.assertEqual(
                [row["possible_duplicate"] for row in transactions], ["true", "true"]
            )

    def test_preview_flags_duplicates_in_existing_output(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            input_path = Path(temp_dir) / "first.csv"
            repeat_path = Path(temp_dir) / "repeat.csv"
            output_path = Path(temp_dir) / "output"
            content = questrade_statement()
            input_path.write_text(content, encoding="utf-8")
            repeat_path.write_text(content, encoding="utf-8")
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(
                    main([str(input_path), "--output-dir", str(output_path), "--yes"]), 0
                )
            output = io.StringIO()

            with contextlib.redirect_stdout(output):
                result = main(
                    [str(repeat_path), "--output-dir", str(output_path), "--yes"]
                )

            self.assertEqual(result, 0)
            self.assertIn("Rows flagged as possible duplicates: 1", output.getvalue())
            with (output_path / "ABC.csv").open(newline="", encoding="utf-8") as file:
                transactions = [
                    row
                    for row in csv.DictReader(file)
                    if row["record_kind"] == "transaction"
                ]
            self.assertEqual(len(transactions), 2)

    def test_preview_reports_confirmed_repeat_imports(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            input_path = Path(temp_dir) / "statement.csv"
            output_path = Path(temp_dir) / "output"
            input_path.write_text(questrade_statement(), encoding="utf-8")
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(
                    main([str(input_path), "--output-dir", str(output_path), "--yes"]), 0
                )
            output = io.StringIO()

            with contextlib.redirect_stdout(output):
                result = main(
                    [str(input_path), "--output-dir", str(output_path), "--yes"]
                )

            self.assertEqual(result, 0)
            self.assertIn("Rows flagged as possible duplicates: 0", output.getvalue())
            self.assertIn("Confirmed duplicates already in output: 1", output.getvalue())
            with (output_path / "ABC.csv").open(newline="", encoding="utf-8") as file:
                transactions = [
                    row
                    for row in csv.DictReader(file)
                    if row["record_kind"] == "transaction"
                ]
            self.assertEqual(len(transactions), 1)

    def test_batch_folder_recurses_and_parses_multiple_formats(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            input_dir = Path(temp_dir) / "statements"
            nested_dir = input_dir / "nested"
            nested_dir.mkdir(parents=True)
            output_dir = Path(temp_dir) / "output"
            (input_dir / "ibkr.csv").write_text(STATEMENT, encoding="utf-8")
            (nested_dir / "questrade.csv").write_text(
                questrade_statement("XYZ"), encoding="utf-8"
            )
            (nested_dir / "second-account.csv").write_text(
                questrade_statement("XYZ", account="ACCT-2"), encoding="utf-8"
            )
            output = io.StringIO()

            with contextlib.redirect_stdout(output):
                result = main([str(input_dir), "--output-dir", str(output_dir), "--yes"])

            self.assertEqual(result, 0)
            self.assertIn("ibkr.csv", output.getvalue())
            self.assertIn("questrade.csv", output.getvalue())
            self.assertEqual(len(list(output_dir.rglob("ABC.csv"))), 1)
            self.assertEqual(len(list(output_dir.rglob("XYZ.csv"))), 2)

    def test_partial_batch_needs_explicit_confirmation_even_with_yes(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            output_dir = Path(temp_dir) / "output"
            existing_path = Path(temp_dir) / "existing.csv"
            existing_path.write_text(questrade_statement(), encoding="utf-8")
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(
                    main([str(existing_path), "--output-dir", str(output_dir), "--yes"]), 0
                )
            existing_export = output_dir / "ABC.csv"
            original_bytes = existing_export.read_bytes()

            good_path = Path(temp_dir) / "new.csv"
            bad_path = Path(temp_dir) / "invalid.pdf"
            good_path.write_text(questrade_statement("XYZ"), encoding="utf-8")
            bad_path.write_bytes(b"%PDF-1.4\nnot a valid PDF\n")
            output = io.StringIO()
            with patch("builtins.input", return_value="n"):
                with contextlib.redirect_stdout(output):
                    with contextlib.redirect_stderr(output):
                        result = main(
                            [
                                str(good_path),
                                str(bad_path),
                                "--output-dir",
                                str(output_dir),
                                "--yes",
                            ]
                        )

            self.assertEqual(result, 0)
            self.assertIn("could not be parsed", output.getvalue())
            self.assertIn("Export cancelled.", output.getvalue())
            self.assertEqual(existing_export.read_bytes(), original_bytes)
            self.assertFalse((output_dir / "XYZ.csv").exists())

    def test_partial_batch_can_export_successful_files_after_confirmation(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            good_path = Path(temp_dir) / "good.csv"
            bad_path = Path(temp_dir) / "bad.pdf"
            output_dir = Path(temp_dir) / "output"
            good_path.write_text(questrade_statement("XYZ"), encoding="utf-8")
            bad_path.write_bytes(b"%PDF-1.4\nnot a valid PDF\n")
            output = io.StringIO()

            with patch("builtins.input", return_value="y"):
                with contextlib.redirect_stdout(output):
                    with contextlib.redirect_stderr(output):
                        result = main(
                            [
                                str(good_path),
                                str(bad_path),
                                "--output-dir",
                                str(output_dir),
                                "--yes",
                            ]
                        )

            self.assertEqual(result, 0)
            self.assertTrue((output_dir / "XYZ.csv").exists())
            self.assertIn("Updated 1 CSV file", output.getvalue())


if __name__ == "__main__":
    unittest.main()
