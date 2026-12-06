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

            with patch("builtins.input", return_value="n"), contextlib.redirect_stdout(output):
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


if __name__ == "__main__":
    unittest.main()
