import contextlib
import io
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
            self.assertTrue((output_path / "ABC.csv").exists())
            self.assertIn("Exported 1 transactions", output.getvalue())


if __name__ == "__main__":
    unittest.main()
