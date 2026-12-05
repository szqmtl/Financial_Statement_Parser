import csv
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

from financial_csv_parser.exporter import export_transactions
from financial_csv_parser.parser import UnsupportedFormatError, parse_file


HEADERS = (
    "Transaction Date,Settlement Date,Action,Symbol,Description,Quantity,Price,"
    "Gross Amount,Commission,Net Amount,Currency,Account #,Activity Type,Account Type"
)


def row(
    action,
    symbol,
    description,
    quantity,
    price,
    gross,
    commission,
    net,
    activity_type,
    *,
    date="2024-01-02 03:04:05 PM",
    account="ACCT-1",
    currency="USD",
):
    return (
        f'"{date}",2024-01-04,{action},{symbol},"{description}",{quantity},{price},'
        f"{gross},{commission},{net},{currency},{account},{activity_type},TFSA"
    )


class QuestradeParserTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.path = Path(self.temp_dir.name) / "activities.csv"

    def parse_rows(self, *rows):
        self.path.write_text(HEADERS + "\n" + "\n".join(rows) + "\n", encoding="utf-8")
        return parse_file(self.path)

    def test_detects_and_normalizes_supported_activity_types(self):
        result = self.parse_rows(
            row("Buy", "ABC", "Stock buy", 10, 10, -100, -1, -101, "Trades"),
            row("Sell", "ABC", "Stock sell", -2, 12, 24, -1, 23, "Trades"),
            row("DIV", "ABC", "Dividend reinvestment distribution", 0, 0, 0, 0, 10, "Dividend reinvestment"),
            row("REI", "ABC", "Dividend reinvestment purchase", 1, 10, 0, 0, -10, "Dividend reinvestment"),
            row("", "ABC", "Cash dividend", 0, 0, 0, 0, 2, "Dividends"),
            row("ADR", "ABC", "Depositary fee", 0, 0, 0, 0, -2, "Fees and rebates"),
            row("TAX", "ABC", "Withholding tax", 0, 0, 0, 0, -1, "Other"),
            row("CON", "", "Deposit", 0, 0, 0, 0, 100, "Deposits"),
            row("FXT", "", "Currency conversion", 0, 0, 0, 0, -50, "FX conversion"),
            row("CIL", "ABC", "Cash in lieu", 0, 0, 0, 0, 3, "Corporate actions"),
            row("MGR", "ABC", "Merger", 5, 0, 0, 0, 0, "Corporate actions"),
            row("REV", "ABC", "Reversal", -5, 0, 0, 0, 0, "Corporate actions"),
        )

        self.assertEqual(len(result.issues), 0)
        self.assertEqual(
            [transaction.type for transaction in result.transactions],
            [
                "buy",
                "sell",
                "dividend",
                "buy",
                "dividend",
                "fee",
                "withholding_tax",
                "deposit",
                "fx_conversion",
                "cash_in_lieu",
                "stock_merger",
                "reversal",
            ],
        )
        buy, _, _, drip = result.transactions[:4]
        self.assertEqual(buy.trade_amount, Decimal("-100"))
        self.assertEqual(buy.fees, Decimal("-1"))
        self.assertEqual(buy.original_values["values"][9], "-101")
        self.assertEqual(buy.date, "2024-01-02T15:04:05")
        self.assertEqual(buy.broker, "Questrade")
        self.assertEqual(buy.account_id, "ACCT-1")
        self.assertTrue(buy.source_document_id)
        self.assertEqual(buy.original_values["values"][1], "2024-01-04")
        self.assertTrue(drip.is_drip)
        self.assertEqual(result.transactions[6].taxes, Decimal("-1"))

    def test_reports_ambiguous_activity_and_inconsistent_trade_signs(self):
        result = self.parse_rows(
            row("Buy", "ABC", "Bad buy", 1, 10, 100, 0, 100, "Trades"),
            row("LFJ", "ABC", "Unknown activity", 0, 0, 0, 0, 1, "Other"),
        )

        self.assertEqual(len(result.transactions), 0)
        self.assertEqual(len(result.issues), 2)
        self.assertIn("inconsistent", result.issues[0].message)
        self.assertIn("unrecognized or ambiguous", result.issues[1].message)

    def test_rejects_csv_with_unrecognized_headers(self):
        self.path.write_text("Date,Symbol\n2024-01-01,ABC\n", encoding="utf-8")
        with self.assertRaises(UnsupportedFormatError):
            parse_file(self.path)

    def test_reimport_of_same_source_document_deduplicates_confirmed_rows(self):
        source = row("Buy", "ABC", "Stock buy", 1, 10, -10, 0, -10, "Trades")
        parsed = self.parse_rows(source)

        with tempfile.TemporaryDirectory() as output_dir:
            export_transactions(parsed.transactions, output_dir)
            export_transactions(parse_file(self.path).transactions, output_dir)

            with (Path(output_dir) / "ABC.csv").open(
                newline="", encoding="utf-8"
            ) as output_file:
                transactions = [
                    record
                    for record in csv.DictReader(output_file)
                    if record["record_kind"] == "transaction"
                ]
        self.assertEqual(len(transactions), 1)


if __name__ == "__main__":
    unittest.main()
